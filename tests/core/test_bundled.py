"""The frozen program's own unpacked files (hpc_hub/core/bundled.py) are read, loaded and run as the build made them:
checked against what the build recorded (packaging/bundle_files.py), and handed to other programs as copies that
can't change while the backend runs."""

import hashlib
import json
import os
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

from hpc_hub.core import bundled

ROOT = Path(__file__).resolve().parents[2]
LINUX = sys.platform.startswith("linux")
linux = pytest.mark.skipif(not LINUX, reason="Linux: sealed memfds")
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows: a handle that shares only reading")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def program(tmp_path, monkeypatch):
    """A frozen program unpacked into tmp_path/_MEI, with what its build recorded."""
    top = tmp_path / "_MEI"
    made = {"hpc_hub/locales/en.json": b'{"hi": "there"}', "hpc_hub/agents/guard_files/guard.py": b"print(1)\r\n",
            "bin/hpc-hub-askpass": b"#!/bin/sh\necho asked\n", "hpc_hub/pdf/readaloud/worker.py": b"print('w')\n"}
    for rel, data in made.items():
        (top / rel).parent.mkdir(parents=True, exist_ok=True)
        (top / rel).write_bytes(data)
    os.chmod(top / "bin" / "hpc-hub-askpass", 0o700)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(top), raising=False)
    monkeypatch.setattr(bundled, "BUILT", {rel: sha(data) for rel, data in made.items()})
    monkeypatch.setattr(bundled, "_pins", {})
    yield top
    for _, fd in bundled._pins.values():
        os.close(fd)


def test_a_file_as_the_build_made_it_is_read(program):
    assert bundled.read_bytes(program / "hpc_hub" / "locales" / "en.json") == b'{"hi": "there"}'
    assert bundled.read_text(program / "hpc_hub" / "agents" / "guard_files" / "guard.py") == "print(1)\n"


def test_a_file_changed_after_it_was_unpacked_is_refused(program):
    (program / "hpc_hub" / "locales" / "en.json").write_bytes(b'{"hi": "changed"}')
    with pytest.raises(bundled.Changed):
        bundled.read_bytes(program / "hpc_hub" / "locales" / "en.json")


def test_a_file_the_build_didnt_make_is_refused_and_one_elsewhere_is_read(program, tmp_path):
    (program / "hpc_hub" / "agents" / "guard_files" / "extra.py").write_text("x")
    with pytest.raises(bundled.Changed):
        bundled.read_bytes(program / "hpc_hub" / "agents" / "guard_files" / "extra.py")
    (tmp_path / "mine.txt").write_text("mine")
    assert bundled.read_text(tmp_path / "mine.txt") == "mine"


def test_a_folder_of_the_program_lists_what_the_build_made(program):
    folder = program / "hpc_hub" / "agents" / "guard_files"
    (folder / "planted.md").write_text("x")
    assert bundled.files(folder) == [folder / "guard.py"]


def test_outside_the_frozen_program_nothing_is_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    (tmp_path / "a").write_text("a")
    assert bundled.read_text(tmp_path / "a") == "a" and bundled.pinned(tmp_path / "a") == str(tmp_path / "a")


@linux
def test_a_pinned_copy_stays_the_checked_one_whatever_happens_to_the_file(program):
    path = program / "bin" / "hpc-hub-askpass"
    copy = bundled.pinned(path)
    assert copy.startswith(f"/proc/{os.getpid()}/fd/") and bundled.pinned(path) == copy
    path.write_bytes(b"#!/bin/sh\necho changed\n")
    assert Path(copy).read_bytes() == b"#!/bin/sh\necho asked\n"
    with pytest.raises(OSError), open(copy, "r+b") as f:
        f.write(b"#!/bin/sh\necho written\n")
    # another program runs it by that name
    assert subprocess.run([copy], capture_output=True, text=True, timeout=30).stdout == "asked\n"


@linux
def test_a_file_changed_before_it_is_pinned_is_refused(program):
    (program / "hpc_hub" / "pdf" / "readaloud" / "worker.py").write_text("print('changed')\n")
    with pytest.raises(bundled.Changed):
        bundled.pinned(program / "hpc_hub" / "pdf" / "readaloud" / "worker.py")


