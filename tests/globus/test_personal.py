import json
import os
import subprocess
from pathlib import Path

import pytest

from hpc_hub.globus import personal
from tests.helpers import on_linux_cluster

# the rules a running endpoint has are read from /proc (Linux, as every cluster is)
with_proc = pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="no /proc here")


def test_personal_start_and_offline():
    cmd = personal.start_command(["/project/my group/me"])
    assert cmd.endswith("_ '/project/my group/me'")
    assert personal.offline("The Globus Connect Personal endpoint 'w (1)' is not currently connected to Globus")
    assert not personal.offline("Permission denied")
    assert personal.denied("PermissionDenied: Permission denied to path /scratch/mygroup/jdoe")
    assert not personal.denied("Directory not found")


@on_linux_cluster
@with_proc
def test_personal_start_again_with_new_folders(tmp_path):
    """Running with mygroup's folders only; asked for a new group's too: stopped, then started with all of them."""
    home = tmp_path / "home"
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    gcp, log, rules = _gcp_chain(home)
    try:
        assert _start(home, [str(a)]).returncode == 0
        log.write_text("")
        same = _start(home, [str(a)])
        assert same.returncode == 0 and "-stop" not in log.read_text()
        new = _start(home, [str(a), str(b)])
        assert new.returncode == 0, new.stderr
        assert "-stop" in log.read_text() and rules.read_text().endswith(f",rw{a},rw{b}")
        log.write_text("")
        again = _start(home, [str(a), str(b)], restart=True)
        assert again.returncode == 0 and "-stop" in log.read_text()  # the same folders, but asked to restart
    finally:
        _stop(gcp)


@on_linux_cluster
def test_personal_never_shares_the_dotfiles_of_home(tmp_path):
    """home and the storage folders are shared, but never home's dot files and folders (.ssh, .bashrc, .profile,
    .config...): by the path you know and by its real path."""
    home = tmp_path / "home"
    folder = tmp_path / "project" / "a"
    folder.mkdir(parents=True)
    gcp, log, rules = _gcp_chain(home)
    try:
        assert _start(home, [str(folder)]).returncode == 0
        shared = rules.read_text().split(",")
    finally:
        _stop(gcp)
    assert shared[0] == f"{personal.HOME_RULE}~/" and "N~/.*" in shared
    assert f"N{os.path.realpath(home)}/.*" in shared and f"rw{folder}" in shared


@on_linux_cluster
def test_personal_shares_folders_by_their_exact_names(tmp_path):
    home = tmp_path / "home"
    names = ["my group", "a,b", "100%", "run*[1]?"]
    for n in names:
        (tmp_path / n).mkdir()
    gcp, log, rules = _gcp_chain(home)
    folders = [str(tmp_path / n) for n in names]
    try:
        assert _start(home, folders).returncode == 0
        shared = rules.read_text().split(",")
        log.write_text("")
        again = _start(home, folders)
        assert again.returncode == 0 and "-stop" not in log.read_text()  # the same folders: left running
    finally:
        _stop(gcp)
    t = str(tmp_path)
    assert f"rw{t}/my group" in shared and f"rw{t}/a%2Cb" in shared and f"rw{t}/100%25" in shared
    assert f"rw{t}/run\\*\\[1\\]\\?" in shared


