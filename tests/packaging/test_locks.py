"""The frozen backend's Python libraries are pinned per system (packaging/locks/, made by packaging/lock_deps.py from
packaging/requirements-backend.txt), installed by hash in the Build workflow, and listed in an SBOM per release."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")


def load(name: str):
    # by its path: "packaging" is also the name of a library Python tools install
    spec = importlib.util.spec_from_file_location(name, ROOT / "packaging" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lock_deps = load("lock_deps")
sbom = load("sbom")
SYS_PLATFORM = {"linux": "linux", "windows": "win32", "macos": "darwin"}
RELOCK = "a lock is behind packaging/requirements-*.txt: run python packaging/lock_deps.py"


def named(system: str) -> list[str]:
    """The libraries requirements-backend.txt names for this system (markers: sys_platform ==/!= only)."""
    out = []
    for line in lock_deps.INPUT.read_text(encoding="utf-8").splitlines():
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        if not line:
            continue
        spec, _, marker = line.partition(";")
        if marker.strip():
            m = re.fullmatch(r"""\s*sys_platform\s*(==|!=)\s*["']([^"']+)["']\s*""", marker)
            assert m, f"teach this test the marker {marker!r}"
            if (SYS_PLATFORM[system] == m.group(2)) != (m.group(1) == "=="):
                continue
        out.append(sbom.norm(re.match(r"[A-Za-z0-9._-]+", spec.strip()).group(0)))
    return out


@pytest.mark.parametrize("system", list(lock_deps.PLATFORMS))
def test_each_system_has_a_lock_of_the_current_input(system):
    lock = lock_deps.lock_path(system)
    assert lock.exists(), RELOCK
    assert f"sha256 {lock_deps.input_hash()}" in lock.read_text(encoding="utf-8").split("\n", 2)[1], RELOCK


@pytest.mark.parametrize("system", list(lock_deps.PLATFORMS))
def test_every_library_the_input_names_is_pinned_with_hashes(system):
    pins = sbom.parse(lock_deps.lock_path(system).read_text(encoding="utf-8"))
    for name in named(system):
        assert name in pins, f"{name}: {RELOCK}"
    for name, pin in pins.items():
        assert re.fullmatch(r"[0-9][0-9A-Za-z.+!-]*", pin["version"]), name
        assert pin["hashes"], f"{name} has no hash"
    assert "jeepney" in named("linux") and "jeepney" not in named("windows")  # the marker is read



@pytest.mark.parametrize("system", list(lock_deps.PLATFORMS))
def test_the_test_lock_is_current_and_has_the_backends_versions(system):
    lock = lock_deps.tests_lock_path(system)
    assert lock.exists(), RELOCK
    assert f"sha256 {lock_deps.tests_input_hash()}" in lock.read_text(encoding="utf-8").split("\n", 2)[1], RELOCK
    tests = sbom.parse(lock.read_text(encoding="utf-8"))
    for name, pin in sbom.parse(lock_deps.lock_path(system).read_text(encoding="utf-8")).items():
        assert tests.get(name, {}).get("version") == pin["version"], f"{name}: {RELOCK}"
    for name in ("pytest", "ruff"):
        assert name in tests, f"{name}: {RELOCK}"
    assert all(pin["hashes"] for pin in tests.values())


def test_the_test_jobs_install_by_hash():
    """No pip install from a range in CI: every one takes a lock, checked by hash (Scorecard's Pinned
    dependencies), wheels only (an sdist runs its setup.py). Fedora's job too: its Python is newer than the locks'
    3.12, but the Linux lock has every wheel's hash of each pinned version."""
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        wf, text = path.name, path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if "pip install" not in line:
                continue
            assert re.search(r"--require-hashes --only-binary '?:all:'? -r \S*locks/", line), (wf, line)

def test_the_input_hash_ignores_windows_line_endings(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"keyring>=25\nasyncssh\n")
    (tmp_path / "b.txt").write_bytes(b"keyring>=25\r\nasyncssh\r\n")
    assert lock_deps.input_hash(tmp_path / "a.txt") == lock_deps.input_hash(tmp_path / "b.txt")