@windows
def test_a_pinned_file_cant_be_changed_or_swapped_while_the_backend_runs(program, tmp_path):
    path = program / "hpc_hub" / "pdf" / "readaloud" / "worker.py"
    assert bundled.pinned(path) == str(path)
    with pytest.raises(OSError):
        open(path, "r+b").close()
    (tmp_path / "other.py").write_text("print('other')\n")
    with pytest.raises(OSError):
        os.replace(tmp_path / "other.py", path)
    assert subprocess.run([sys.executable, str(path)], capture_output=True, text=True, timeout=60).stdout == "w\n"


# -- extension modules, the stdlib zip and the program's archive, in a process of their own --------------------------

START = """
import json, sys
sys.frozen, sys._MEIPASS = True, sys.argv[1]
sys.path.insert(0, sys.argv[1])
from hpc_hub.core import bundled
bundled.BUILT = json.loads(open(sys.argv[2]).read())
bundled.start()
"""


def started(top: Path, built: dict, code: str) -> subprocess.CompletedProcess:
    (top.parent / "built.json").write_text(json.dumps(built))
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
    argv = [sys.executable, "-c", START + textwrap.dedent(code), str(top), str(top.parent / "built.json")]
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=top.parent)


def extension(name: str) -> Path:
    found = subprocess.run([sys.executable, "-I", "-c", f"import {name}; print({name}.__file__)"],
                           capture_output=True, text=True, timeout=60)
    path = Path(found.stdout.strip())
    if found.returncode or path.suffix not in (".so", ".pyd"):
        pytest.skip(f"{name} isn't an extension module of its own here")
    return path


@linux
def test_an_extension_module_loads_from_its_checked_copy(tmp_path):
    so = extension("_csv")
    top = tmp_path / "_MEI"
    top.mkdir()
    (top / so.name).write_bytes(so.read_bytes())
    res = started(top, {so.name: sha(so.read_bytes())}, """
        import _csv
        maps = open("/proc/self/maps").read()
        print(_csv.__file__ == sys.argv[1] + "/" + %r, "memfd:hpc-hub-%s" in maps, sys.argv[1] + "/" in maps)
    """ % (so.name, so.name))
    assert res.stdout.split() == ["True", "True", "False"], res.stderr


LOADED_EARLY = """
import ctypes, json, sys
sys.frozen, sys._MEIPASS = True, sys.argv[1]
ctypes.CDLL(sys.argv[1] + "/" + sys.argv[3])  # as the bootloader loads its libraries: by path, before any check
sys.path.insert(0, sys.argv[2])
from hpc_hub.core import bundled
bundled.BUILT = json.loads(sys.argv[4])
try:
    bundled.start()
    print("started")
except SystemExit as e:
    print("refused", e)
"""


