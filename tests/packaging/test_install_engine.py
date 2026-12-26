"""packaging/install-engine.sh with a made-up .deb: what it puts where, and what it refuses."""

import os
import shutil
import stat
import subprocess
import sys

import pytest

from tests.packaging.test_release import EVERY_SYSTEM, SCRIPT, built, release

INSTALLER = SCRIPT.with_name("install-engine.sh")
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or os.uname().machine != "x86_64" or not shutil.which("dpkg-deb")
    or os.getuid() == 0, reason="the engine's installer is for Ubuntu and Debian on x86_64, not as root")


def deb(tmp_path, backend: str):
    root = tmp_path / "deb"
    for name, text in (("usr/bin/hpc-hub-backend", backend), ("usr/bin/hpc-hub", "the app"),
                       ("usr/lib/HPC Hub/vpn/hpc-hub-vpn-tunnel", "#!/bin/sh\n"),
                       ("DEBIAN/control", "Package: hpc-hub\nVersion: 1\nArchitecture: amd64\nMaintainer: x\n"
                                          "Description: x\n")):
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        f.chmod(0o644 if name.startswith("DEBIAN") else 0o755)
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", root, tmp_path / "x.deb"], check=True,
                   capture_output=True)
    return tmp_path / "x.deb"


def install(tmp_path, **more):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    tools = tmp_path / "tools"  # nothing here may reach this computer's systemd or the network
    tools.mkdir(exist_ok=True)
    for name in ("systemctl", "loginctl", "curl"):
        (tools / name).write_text("#!/bin/sh\nexit 1\n")
        (tools / name).chmod(0o755)
    return home, subprocess.run(["sh", str(INSTALLER)], capture_output=True, text=True, timeout=60, env={
        "PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(home), "TMPDIR": str(tmp_path), **more})


def test_it_installs_two_programs_a_command_and_a_service(tmp_path):
    package = deb(tmp_path, '#!/bin/sh\necho "hpc-hub-engine 9.9 $HPC_HUB_RESOURCES $*"\n')
    home, res = install(tmp_path, HPCHUB_DEB=str(package))
    assert res.returncode == 0, res.stderr
    lib = home / ".local/lib/hpc-hub-engine"
    assert sorted(str(p.relative_to(lib)) for p in lib.rglob("*") if p.is_file()) == [
        "hpc-hub-backend", "vpn/hpc-hub-vpn-tunnel"]
    assert stat.S_IMODE(lib.stat().st_mode) == 0o700
    out = subprocess.run([home / ".local/bin/hpc-hub-engine", "run", "x", "a  b"], env={"HOME": str(home)},
                         capture_output=True, text=True).stdout
    assert out == f"hpc-hub-engine 9.9 {lib} --engine run x a  b\n"
    unit = (home / ".config/systemd/user/hpc-hub-engine.service").read_text()
    assert "ExecStart=%h/.local/bin/hpc-hub-engine serve" in unit and "Restart=no" in unit


def test_a_release_without_the_engine_installs_nothing(tmp_path):
    home, res = install(tmp_path, HPCHUB_DEB=str(deb(tmp_path, "#!/bin/sh\necho '{\"ready\": true}'\n")))
    assert res.returncode == 1 and "no server engine yet" in res.stderr
    assert list(home.iterdir()) == []


def download(tmp_path, sums: str):
    """curl that hands out a made-up release."""
    package = deb(tmp_path, '#!/bin/sh\necho "hpc-hub-engine 9.9"\n')
    home, _ = install(tmp_path)
    (tmp_path / "sums").write_text(sums)
    (tmp_path / "json").write_text('{"tag_name": "v9.9",\n "name": "HPC-Hub_9.9_linux_amd64.deb"}\n')
    (tmp_path / "tools" / "curl").write_text(
        f'#!/bin/sh\nfor url; do :; done\ncase $url in *api.github*) cat {tmp_path}/json ;; '
        f'*.deb) cp {package} "$3" ;; *SHA256SUMS.txt) cp {tmp_path}/sums "$3" ;; esac\n')
    env = {"PATH": f"{tmp_path / 'tools'}:{os.environ['PATH']}", "HOME": str(home), "TMPDIR": str(tmp_path)}
    return package, lambda: subprocess.run(["sh", str(INSTALLER)], capture_output=True, text=True, timeout=60, env=env)


def test_a_download_is_checked_against_the_release(tmp_path):
    import hashlib
    package, run = download(tmp_path, "0" * 64 + "  HPC-Hub_9.9_linux_amd64.deb\n")
    res = run()
    assert res.returncode == 1 and "doesn't match the release's checksum" in res.stderr
    assert not (tmp_path / "home" / ".local").exists()
    right = hashlib.sha256(package.read_bytes()).hexdigest()
    (tmp_path / "sums").write_text(f"{right}  HPC-Hub_9.9_linux_amd64.deb\n")
    res = run()
    assert res.returncode == 0 and "Checked" in res.stdout, res.stderr


@pytest.mark.parametrize("name", ["install.sh", "install-engine.sh"])
def test_a_download_that_was_cut_off_does_nothing(tmp_path, name):
    lines = SCRIPT.with_name(name).read_text().splitlines()
    (tmp_path / "bin").mkdir()
    for tool in ("curl", "uname", "mkdir", "mktemp", "id"):
        (tmp_path / "bin" / tool).write_text(f"#!/bin/sh\necho {tool} >> {tmp_path}/ran\nexit 1\n")
        (tmp_path / "bin" / tool).chmod(0o755)
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path / "home")}
    for cut in (*range(1, len(lines), 7), len(lines) - 1):
        subprocess.run(["sh"], input="\n".join(lines[:cut]), env=env, capture_output=True, text=True, timeout=20)
        assert not (tmp_path / "ran").exists(), cut
    subprocess.run(["sh"], input="\n".join(lines) + "\n", env=env, capture_output=True, text=True, timeout=20)
    assert (tmp_path / "ran").exists()  # the control


@pytest.mark.skipif(not os.path.isdir("/run/systemd/system"), reason="lingering is systemd's")
def test_lingering_is_never_turned_on_without_a_word(tmp_path):
    package = deb(tmp_path, '#!/bin/sh\necho "hpc-hub-engine 9.9"\n')
    install(tmp_path)
    (tmp_path / "tools" / "loginctl").write_text(f"#!/bin/sh\necho $* >> {tmp_path}/linger\n")
    (tmp_path / "tools" / "id").write_text('#!/bin/sh\n[ "$1" = -un ] && echo nobody-here || echo 1234\n')
    (tmp_path / "tools" / "id").chmod(0o755)
    env = {"PATH": f"{tmp_path / 'tools'}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"),
           "TMPDIR": str(tmp_path), "HPCHUB_DEB": str(package)}
    out = subprocess.run(["sh", str(INSTALLER)], capture_output=True, text=True, timeout=60, env=env).stdout
    assert (tmp_path / "linger").read_text() == "enable-linger\n"
    assert "Turned on lingering for nobody-here" in out and "disable-linger" in out


def test_it_goes_into_each_release(tmp_path):
    release.collect(built(tmp_path / "in", EVERY_SYSTEM), tmp_path / "rel", "0.2.9", "", "2026-12-05T20:00:00Z")
    assert (tmp_path / "rel" / "install-engine.sh").read_text() == INSTALLER.read_text()
    release.collect(built(tmp_path / "in2", EVERY_SYSTEM), tmp_path / "beta", "0.2.9", "", "2026-12-05T20:00:00Z",
                    beta=True)
    assert "\nbeta=1\n" in (tmp_path / "beta" / "install-engine.sh").read_text()