def test_the_locks_are_for_the_builds_python():
    assert f'python-version: "{lock_deps.PYTHON}"' in BUILD


def test_the_release_build_installs_the_lock_by_hash():
    step = BUILD[BUILD.index("- name: Frozen backend\n"):BUILD.index("- name: Frozen backend answers")]
    assert 'pip install --require-hashes --only-binary :all: -r "packaging/locks/backend-$os.txt"' in step
    assert "requirements-backend.txt" not in step
    # a changed lock makes a new frozen backend, not the cached one
    cached = BUILD[BUILD.index("- name: Frozen backend from an earlier build"):BUILD.index("- name: Frozen backend\n")]
    assert "packaging/locks/*.txt" in cached


def test_the_release_has_an_sbom_per_system_built():
    job = BUILD[BUILD.index("\n  release:\n"):]
    assert 'python3 packaging/sbom.py "packaging/locks/backend-$os.txt" "out/HPC-Hub_${V}_backend_$os.cdx.json"' in job
    assert job.index("packaging/sbom.py") < job.index("- name: Publish the beta")


LOCK = """\
# The frozen backend's Python libraries on linux, Python 3.12. Made by python packaging/lock_deps.py
# from packaging/requirements-backend.txt, sha256 0000. Don't edit: change that file and run it.
altgraph==0.17.5 \\
    --hash=sha256:{a}
    # via pyinstaller
cryptography==51.0.1 \\
    --hash=sha256:{b} \\
    --hash=sha256:{c}
    # via
    #   -r packaging/requirements-backend.txt
    #   keyring
Jaraco.Classes==3.4.0 \\
    --hash=sha256:{d}
    # via keyring
keyring==25.7.0 \\
    --hash=sha256:{e}
    # via -r packaging/requirements-backend.txt
pyinstaller==6.22.3 \\
    --hash=sha256:{f}
    # via -r packaging/requirements-backend.txt
""".format(**{k: k * 64 for k in "abcdef"})


def test_the_sbom_lists_each_pin_with_its_hashes_and_who_needs_it():
    doc = sbom.sbom(LOCK, "0.3.0", "linux", "2026-01-01T00:00:00Z", "urn:uuid:00000000-0000-0000-0000-000000000000")
    assert doc["bomFormat"] == "CycloneDX" and doc["specVersion"] == "1.6"
    assert doc["metadata"]["component"]["version"] == "0.3.0"
    comps = {c["name"]: c for c in doc["components"]}
    assert sorted(comps) == ["altgraph", "cryptography", "jaraco-classes", "keyring", "pyinstaller"]
    assert comps["cryptography"]["purl"] == "pkg:pypi/cryptography@51.0.1"
    assert [h["content"] for h in comps["cryptography"]["hashes"]] == ["b" * 64, "c" * 64]
    # PyInstaller's bootloader ships; what only PyInstaller needs freezes the backend but doesn't run in it
    assert {n: c["scope"] for n, c in comps.items()} == {
        "altgraph": "excluded", "cryptography": "required", "jaraco-classes": "required", "keyring": "required",
        "pyinstaller": "required"}
    deps = {d["ref"]: d["dependsOn"] for d in doc["dependencies"]}
    assert deps["hpc-hub-backend"] == ["pkg:pypi/cryptography@51.0.1", "pkg:pypi/keyring@25.7.0",
                                       "pkg:pypi/pyinstaller@6.22.3"]
    assert deps["pkg:pypi/keyring@25.7.0"] == ["pkg:pypi/cryptography@51.0.1", "pkg:pypi/jaraco-classes@3.4.0"]
    assert deps["pkg:pypi/pyinstaller@6.22.3"] == ["pkg:pypi/altgraph@0.17.5"]


def test_the_sbom_script_writes_json_for_a_real_lock(tmp_path):
    out = tmp_path / "HPC-Hub_0.3.0_backend_windows.cdx.json"
    sbom.main([str(lock_deps.lock_path("windows")), str(out), "0.3.0"])
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["metadata"]["component"]["properties"] == [{"name": "hpc-hub:system", "value": "windows"}]
    names = {c["name"] for c in doc["components"]}
    assert set(named("windows")) <= names
    assert all(c["hashes"] for c in doc["components"])