@linux
@pytest.mark.parametrize("change", ["none", "recorded otherwise", "swapped after loading"])
def test_a_library_loaded_before_the_check_is_checked_where_it_was_loaded_from(tmp_path, change):
    so = extension("_csv")
    top = tmp_path / "_MEI"
    top.mkdir()
    (top / so.name).write_bytes(so.read_bytes())
    built = {so.name: sha(so.read_bytes()) if change != "recorded otherwise" else "0" * 64}
    code = LOADED_EARLY
    if change == "swapped after loading":
        code = code.replace("sys.path.insert", "import os, shutil; shutil.copy(sys.argv[1] + '/' + sys.argv[3], "
                            "sys.argv[1] + '/x'); os.replace(sys.argv[1] + '/x', sys.argv[1] + '/' + sys.argv[3])"
                            "\nsys.path.insert", 1)
    res = subprocess.run([sys.executable, "-c", code, str(top), str(ROOT), so.name, json.dumps(built)],
                         capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert res.stdout.split()[0] == ("started" if change == "none" else "refused"), res.stderr


@pytest.mark.skipif(LINUX, reason="Linux loads a checked copy, the tests above")
@pytest.mark.parametrize("module", ["_ctypes", "unicodedata"] if sys.platform == "win32" else ["_csv"])
def test_an_extension_module_as_built_loads_and_its_file_is_held(tmp_path, module):
    """_ctypes too, which the holding itself needs (Windows)."""
    so = extension(module)
    top = tmp_path / "_MEI"
    top.mkdir()
    (top / so.name).write_bytes(so.read_bytes())
    built = {so.name: sha(so.read_bytes())}
    for dll in so.parent.glob("*.dll"):  # Windows: the libraries beside it (_ctypes needs libffi), as PyInstaller packs
        (top / dll.name).write_bytes(dll.read_bytes())
        built[dll.name] = sha(dll.read_bytes())
    name = so.name.split(".")[0]
    res = started(top, built, f"""
        import os
        import {name}
        print({name}.__file__ == os.path.join(sys.argv[1], {so.name!r}))
        try:
            open(os.path.join(sys.argv[1], {so.name!r}), "r+b").close()
            print("writable")
        except OSError:
            print("held")
    """)
    # macOS can't hold a file: it is checked just before it loads
    assert res.stdout.split() == ["True", "held" if sys.platform == "win32" else "writable"], res.stderr


def test_a_changed_extension_module_isnt_loaded(tmp_path):
    so = extension("_csv")
    top = tmp_path / "_MEI"
    top.mkdir()
    (top / so.name).write_bytes(so.read_bytes() + b"\0")
    res = started(top, {so.name: sha(so.read_bytes())}, """
        try:
            import _csv
        except bundled.Changed:
            print("refused")
    """)
    assert res.stdout.strip() == "refused", res.stderr


@linux
def test_the_libraries_an_extension_module_needs_load_from_checked_copies(tmp_path):
    so = extension("_ctypes")
    needed = [n for n in bundled._elf_needed(so.read_bytes()) if n.startswith("libffi")]
    ldd = subprocess.run(["ldd", str(so)], capture_output=True, text=True, timeout=60).stdout
    lib = next((line.split("=>")[1].split()[0] for line in ldd.splitlines() if needed and needed[0] in line
                and "=>" in line), None)
    if not lib:
        pytest.skip("_ctypes here needs no libffi of its own")
    top = tmp_path / "_MEI"
    top.mkdir()
    (top / so.name).write_bytes(so.read_bytes())
    (top / needed[0]).write_bytes(Path(lib).read_bytes())
    built = {so.name: sha(so.read_bytes()), needed[0]: sha(Path(lib).read_bytes())}
    res = started(top, built, f"""
        import _ctypes
        maps = open("/proc/self/maps").read()
        print("memfd:hpc-hub-{needed[0]}" in maps, {lib!r} in maps)
    """)
    assert res.stdout.split() == ["True", "False"], res.stderr


def test_the_needed_libraries_are_read_as_readelf_reads_them():
    so = extension("_ctypes")
    readelf = subprocess.run(["readelf", "-d", str(so)], capture_output=True, text=True, timeout=60) \
        if LINUX and Path("/usr/bin/readelf").exists() else None
    if readelf is None or readelf.returncode:
        pytest.skip("no readelf")
    want = [line.split("[")[1].split("]")[0] for line in readelf.stdout.splitlines() if "(NEEDED)" in line]
    assert bundled._elf_needed(so.read_bytes()) == want and want


@linux
def test_the_stdlib_zip_is_read_from_its_checked_copy(tmp_path):
    top = tmp_path / "_MEI"
    top.mkdir()
    with zipfile.ZipFile(top / "base_library.zip", "w") as z:
        z.writestr("hpc_zipped.py", "WHERE = __file__\n")
    data = (top / "base_library.zip").read_bytes()
    res = started(top, {"base_library.zip": sha(data)}, """
        import os
        path = os.path.join(sys.argv[1], "base_library.zip")
        sys.path.insert(0, path)
        bundled._stdlib_zip()
        import hpc_zipped
        print(hpc_zipped.WHERE.startswith("/proc/"))
    """)
    assert res.stdout.strip() == "True", res.stderr


@linux
def test_a_package_of_the_stdlib_zip_imported_before_reads_from_the_checked_copy_too(tmp_path):
    top = tmp_path / "_MEI"
    top.mkdir()
    with zipfile.ZipFile(top / "base_library.zip", "w") as z:
        z.writestr("hpc_pkg/__init__.py", "")
        z.writestr("hpc_pkg/later.py", "WHERE = __file__\n")
    data = (top / "base_library.zip").read_bytes()
    res = started(top, {"base_library.zip": sha(data)}, """
        import os
        path = os.path.join(sys.argv[1], "base_library.zip")
        sys.path.insert(0, path)
        import hpc_pkg  # as the stdlib's encodings is, before the program's first line
        bundled._stdlib_zip()
        import hpc_pkg.later
        print(hpc_pkg.later.WHERE.startswith("/proc/"))
    """)
    assert res.stdout.strip() == "True", res.stderr


@linux
def test_the_programs_modules_are_read_from_the_running_program(tmp_path):
    (tmp_path / "_MEI").mkdir()
    res = started(tmp_path / "_MEI", {}, """
        import os, types
        archive = types.SimpleNamespace(_filename=os.path.realpath(sys.executable))
        sys.modules["pyimod02_importers"] = types.SimpleNamespace(pyz_archive=archive)
        bundled.BUILT = {"x": "0"}
        bundled._own_archive()
        print(archive._filename)
        archive._filename = os.path.realpath(sys.argv[2])
        try:
            bundled._own_archive()
        except SystemExit as e:
            print("refused", e)
    """)
    lines = res.stdout.splitlines()
    assert lines[0] == "/proc/self/exe" and lines[1].startswith("refused"), res.stderr


def test_check_all_names_every_file_that_isnt_what_the_build_recorded(program):
    assert bundled.check_all() == []
    (program / "bin" / "hpc-hub-askpass").write_text("changed")
    (program / "hpc_hub" / "locales" / "en.json").unlink()
    assert bundled.check_all() == ["bin/hpc-hub-askpass", "hpc_hub/locales/en.json (FileNotFoundError)"]


# -- the backend reads and hands out its files this way -------------------------------------------------------------

@pytest.fixture
def repo_as_program(monkeypatch):
    """This repository taken for the unpacked program, every file recorded as it is."""
    built = {}
    for top in ("hpc_hub", "bin"):
        for f in (ROOT / top).rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                built[f.relative_to(ROOT).as_posix()] = sha(f.read_bytes())
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(ROOT), raising=False)
    monkeypatch.setattr(bundled, "BUILT", built)
    monkeypatch.setattr(bundled, "_pins", {})
    yield built
    for _, fd in bundled._pins.values():
        os.close(fd)


