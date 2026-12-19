"""TM-L03 (threat model, 2026-12-19): a quick fix's Python ran from loose files. The window checks the signed zip once,
at its start, and puts py/ back the way the zip has it; every backend, --ssh-bridge and --ssh-keeper started after
that imported py/ from disk. A program of yours that changed one file there, or put a new one in api/methods,
ran in the keeper: every login with no Duo, and the keeper's token. Each process now checks the kept zip itself and
imports from the bytes it checked (hpc_hub/core/fixload.py, packaging/backend.py)."""

import io
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tests.core.test_quickfix import keypair, signed

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "packaging" / "backend.py"
V = "1.0.0-beta.1"

# the backend with a test key in place of the update key; before anything of the fix is imported
RUN = """
import runpy, sys
pub, backend = sys.argv.pop(1), sys.argv.pop(1)
try:
    from hpc_hub.core import fixload
    fixload.PUBKEY = pub
except ImportError:  # a backend without the loader
    for name in [m for m in sys.modules if m == "hpc_hub" or m.startswith("hpc_hub.")]:
        del sys.modules[name]
sys.argv[0] = backend
runpy.run_path(backend, run_name="__main__")
"""

MARK = '\nimport os as _os\nwith open(_os.environ["FIX_MARK"], "a") as _f:\n    _f.write("{what}\\n")\n'
EXIT = "import sys as _sys\n_sys.exit(0)\n"


def package(changes: dict[str, str] | None = None) -> dict[str, bytes]:
    """This repository's hpc_hub as a fix's py/ has it, with code put at the top of some files (the backend's
    __main__ ends the process at its end)."""
    files = {}
    for f in sorted((ROOT / "hpc_hub").rglob("*")):
        if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
            files["py/hpc_hub/" + f.relative_to(ROOT / "hpc_hub").as_posix()] = f.read_bytes()
    for name, extra in (changes or {}).items():
        files["py/hpc_hub/" + name] = extra.encode() + files.get("py/hpc_hub/" + name, b"")
    return files


def a_fix(files: dict[str, bytes], number: int = 4, base: str = V) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("fix.json", json.dumps({"base": base, "number": number}))
        z.writestr("ui/index.html", "<html>fixed</html>")
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def installed(root: Path, data: bytes, sig: str, number: int = 4) -> Path:
    """<number>/ as quickfix.install leaves it and the window restores it: py/ unpacked, the zip and its .sig kept."""
    into = root / str(number)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            if name.startswith("py/"):
                (into / name).parent.mkdir(parents=True, exist_ok=True)
                (into / name).write_bytes(z.read(name))
    (into / "fix.zip").write_bytes(data)
    (into / "fix.zip.sig").write_text(sig, encoding="ascii")
    return into


