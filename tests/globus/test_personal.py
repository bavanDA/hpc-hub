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
    home_rules = f"rw~/,N~/.*,N{os.path.realpath(tmp_path)}/.*"
    running.write_text(f"{home_rules},rw/a")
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
    assert "-stop" in log.read_text() and running.read_text().strip() == f"{home_rules},rw/a,rw/b"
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
def test_personal_never_shares_the_dotfiles_of_home(tmp_path):
    """home and the storage folders are shared read-write, but never home's dot files and folders (.ssh,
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


def _gcp_chain(home):
    """A stand-in Globus Connect Personal in home with the real one's chain of programs: globusconnectpersonal
    -start execs _gcp_invokepython ./gc-ctrl.py, which execs python3 ./gc.py CONFIG RULES SHARED forward; that one
    stays running. Answers (gcp folder, log of the launcher's calls, file gc.py writes its rules to)."""
    gcp = home / "globusconnectpersonal-3.3.1"
    gcp.mkdir(parents=True)
    log, rules = home.parent / "gcp.log", home.parent / "gcp.rules"
    (gcp / "globusconnectpersonal").write_text(f"""#!/bin/bash
echo "$@" >> {log}
cd "$(dirname "$0")" || exit 1
case "$1" in
  -status) [ -s gc.pid ] && kill -0 "$(cat gc.pid)" 2>/dev/null ;;
  -stop) [ -s gc.pid ] && kill "$(cat gc.pid)" 2>/dev/null; : > gc.pid ;;
  -start) exec ./_gcp_invokepython ./gc-ctrl.py -start "$3" "" "$HOME/.globusonline" forward ;;
esac
""")
    (gcp / "_gcp_invokepython").write_text('#!/bin/bash\nexec python3 "$@"\n')
    (gcp / "gc-ctrl.py").write_text("import os, sys\nargs = sys.argv[1:]\n"
                                    "os.execl(sys.executable, sys.executable, './gc.py', args[3], args[1], args[2], "
                                    "args[4])\n")
    (gcp / "gc.py").write_text(f"import os, sys, time\nopen('gc.pid', 'w').write(str(os.getpid()))\n"
                               f"open({str(rules)!r}, 'w').write(sys.argv[2])\ntime.sleep(300)\n")
    for f in ("globusconnectpersonal", "_gcp_invokepython"):
        (gcp / f).chmod(0o755)
    return gcp, log, rules


def _stop(gcp):
    pid = (gcp / "gc.pid").read_text().strip() if (gcp / "gc.pid").exists() else ""
    if pid:
        subprocess.run(["kill", pid], capture_output=True)


def _start(home, folders, restart=False):
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run(["bash", "-c", personal.start_command(folders, restart)], env=env, capture_output=True,
                          text=True, timeout=90)


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="a storage folder is shared by its real path even when it is a link, or a "
                   "folder inside home, so the rule for it is longer than home's dot-file rule and wins")
def test_personal_shares_only_storage_folders_of_your_own(tmp_path):
    """A storage folder is shared only when it is a folder of yours (not a link to one) and not inside home: a
    link put in a group folder that everyone in the group can write to never brings a home folder back."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / "work" / "jdoe").mkdir(parents=True)
    gcp, log, rules = _gcp_chain(home)
    proj = tmp_path / "proj"
    mine = proj / "grp" / "jdoe"
    mine.mkdir(parents=True)
    (proj / "grp2").mkdir()
    (proj / "grp2").chmod(0o777)
    (proj / "grp2" / "jdoe").symlink_to(home / ".ssh")
    (proj / "grp3").symlink_to(home / "work")
    try:
        got = _start(home, [str(mine), str(proj / "grp2" / "jdoe"), str(proj / "grp3" / "jdoe")])
        assert got.returncode == 0, got.stderr
        shared = rules.read_text().split(",")
    finally:
        _stop(gcp)
    real = os.path.realpath(home)
    assert f"rw{mine}" in shared
    assert not [r for r in shared if "grp2" in r or "grp3" in r or r.startswith(f"rw{real}")], shared


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="the rules leave home's program folders (Globus Connect Personal itself, "
                   "~/bin, the VS Code command line, conda) read-write")
def test_personal_never_shares_the_folders_programs_run_from(tmp_path):
    """Home's program folders are out of reach by both spellings of home: Globus Connect Personal's own folder,
    which HPC Hub runs, ~/bin, ~/vscode_cli and the conda folders the login shell starts. Home itself is shared
    as personal.HOME_RULE says."""
    home = tmp_path / "home"
    gcp, log, rules = _gcp_chain(home)
    try:
        assert _start(home, []).returncode == 0
        shared = rules.read_text().split(",")
    finally:
        _stop(gcp)
    assert shared[0] == f"{personal.HOME_RULE}~/"
    for h in ("~", os.path.realpath(home)):
        for name in ("globusconnectpersonal-*", "bin", "vscode_cli", "micromamba", "miniconda*", "anaconda*"):
            assert f"N{h}/{name}" in shared, (h, name, shared)


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="the running rules are read from ps text, which shows the starting shell's "
                   "own script and never the running endpoint, so an endpoint with the same rules is restarted "
                   "and one with older rules isn't read")
def test_a_running_endpoint_is_started_again_only_when_its_rules_differ(tmp_path):
    home = tmp_path / "home"
    mine = tmp_path / "proj" / "my group" / "jdoe"
    mine.mkdir(parents=True)
    gcp, log, rules = _gcp_chain(home)
    try:
        subprocess.run(["bash", "-c", 'cd "$1" && (setsid ./globusconnectpersonal -start -restrict-paths "rw~/" '
                        '>/dev/null 2>&1 </dev/null &) && sleep 2', "_", str(gcp)],
                       env={**os.environ, "HOME": str(home)}, timeout=30)
        assert rules.read_text() == "rw~/"  # started by an older HPC Hub
        assert _start(home, [str(mine)]).returncode == 0
        assert "-stop" in log.read_text() and f"rw{mine}" in rules.read_text().split(",")
        log.write_text("")
        assert _start(home, [str(mine)]).returncode == 0
        assert "-stop" not in log.read_text()  # the same rules: left running
    finally:
        _stop(gcp)