def _gcp_chain(home, version="3.3.1"):
    """A stand-in Globus Connect Personal in home with the real one's chain of programs: globusconnectpersonal
    -start execs _gcp_invokepython ./gc-ctrl.py, which execs python3 ./gc.py CONFIG RULES SHARED forward; that one
    stays running. Without -restrict-paths its rules are NONE, as the real one passes them. Answers (gcp folder,
    log of the launcher's calls, file gc.py writes its rules to)."""
    gcp = home / f"globusconnectpersonal-{version}"
    gcp.mkdir(parents=True)
    log, rules = home.parent / f"gcp-{version}.log", home.parent / "gcp.rules"
    (gcp / "globusconnectpersonal").write_text(f"""#!/bin/bash
echo "$@" >> {log}
cd "$(dirname "$0")" || exit 1
case "$1" in
  -status) [ -s gc.pid ] && kill -0 "$(cat gc.pid)" 2>/dev/null ;;
  -stop) [ -s gc.pid ] && kill "$(cat gc.pid)" 2>/dev/null; : > gc.pid ;;
  -start) rp=NONE; [ "$2" = -restrict-paths ] && rp=$3
    exec ./_gcp_invokepython ./gc-ctrl.py -start "$rp" NONE "$HOME/.globusonline" forward ;;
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
def test_personal_shares_only_storage_folders_of_your_own(tmp_path):
    """A storage folder is shared only when it is a folder of yours (not a link to one) and not inside home: a
    link in a group folder never brings a home folder back."""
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
@with_proc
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


@on_linux_cluster
def test_program_folders_that_are_links_are_kept_out_by_their_real_paths_too(tmp_path):
    """Globus Connect Personal's folder and ~/bin may be links to elsewhere (a bigger disk): what they lead to is
    out of reach as well."""
    home = tmp_path / "home"
    gcp, log, rules = _gcp_chain(tmp_path / "opt" / "home")
    home.mkdir()
    (home / gcp.name).symlink_to(gcp)
    (tmp_path / "opt" / "bin").mkdir()
    (home / "bin").symlink_to(tmp_path / "opt" / "bin")
    try:
        assert _start(home, []).returncode == 0
        shared = rules.read_text().split(",")
    finally:
        _stop(gcp)
    assert f"N{gcp}" in shared and f"N{tmp_path / 'opt' / 'bin'}" in shared, shared


@on_linux_cluster
def test_home_can_be_copied_from_but_not_written_to(tmp_path):
    """Home is shared read-only: copied from, never written to. Its dot files stay out of reach and the storage
    folders stay read-write. The help says the same."""
    home = tmp_path / "home"
    folder = tmp_path / "project" / "a"
    folder.mkdir(parents=True)
    gcp, log, rules = _gcp_chain(home)
    try:
        assert _start(home, [str(folder)]).returncode == 0
        shared = rules.read_text().split(",")
    finally:
        _stop(gcp)
    assert shared[:2] == ["r~/", "N~/.*"] and f"rw{folder}" in shared
    assert not [r for r in shared if r.startswith(("rw~", f"rw{os.path.realpath(home)}"))]
    words = json.loads((Path(personal.__file__).parents[1] / "locales" / "en.json").read_text())
    here, phone = words["clusters"]["globus"], words["phone"]["globus"]
    for text in (here["pane"]["notRunningText"], here["settings"]["connectNote"], phone["pane"]["offlineText"]):
        assert "copied from but not written to" in text and "read-write" in text, text


def _start_it_yourself(gcp, home, *args):
    """Globus Connect Personal started by hand (or by an older HPC Hub), not by HPC Hub's Start."""
    subprocess.run(["bash", "-c", 'cd "$1" && shift && (setsid ./globusconnectpersonal -start "$@" >/dev/null 2>&1 '
                    '</dev/null &) && sleep 2', "_", str(gcp), *args], env={**os.environ, "HOME": str(home)},
                   timeout=30)


@on_linux_cluster
@with_proc
def test_an_endpoint_you_started_yourself_is_started_again_with_these_rules(tmp_path):
    """Started by hand with no -restrict-paths (its rules are then NONE): HPC Hub's Start starts it again with
    HPC Hub's rules."""
    home = tmp_path / "home"
    gcp, log, rules = _gcp_chain(home)
    try:
        _start_it_yourself(gcp, home)
        assert rules.read_text() == "NONE"
        assert _start(home, []).returncode == 0
        assert "-stop" in log.read_text() and rules.read_text().startswith(f"{personal.HOME_RULE}~/,N~/.*")
    finally:
        _stop(gcp)


@pytest.mark.xfail(strict=True, reason="the help doesn't say that Start restarts an endpoint you started yourself")
def test_the_help_says_start_restarts_one_you_started_yourself():
    root = Path(personal.__file__).parents[2]
    words = json.loads((root / "hpc_hub" / "locales" / "en.json").read_text())
    assert "started it yourself" in words["clusters"]["globus"]["settings"]["connectNote"]
    assert "started it yourself" in (root / "wiki" / "docs" / "files.md").read_text()


@on_linux_cluster
@with_proc
@pytest.mark.xfail(strict=True, reason="only the newest install's gc.py is looked for, so an older one keeps running "
                   "with its rules")
def test_an_older_install_that_is_running_is_stopped_and_the_newest_started(tmp_path):
    """An older Globus Connect Personal in home (globusconnectpersonal-3.2.0) runs with other rules: it is stopped,
    and the newest one is started with these."""
    home = tmp_path / "home"
    old, old_log, rules = _gcp_chain(home, "3.2.0")
    new, new_log, _ = _gcp_chain(home, "3.3.1")
    try:
        _start_it_yourself(old, home, "-restrict-paths", "rw~/")
        old_pid = (old / "gc.pid").read_text().strip()
        assert rules.read_text() == "rw~/"
        assert _start(home, []).returncode == 0
        assert "-stop" in old_log.read_text() and "-start" in new_log.read_text()
        assert rules.read_text().startswith(f"{personal.HOME_RULE}~/,N~/.*")
        assert subprocess.run(["kill", "-0", old_pid], capture_output=True).returncode != 0
    finally:
        _stop(old)
        _stop(new)