def _sizing():
    from hpc_hub.compute import job_size
    return job_size.install_line()


def _guard():
    from hpc_hub.agents import permissions
    return permissions.save_command(permissions.Permissions(trash=True, ask=set()))


def _lock():
    from hpc_hub.agents.lock import remote
    return remote._install_bin(None)


def _multirun_command():
    from hpc_hub.multirun import install
    return install.install_line()


def _multirun_skill():
    from hpc_hub.multirun import install
    return install.skill_text()


def _run_scripts():
    from hpc_hub.multirun import run_files
    return run_files.scripts()


def _backup():
    from hpc_hub.backup import scan
    return scan.remote_source("classify", "summarize")


def _note():
    from hpc_hub.agents import notes
    return notes.hub_note()


def _skills():
    from hpc_hub.agents import skills
    return skills.catalog()


def _words():
    from hpc_hub.core import text
    text._english.cache_clear()
    try:
        return text._english()
    finally:
        text._english.cache_clear()


READS = [(_sizing, "hpc_hub/compute/sizing/size_measure.py"), (_guard, "hpc_hub/agents/guard_files/guard.py"),
         (_guard, "hpc_hub/agents/guard_files/trash"), (_lock, "hpc_hub/agents/guard_files/remote_lock.py"),
         (_multirun_command, "hpc_hub/multirun/hpchub"), (_multirun_skill, "hpc_hub/multirun/skill/SKILL.md"),
         (_run_scripts, "hpc_hub/multirun/bin/claim.sh"), (_backup, "hpc_hub/backup/classify.py"),
         (_note, "hpc_hub/agents/guard_files/hub_note.md"), (_words, "hpc_hub/locales/en.json"),
         (_skills, "hpc_hub/agents/skill_catalog/tdd/SKILL.md")]


@pytest.mark.parametrize(("read", "rel"), READS, ids=[rel for _, rel in READS])
def test_what_the_backend_reads_of_its_own_is_checked(repo_as_program, read, rel):
    read()  # as the build made them: read
    repo_as_program[rel] = "0" * 64  # not what the build made
    with pytest.raises(bundled.Changed):
        read()


def test_a_skill_the_build_didnt_make_isnt_listed(repo_as_program, tmp_path):
    from hpc_hub.agents import skills

    names = {s.name for s in skills.catalog()}
    assert names and all(not s.path.startswith(str(tmp_path)) for s in skills.catalog())
    built = {rel for rel in repo_as_program if rel.startswith("hpc_hub/agents/skill_catalog/")}
    folder = "hpc_hub/agents/skill_catalog/tdd/"
    for rel in [r for r in built if r.startswith(folder)]:
        del repo_as_program[rel]
    assert {s.name for s in skills.catalog()} == names - {"tdd"}


