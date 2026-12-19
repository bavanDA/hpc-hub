import os
import subprocess

import pytest

from hpc_hub.globus import personal
from tests.helpers import on_linux_cluster


def test_personal_start_and_offline():
    cmd = personal.start_command(["/project/my group/me"])
    assert cmd.endswith("_ '/project/my group/me'")
    assert personal.offline("The Globus Connect Personal endpoint 'w (1)' is not currently connected to Globus")
    assert not personal.offline("Permission denied")
    assert personal.denied("PermissionDenied: Permission denied to path /scratch/mygroup/jdoe")
    assert not personal.denied("Directory not found")


@on_linux_cluster
def test_personal_start_again_with_new_folders(tmp_path):
    """Running with mygroup's folders only; asked for a new group's too: stopped, then started with all of them."""
    gcp = tmp_path / "globusconnectpersonal-3.2.0"
    gcp.mkdir()
    log, running = tmp_path / "log", tmp_path / "running"
    running.write_text("rw~/,rw/a,rw/a")
    (gcp / "globusconnectpersonal").write_text(f"""#!/bin/bash
echo "$@" >> {log}
case "$1" in
  -status) [ -s {running} ] ;;
  -stop) : > {running} ;;
  -start) echo "$3" > {running} ;;
esac
""")
    (gcp / "globusconnectpersonal").chmod(0o755)
    fake_ps = tmp_path / "bin"
    fake_ps.mkdir()
    line = f"./globusconnectpersonal -start -restrict-paths $(cat {running})"
    (fake_ps / "ps").write_text(f"#!/bin/bash\necho \"{line}\"\n")
    (fake_ps / "ps").chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{fake_ps}:{os.environ['PATH']}"}
    same = subprocess.run(["bash", "-c", personal.start_command(["/a"])], env=env, capture_output=True, text=True)
    assert same.returncode == 0 and "-stop" not in log.read_text()
    new = subprocess.run(["bash", "-c", personal.start_command(["/a", "/b"])], env=env, capture_output=True, text=True)
    assert new.returncode == 0, new.stderr
    assert "-stop" in log.read_text() and running.read_text().strip() == "rw~/,rw/a,rw/a,rw/b,rw/b"
    log.write_text("")
    again = subprocess.run(["bash", "-c", personal.start_command(["/a", "/b"], restart=True)], env=env, text=True,
                           capture_output=True, timeout=30)
    assert again.returncode == 0 and "-stop" in log.read_text()  # the same folders, but asked to restart


def _fake_gcp(tmp_path, running: str):
    """A stand-in Globus Connect Personal in tmp_path (the home), running with these -restrict-paths."""
    gcp = tmp_path / "globusconnectpersonal-3.3.1"
    gcp.mkdir()
    log, now = tmp_path / "log", tmp_path / "running"
    now.write_text(running)
    (gcp / "globusconnectpersonal").write_text(f"""#!/bin/bash
echo "$@" >> {log}
case "$1" in
  -status) [ -s {now} ] ;;
  -stop) : > {now} ;;
  -start) printf '%s' "$3" > {now} ;;
esac
""")
    (gcp / "globusconnectpersonal").chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    line = f'printf "./globusconnectpersonal -start -restrict-paths %s\\n" "$(cat {now})"'
    (bin_dir / "ps").write_text(f"#!/bin/bash\n{line}\n")
    (bin_dir / "ps").chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    return env, log, now


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="TM-C06: Globus Connect Personal shares rw~/ whole, so a stolen Globus "
                   "session can write ~/.ssh/authorized_keys or ~/.bashrc")
def test_personal_never_shares_the_dotfiles_of_home(tmp_path):
    """TM-C06: home and the storage folders are shared read-write, but never home's dot files and folders (.ssh,
    .bashrc, .profile, .config...): by the path you know and by its real path."""
    env, log, now = _fake_gcp(tmp_path, "rw~/")
    got = subprocess.run(["bash", "-c", personal.start_command(["/project/a"])], env=env, capture_output=True,
                         text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    rules = now.read_text().split(",")
    assert "-stop" in log.read_text()  # one started by an older HPC Hub, sharing all of home: started again
    assert rules[0] == "rw~/" and "N~/.*" in rules and f"N{os.path.realpath(tmp_path)}/.*" in rules
    assert "rw/project/a" in rules


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="sibling of TM-C06: a folder with a space is read back cut at the space, so "
                   "Globus Connect Personal is stopped and started again (cutting off transfers) at every start; a "
                   "comma, %, * or [ in a folder's name changes what is shared")
def test_personal_shares_folders_by_their_exact_names(tmp_path):
    env, log, now = _fake_gcp(tmp_path, "")
    folders = ["/project/my group/jdoe", "/scratch/a,b", "/project/100%", "/project/run*[1]?"]
    first = subprocess.run(["bash", "-c", personal.start_command(folders)], env=env, capture_output=True, text=True,
                           timeout=60)
    assert first.returncode == 0, first.stderr
    rules = now.read_text().split(",")
    assert "rw/project/my group/jdoe" in rules and "rw/scratch/a%2Cb" in rules and "rw/project/100%25" in rules
    assert "rw/project/run\\*\\[1\\]\\?" in rules
    log.write_text("")
    again = subprocess.run(["bash", "-c", personal.start_command(folders)], env=env, capture_output=True, text=True,
                           timeout=60)
    assert again.returncode == 0 and "-stop" not in log.read_text()  # the same folders: left running