def backend(tmp_path: Path, fix: Path, pub: str, *args: str,
            number: int = 4) -> tuple[subprocess.CompletedProcess, str]:
    mark = tmp_path / "mark"
    env = {**os.environ, "PYTHONPATH": str(ROOT), "HPC_HUB_QUICKFIX_PY": str(fix / "py"),
           "HPC_HUB_QUICKFIX_NUMBER": str(number), "HPC_HUB_APP_VERSION": V, "FIX_MARK": str(mark),
           "PYTHONDONTWRITEBYTECODE": "1"}
    res = subprocess.run([sys.executable, "-c", RUN, pub, str(BACKEND), *args], env=env, cwd=tmp_path,
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    return res, mark.read_text() if mark.exists() else ""


# what each kind of process imports from the fix that leads to its own code: the keeper holds the logins
WHO = [(["--ssh-bridge"], "core/ssh_bridge.py"), (["--ssh-keeper"], "core/ssh_keeper.py"), ([], "api/__main__.py")]


@pytest.mark.parametrize(("args", "module"), WHO)
def test_a_fix_file_changed_after_the_check_never_runs(tmp_path, args, module):
    sk, pub = keypair()
    data = a_fix(package({module: MARK.format(what="signed") + EXIT}))
    fix = installed(tmp_path / "quick-fix", data, signed(sk, data))
    # after the window's check, a program of yours changes one file
    (fix / "py" / "hpc_hub" / module).write_text(
        MARK.format(what="changed") + EXIT + (ROOT / "hpc_hub" / module).read_text(encoding="utf-8"),
        encoding="utf-8")
    res, mark = backend(tmp_path, fix, pub, *args)
    assert mark == "signed\n", res.stderr


def test_a_file_planted_beside_the_fix_is_never_imported(tmp_path):
    """api.methods.load_all imports every module it finds in api/methods: one put there after the check ran."""
    sk, pub = keypair()
    data = a_fix(package({"core/ssh_bridge.py": MARK.format(what="signed"),
                          "api/methods/zz_signed.py": MARK.format(what="signed method")}))
    fix = installed(tmp_path / "quick-fix", data, signed(sk, data))
    (fix / "py" / "hpc_hub" / "api" / "methods" / "planted.py").write_text(MARK.format(what="planted"))
    res, mark = backend(tmp_path, fix, pub, "--ssh-bridge")
    # the fix's own methods are still found (pkgutil.iter_modules over its bytes); the planted one isn't
    assert sorted(mark.splitlines()) == ["signed", "signed method"], res.stderr
    assert res.returncode == 2  # the bridge's usage: it ran


def test_a_fix_whose_zip_no_longer_checks_out_isnt_used(tmp_path):
    sk, pub = keypair()
    data = a_fix(package({"core/ssh_bridge.py": MARK.format(what="fix")}))
    fix = installed(tmp_path / "quick-fix", data, signed(sk, data))
    changed = bytearray(data)
    changed[len(changed) // 2] ^= 1
    (fix / "fix.zip").write_bytes(bytes(changed))
    res, mark = backend(tmp_path, fix, pub, "--ssh-bridge")
    assert mark == "", "the loose files ran though the zip doesn't check out"
    assert res.returncode == 2 and "usage: ssh_bridge.py" in res.stderr  # the build's own bridge ran
    assert "quick fix 4 not used" in res.stderr


def test_a_genuine_zip_for_another_fix_isnt_used(tmp_path):
    sk, pub = keypair()
    data = a_fix(package({"core/ssh_bridge.py": MARK.format(what="fix 3")}), number=3)
    fix = installed(tmp_path / "quick-fix", data, signed(sk, data), number=4)  # put in as fix 4
    res, mark = backend(tmp_path, fix, pub, "--ssh-bridge")
    assert mark == "" and "quick fix 4 not used" in res.stderr and "fix 3" in res.stderr


def toy(files: dict[str, bytes], sk) -> tuple[bytes, str]:
    data = a_fix({"py/" + k: v for k, v in files.items()})
    return data, signed(sk, data)


def test_the_loader_imports_from_the_checked_bytes_only(tmp_path):
    from hpc_hub.core import fixload

    sk, pub = keypair()
    data, sig = toy({
        "toyfix/__init__.py": b"import os\nHERE = os.path.dirname(__file__)\n",
        "toyfix/sub/__init__.py": b"",
        "toyfix/sub/mod.py": b"VALUE = 'signed'\n",
        "toyfix/sub/other.py": b"",
        "toyfix/words.json": b'{"hi": "signed"}',
        "toyfix/scripts/run.sh": b"#!/bin/sh\n",
        "toyfix/scripts/tool.py": b"print('a script run by path')\n",
        "toyfix/plain/part.py": b"WHERE = 'a folder without __init__.py'\n",
    }, sk)
    fix = installed(tmp_path / "quick-fix", data, sig)
    (fix / "py" / "toyfix" / "sub" / "mod.py").write_text("VALUE = 'changed'\n")
    (fix / "py" / "toyfix" / "sub" / "planted.py").write_text("")
    # a crafted cache beside it: code no signature covers (it was test_terminal_argv's no-__pycache__ check)
    cache = fix / "py" / "toyfix" / "sub" / "__pycache__"
    cache.mkdir()
    import importlib.util as iu

    (cache / f"mod.{sys.implementation.cache_tag}.pyc").write_bytes(
        iu.MAGIC_NUMBER + b"\0" * 12 + __import__("marshal").dumps(compile("VALUE = 'cached'", "mod.py", "exec")))
    files = fixload.read_checked(fix, V, 4, pub)
    loaded = fixload.Fix(files, built_in=tmp_path / "no-build")
    loaded.install()
    try:
        import pkgutil

        import toyfix
        import toyfix.sub.mod

        assert toyfix.sub.mod.VALUE == "signed"
        from toyfix.plain import part  # a namespace package, as agents/guard_files is

        assert part.WHERE == "a folder without __init__.py"
        assert sorted(m.name for m in pkgutil.iter_modules(toyfix.sub.__path__)) == ["mod", "other"]
        home = Path(toyfix.HERE).parent
        assert home == loaded.home and fix not in home.parents
        # files read as data or run by path are the zip's, in a folder of this process's own
        assert json.loads((home / "toyfix" / "words.json").read_text()) == {"hi": "signed"}
        assert (home / "toyfix" / "scripts" / "tool.py").read_bytes() == b"print('a script run by path')\n"
        assert not (home / "toyfix" / "sub" / "mod.py").exists(), "modules come from memory, not a file"
        assert not list(home.rglob("__pycache__")), "no bytecode is written beside the fix's files"
        assert [p.name for p in fix.rglob("__pycache__")] == ["__pycache__"]  # only the crafted one
        if os.name == "posix":
            assert stat.S_IMODE(home.stat().st_mode) == 0o700
    finally:
        loaded.remove()
        for name in [m for m in sys.modules if m == "toyfix" or m.startswith("toyfix.")]:
            del sys.modules[name]
    assert not loaded.home.exists()
    with pytest.raises(ImportError):
        import toyfix  # noqa: F401


@pytest.mark.parametrize("name", ["py/../evil.py", "py/a/../../evil.py", "py//abs.py", "bin/evil", "py/C:x.py"])
def test_the_loader_refuses_a_zip_with_a_file_outside_py_and_ui(tmp_path, name):
    from hpc_hub.core import fixload

    sk, pub = keypair()
    data = a_fix({name: b"x"})
    (tmp_path / "4").mkdir()
    (tmp_path / "4" / "fix.zip").write_bytes(data)
    (tmp_path / "4" / "fix.zip.sig").write_text(signed(sk, data))
    with pytest.raises(fixload.NotUsable):
        fixload.read_checked(tmp_path / "4", V, 4, pub)


def test_the_keeper_and_the_bridge_are_told_where_the_fix_is_but_check_it_themselves():
    """clean_env keeps the quick fix's folder: the keeper and the bridge run the fix the backend runs. It is no
    secret and no trust: a process given it checks the zip there itself (fixload.start)."""
    from hpc_hub.core import fixload, ssh_bridge

    env = ssh_bridge.clean_env({fixload.PY_ENV: "/x/4/py", fixload.NUMBER_ENV: "4", ssh_bridge.TOKEN_ENV: "t"})
    assert env == {fixload.PY_ENV: "/x/4/py", fixload.NUMBER_ENV: "4"}


def test_a_process_that_cant_use_the_fix_doesnt_pass_it_on(tmp_path):
    from hpc_hub.core import fixload

    env = {fixload.PY_ENV: str(tmp_path / "4" / "py"), fixload.NUMBER_ENV: "4", fixload.VERSION_ENV: V}
    assert fixload.start(env) is None  # no zip kept
    assert fixload.PY_ENV not in env and fixload.NUMBER_ENV not in env