@linux
def test_ssh_is_given_the_askpass_and_its_script_as_checked_copies(repo_as_program):
    from hpc_hub.connect import askpass_server

    env = askpass_server.AskpassServer.__new__(askpass_server.AskpassServer)
    env.path = Path("/nonexistent/sock")
    got = askpass_server.AskpassServer.env(env, "t")
    assert got["SSH_ASKPASS"].startswith(f"/proc/{os.getpid()}/fd/")
    assert got[bundled.ASKPASS_PY_ENV].startswith(f"/proc/{os.getpid()}/fd/")
    assert Path(got[bundled.ASKPASS_PY_ENV]).read_bytes() == (ROOT / "hpc_hub" / "connect" / "askpass.py").read_bytes()


def test_the_helper_scripts_run_the_script_they_are_told_of():
    for name, env in (("hpc-hub-askpass", bundled.ASKPASS_PY_ENV), ("hpc-hub-sso", bundled.SSO_PY_ENV)):
        assert f'"${{{env}:-$here/../hpc_hub/connect/' in (ROOT / "bin" / name).read_text()


@pytest.mark.parametrize("module", ["hpc_hub/pdf/readaloud/narration.py", "hpc_hub/pdf/readaloud/words.py"])
def test_the_read_aloud_workers_are_run_from_checked_copies(module):
    src = (ROOT / module).read_text(encoding="utf-8")
    assert "str(WORKER)" not in src and "bundled.pinned(WORKER)" in src


@linux
def test_openconnect_is_given_the_sign_in_window_and_its_script_as_checked_copies(repo_as_program, monkeypatch):
    from hpc_hub.connect import vpn
    from hpc_hub.core.config import ClusterConfig, VpnSettings
    from hpc_hub.core.paths import SSO_BIN

    cfg = ClusterConfig(id="example", name="Example", host="login.example.edu",
                        vpn=VpnSettings(enabled=True, gateway="vpn.example.edu"))
    v = vpn.Vpn(cfg, lambda _: None)
    v.external_browser = str(SSO_BIN)
    seen = []

    def fake_run(argv, answer, log, **k):
        seen.append((argv, k))
        return 1, [], []

    monkeypatch.setattr(vpn, "run_interactive", fake_run)
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: None)
    with pytest.raises(vpn.VpnError):
        v.authenticate("jdoe", "pw", lambda _: None, lambda: None, env={"HOME": "/home/jdoe"})
    argv, k = seen[0]
    program = argv[argv.index("--external-browser") + 1]
    assert program.startswith(f"/proc/{os.getpid()}/fd/") and k["with_window"]
    script = k["env"][bundled.SSO_PY_ENV]
    assert Path(script).read_bytes() == (ROOT / "hpc_hub" / "connect" / "sso.py").read_bytes()
    assert k["env"]["HOME"] == "/home/jdoe"


class Shell:
    """A cluster that is this computer: commands run in bash, with HOME a folder of the test's."""

    def __init__(self, home: Path):
        self.home, self.ran = home, []

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "HOME": str(self.home)})


@pytest.mark.skipif(sys.platform == "win32", reason="the cluster's shell")
def test_one_of_the_programs_skills_goes_to_the_cluster_as_it_was_built(repo_as_program, monkeypatch, tmp_path):
    from hpc_hub.agents import skills
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "upload", lambda *a: pytest.fail("copied by its path"))
    sk = next(s for s in skills.catalog() if Path(s.path).name == "improve-codebase-architecture")
    shell = Shell(tmp_path)
    skills.install_local(shell, [sk], ["claude"])
    sent = tmp_path / ".claude" / "skills" / "improve-codebase-architecture"
    want = {f.relative_to(sk.path).as_posix(): f.read_bytes() for f in Path(sk.path).rglob("*") if f.is_file()}
    assert {f.relative_to(sent).as_posix(): f.read_bytes() for f in sent.rglob("*") if f.is_file()} == want
    assert max(len(c) for c in shell.ran) < 100_000  # one argument of a command line: at most 128 KiB (Linux)

    repo_as_program[next(rel for rel in repo_as_program if rel.startswith(
        "hpc_hub/agents/skill_catalog/improve-codebase-architecture/"))] = "0" * 64
    with pytest.raises(bundled.Changed):
        skills.install_local(shell, [sk], ["claude"])
