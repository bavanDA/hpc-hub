"""A program is stopped only on the machine it was started on, and only while its number still has the start noted
with it (core/noted.py). Two machines are two names that `uname -n` answers with; a number used again is a harmless
sleep of the test, with a note that has another start."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from functools import partial

import pytest

from hpc_hub.agents.catalog import CLAUDE
from hpc_hub.api import hub as hub_module
from hpc_hub.api import server
from hpc_hub.api.methods import backup_copy, code_ask, files_copy, research
from hpc_hub.backup import copy, scan
from hpc_hub.code import asks
from hpc_hub.core import noted
from hpc_hub.files import transfer
from hpc_hub.latex import assist
from tests.helpers import until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the local bash stands in for the cluster")

HOP = noted.NODE_SSH + " "
SCAN = "20261222-101500-ab12"
UNAME = ('#!/bin/sh\n[ -z "${CANCEL:-}" ] || touch "$CANCEL"\n'  # CANCEL: Cancel comes while a note is made
         '[ "${1:-}" = -n ] && [ -n "$MACHINE" ] && { echo "$MACHINE"; exit 0; }\nexec /usr/bin/uname "$@"\n')
SCANCEL = '#!/bin/sh\necho "$*" >> "$HOME/scancel.log"\n'
SQUEUE = ('#!/bin/sh\necho "$*" >> "$HOME/squeue.log"\n[ ! -f "$HOME/squeue.fails" ] || exit 1\n'
          'cat "$HOME/jobs" 2>/dev/null\nexit 0\n')


class Two:
    """Machines with one home folder: commands go to `here`, the login node is `login`, and ssh from the login node
    reaches the names in `up`."""

    def __init__(self, tmp_path, here="n0001", login="login01", up=("n0001", "n0002")):
        self.home, self.here, self.login, self.up = tmp_path / "home", here, login, set(up)
        self.ran, self.started = [], []
        bin_dir = tmp_path / "bin"
        self.home.mkdir()
        bin_dir.mkdir()
        # gh: signed in nowhere, never the one of whoever runs the tests, which finds their login in the keyring
        for name, text in (("uname", UNAME), ("scancel", SCANCEL), ("squeue", SQUEUE), ("gh", "#!/bin/sh\nexit 1\n")):
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        self.path = f"{bin_dir}:{os.environ['PATH']}"

    def env(self, machine):
        return {**os.environ, "HOME": str(self.home), "PATH": self.path, "MACHINE": machine}

    def on(self, machine, command, timeout=60):
        self.ran.append((machine, command))  # its own timeout is for a cluster, not for a busy computer
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=max(timeout, 120),
                              env=self.env(machine), stdin=subprocess.DEVNULL)

    def run(self, command, timeout=60, fast=None):
        return self.on(self.here, command, timeout) if not command.startswith(HOP) else self.hop(command, timeout)

    def on_login(self, command, timeout=60, fast=None):
        return self.on(self.login, command, timeout) if not command.startswith(HOP) else self.hop(command, timeout)

    def hop(self, command, timeout):
        node, line = shlex.split(command[len(HOP):])
        if node not in self.up:
            return subprocess.CompletedProcess(command, 255, "", f"ssh: connect to host {node}: No route to host")
        return self.on(node, line, timeout)

    def start(self, *words, machine="n0001"):
        """A program of the test's own, whose command line has words, and its note."""
        p = subprocess.Popen(["bash", "-c", "sleep 120; exit 0", *(words or ("x",))], stdin=subprocess.DEVNULL,
                             start_new_session=True)
        self.started.append(p)
        settled(p)
        note = self.on(machine, f"{noted.SH}\nhh_note {p.pid}").stdout.strip()
        assert note.split()[:2] == [machine, str(p.pid)] and len(note.split()) == 3
        return p, note

    def folder(self, *parts):
        d = self.home.joinpath(*parts)
        d.mkdir(parents=True)
        return d

    def end(self):
        for p in self.started:
            if p.poll() is None:
                os.killpg(p.pid, 9)
            p.wait()


@pytest.fixture
def two(tmp_path, monkeypatch):
    t = Two(tmp_path)

    class Session:
        ssh = t
        cfg = None

        def _log(self, line):
            pass

    class Hub:
        sessions = {"wulver": Session()}

        def connected(self, cluster):
            return self.sessions[cluster]
        session = connected
    monkeypatch.setattr(hub_module, "_hub", Hub())
    yield t
    t.end()


def another_start(note):
    host, pid, start = note.split()
    return f"{host} {pid} {start[:-1]}{'1' if start[-1] != '1' else '2'}"


def comes(path) -> str:
    """A shell line that waits for a file, but not for ever, should the test end before it."""
    return f"while [ ! -e {path} ] && [ $SECONDS -lt 120 ]; do sleep 0.05; done"


def settled(p) -> None:
    """Its shell has set its traps and runs its first sleep: one that was only just started may still miss a stop."""
    def sleeps():
        out = subprocess.run(["ps", "-A", "-o", "pgid=", "-o", "comm="], capture_output=True, text=True).stdout
        return any(x.split()[0] == str(p.pid) and x.split()[-1].endswith("sleep") for x in out.splitlines())
    assert until(sleeps)


def runs_on(p) -> bool:
    try:
        p.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        return True
    return False


def ended(p) -> bool:
    return p.wait(timeout=30) is not None


# -- the note --------------------------------------------------------------------------------------------------

END = "{sh}\nhh_end {note} {word}; echo hh=$hh_is"


def end_line(note, word=""):
    return END.format(sh=noted.SH, note=shlex.quote(note), word=shlex.quote(word))


@pytest.mark.parametrize("shell", ["bash", "sh"])
def test_the_same_program_is_stopped(two, shell):
    p, note = two.start("scan.sbatch")
    res = subprocess.run([shell, "-uc", end_line(note, "scan.sbatch")], capture_output=True, text=True,
                         env=two.env("n0001"))
    assert res.stdout == "hh=stopped\n" and res.stderr == "" and ended(p)


@pytest.mark.parametrize("shell", ["bash", "sh"])
def test_all_of_the_group_is_asked_also_by_a_shell_that_is_strict_about_kill(program, shell, two):
    """dash, Ubuntu's sh, reads the -- after -TERM as a number and signals nobody."""
    p, note = program("sleep 120 & sleep 120; :")
    strict = 'kill() { case "$1 ${2-}" in "-TERM --") return 2 ;; esac; command kill "$@"; }'
    res = subprocess.run([shell, "-uc", f"{strict}\n{end_line(note)}"], capture_output=True, text=True,
                         env=two.env("n0001"))
    assert res.stdout == "hh=stopped\n" and res.stderr == "" and ended(p) and not left_in(p.pid)


@pytest.mark.parametrize("start,said", [("", "stopped"), ("1", "gone")])
def test_without_proc_ps_tells_as_well(two, start, said):
    """macOS and the BSDs have no /proc: the start is ps' time there."""
    sh = noted.SH.replace("/proc/self/stat", "/nowhere")
    p, _ = two.start("scan.sbatch")
    note = two.on("n0001", f"{sh}\nhh_note {p.pid}").stdout.strip()
    assert len(note.split()) == 3 and ":" in note.split()[2]
    res = two.on("n0001", f"{sh}\nhh_end '{note}{start}' scan.sbatch; echo hh=$hh_is")
    assert res.stdout == f"hh={said}\n" and (runs_on(p) if start else ended(p))


@pytest.mark.parametrize("change,word,said", [
    (another_start, "", "gone"),  # the number is another program's now
    (lambda n: n, "gh auth login", "gone"),  # not the command line HPC Hub started
    (lambda n: n.replace("n0001", "n0002"), "", "elsewhere:n0002"),
    (lambda n: n.split()[1], "", "old"),  # the number alone
    (lambda n: n.rsplit(" ", 1)[0], "", "gone"),  # no start could be noted
    (lambda n: "", "", "none"),
    (lambda n: "n0001 0 x", "", "gone"),
    (lambda n: "n0001 -1 x", "", "gone"),
])
def test_any_other_program_runs_on(two, change, word, said):
    p, note = two.start("scan.sbatch")
    res = two.on("n0001", end_line(change(note), word))
    assert res.stdout == f"hh={said}\n" and runs_on(p)


SAYS = 'kill() { echo "KILL $*"; }; pkill() { echo "KILL $*"; }'  # instead of the real ones: nothing is signalled


@pytest.mark.parametrize("proc", [True, False])
def test_the_first_program_and_so_every_program_is_never_signalled(two, proc):
    """To kill, "-1" is every program you run; the start of number 1 can be read by all."""
    sh = noted.SH if proc else noted.SH.replace("/proc/self/stat", "/nowhere")
    if proc and os.path.exists("/proc/1/stat"):
        with open("/proc/1/stat") as f, open("/proc/sys/kernel/random/boot_id") as b:
            start = f"{b.read().strip()}-{f.read().rsplit(')', 1)[1].split()[19]}"
    else:
        start = "_".join(two.on("n0001", "LC_ALL=C TZ=UTC0 ps -o lstart= -p 1").stdout.split())
    for note in (f"n0001 1 {start}", f"n0001 01 {start}", "1", "n0001 1", "n0001 -1 x", "n0001 0 x"):
        for line in (f"hh_end '{note}'", f"hh_old '{note.split()[-1]}' '' /etc/passwd"):
            res = two.on("n0001", f"{sh}{noted.OLD_SH}\n{SAYS}\n{line}; echo done")
            assert res.stdout == "done\n", (note, line)
    assert "KILL" not in two.on("n0001", f"{SAYS}\n{transfer.cancel_command(f'n0001 1 {start}')}").stdout


@pytest.fixture
def program(two):
    """A program of the test's own in its own group: (process, its note). ready: a file it makes once it is ready,
    where it runs one short sleep after another."""
    def start(text, shell="bash", ready=None, **env):
        p = subprocess.Popen([shell, "-c", text], stdin=subprocess.DEVNULL, start_new_session=True,
                             env={**two.env("n0001"), **env})
        two.started.append(p)
        if ready:
            assert until(ready.exists)
        elif "sleep" in text:
            settled(p)
        return p, two.on("n0001", f"{noted.SH}\nhh_note {p.pid}").stdout.strip()
    return start


PROC = pytest.mark.parametrize("proc", [True, False], ids=["proc", "ps"])


def shell_part(proc):
    return noted.SH if proc else noted.SH.replace("/proc/self/stat", "/nowhere")


@PROC
def test_the_program_and_all_it_started_are_asked_a_few_times_and_said_to_run_on(two, proc):
    p, _ = two.start()  # bash, and the sleep it waits for
    sh = shell_part(proc)
    note = two.on("n0001", f"{sh}\nhh_note {p.pid}").stdout.strip()
    res = two.on("n0001", f"{sh}\n{SAYS}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == f"KILL -s TERM -- -{p.pid}\n" * 5 + "hh=running\n" and runs_on(p)


def left_in(group) -> bool:
    out = subprocess.run(["ps", "-A", "-o", "pgid=", "-o", "stat="], capture_output=True, text=True).stdout
    return any(x.split()[0] == str(group) and x.split()[1][0] != "Z" for x in out.splitlines())


@pytest.mark.parametrize("looks,word", [("xx-x---", "running"), ("xx--", "stopped"), ("xx-?--", "stopped")])
def test_stopped_is_said_only_after_two_looks_that_find_nobody(two, program, tmp_path, looks, word):
    """One that starts another and ends can be missed in a look. x: somebody, -: nobody, ?: no answer."""
    p, note = program("trap '' TERM; sleep 120")
    made = f"""hh_group() {{
  echo . >> {tmp_path}/looks; hh_c=$(printf %s {looks} | cut -c "$(grep -c . {tmp_path}/looks)")
  case $hh_c in -) echo read ;; x) echo read; echo "$hh_pid:$(grep -c . {tmp_path}/looks)" ;; esac
}}"""
    res = two.on("n0001", f"{noted.SH}\n{made}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == f"hh={word}\n" and runs_on(p)


@PROC
def test_one_that_starts_just_after_it_was_asked_is_asked_again(two, program, tmp_path, proc):
    """An agent in a ( ) with a trap, whose first shell ends at once: the group is still there without it."""
    go, ready = tmp_path / "go", tmp_path / "ready"
    p, _ = program(f"( trap ': > {go}' TERM; : > {ready}; {comes(go)}; trap - TERM; "
                   "sleep 120 ); :", ready=ready)
    sh = shell_part(proc)
    note = two.on("n0001", f"{sh}\nhh_note {p.pid}").stdout.strip()
    res = two.on("n0001", f"{sh}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == "hh=stopped\n" and res.stderr == "" and go.exists() and ended(p) and not left_in(p.pid)


@PROC
def test_one_that_was_born_while_the_group_was_asked_is_waited_for(two, program, tmp_path, proc):
    """A program stopped as soon as it runs: one that it starts between the first look and the signal was taken for
    somebody else's, and the stop was said to have failed while it was still on its way out."""
    go, born, ready = (tmp_path / name for name in ("go", "born", "ready"))
    late = f"(trap 'sleep 1; exit' TERM; : > {born}; while [ $SECONDS -lt 120 ]; do sleep 0.1; done)"
    p, _ = program(f"(: > {ready}; {comes(go)}; {late}; :); :", ready=ready)
    sh = shell_part(proc)
    note = two.on("n0001", f"{sh}\nhh_note {p.pid}").stdout.strip()
    assert "hh_group() {" in sh
    then = f"[ -e {go} ] || {{ : > {go}; {comes(born)}; }}"  # after the first look
    sh = sh.replace("hh_group() {", "hh_real_group() {") + f"hh_group() {{ hh_real_group; {then}; }}\n"
    res = two.on("n0001", f"{sh}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == "hh=stopped\n" and ended(p) and not left_in(p.pid)


@PROC
def test_one_that_is_born_after_the_looks_is_asked_too(two, program, tmp_path, proc):
    """Its parent, the last one seen, starts it and ends before the next look: it was taken for somebody else's."""
    listed, born, ready = (tmp_path / name for name in ("listed", "born", "ready"))
    p, _ = program(f"(trap '{comes(listed)}; (: > {born}; exec sleep 120) & exit' TERM; : > {ready}; "
                   "while [ $SECONDS -lt 120 ]; do sleep 0.1; done; :); :", ready=ready)
    sh = shell_part(proc)
    note = two.on("n0001", f"{sh}\nhh_note {p.pid}").stdout.strip()
    then = (f"echo >> {tmp_path}/looks; "  # after the second one
            f'[ "$(grep -c "" {tmp_path}/looks)" -ne 2 ] || {{ : > {listed}; {comes(born)}; }}')
    sh = sh.replace("hh_group() {", "hh_real_group() {") + f"hh_group() {{ hh_real_group; {then}; }}\n"
    res = two.on("n0001", f"{sh}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == "hh=stopped\n" and ended(p) and not left_in(p.pid)


@pytest.mark.parametrize("looks,asked", [("88-9", 1), ("88?c", 1), ("88cccccc-", 2)])
def test_a_group_is_only_followed_from_one_look_to_the_next(two, looks, asked):
    """8: the program, 9: a new one with its number, c: another one, ?: no answer, -: nobody."""
    p, note = two.start()
    made = f"""hh_group() {{
  echo >> "$HOME/looked"; hh_c=$(printf %s '{looks}--------' | cut -c "$(grep -c "" "$HOME/looked")")
  case $hh_c in [?]) return ;; esac
  echo read; case $hh_c in [89]) echo "$hh_pid:$hh_c" ;; c) echo "${{hh_pid}}1:5" ;; esac
}}"""
    res = two.on("n0001", f"{noted.SH}\n{SAYS}\n{made}\nhh_end '{note}'; echo hh=$hh_is")
    said = "running" if asked == 1 else "stopped"
    assert res.stdout == f"KILL -s TERM -- -{p.pid}\n" * asked + f"hh={said}\n" and runs_on(p)


@pytest.mark.usefixtures("gives_up_soon")
def test_one_that_does_not_end_is_never_said_to_be_stopped(two, program):
    p, note = program("trap '' TERM; sleep 120")
    assert two.on("n0001", end_line(note)).stdout == "hh=running\n" and runs_on(p)


@pytest.mark.usefixtures("gives_up_soon")
def test_when_the_programs_can_not_be_listed_it_is_not_said_to_be_stopped(two):
    p, note = two.start()
    res = two.on("n0001", f"{noted.SH}\nawk() {{ return 1; }}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == "hh=running\n" and ended(p)


def test_a_group_with_none_of_the_programs_seen_before_is_left_alone(two):
    """It can be a new one with that number: it isn't asked, nor is the program said to be stopped."""
    p, note = two.start()
    looks = ('hh_group() { echo read; echo >> "$HOME/looked"; '  # before the first signal and right after it, then
             '[ "$(grep -c "" "$HOME/looked")" -gt 2 ] && echo "$hh_pid:9" || echo "$hh_pid:8"; }')
    res = two.on("n0001", f"{noted.SH}\n{SAYS}\n{looks}\nhh_end '{note}'; echo hh=$hh_is")
    assert res.stdout == f"KILL -s TERM -- -{p.pid}\nhh=running\n" and runs_on(p)


def test_a_note_without_a_start_names_no_program(two):
    p, note = two.start()
    os.killpg(p.pid, 9)
    p.wait()
    res = two.on("n0001", f"{noted.SH}\nhh_same '{note.rsplit(' ', 1)[0]}'; echo hh=$hh_is")
    assert res.stdout == "hh=gone\n"


@pytest.mark.skipif(not os.path.exists("/proc/sys/kernel/random/boot_id"), reason="the boot is told by /proc")
def test_the_boot_is_in_the_note(two):
    _, note = two.start()
    with open("/proc/sys/kernel/random/boot_id") as f:
        assert note.split()[2].startswith(f.read().strip() + "-")


def test_a_program_that_ended_is_gone(two):
    p, note = two.start()
    os.killpg(p.pid, 9)  # not waited for yet: a zombie, whose number and start are still there
    assert until(lambda: two.on("n0001", end_line(note)).stdout == "hh=gone\n")
    p.wait()
    assert two.on("n0001", end_line(note)).stdout == "hh=gone\n"


def test_ask_goes_to_the_machine_the_note_names(two):
    p, note = two.start(machine="n0002")
    assert noted.ask(two, end_line(note)).word == noted.STOPPED and ended(p)
    assert [m for m, c in two.ran if "hh_end" in c.splitlines()[-1] or m == "n0002"][-1] == "n0002"


def test_ask_says_that_a_machine_cant_be_reached(two):
    p, note = two.start(machine="n0009")
    got = noted.ask(two, end_line(note))
    assert got.unreachable and got.host == "n0009" and runs_on(p)


def test_a_note_with_no_machine_name_in_it_goes_nowhere(two):
    p, note = two.start()
    two.up.add("-x")  # as ssh takes any word it is given
    before = len(two.ran)
    got = noted.ask(two, end_line(note.replace("n0001", "-x")))
    assert got.unreachable and runs_on(p) and {m for m, _ in two.ran[before:]} == {"n0001", "login01"}
    assert noted.ask(two, end_line(note), node="-x").unreachable and runs_on(p)


# -- the backup's scan -----------------------------------------------------------------------------------------

def a_scan(two, note, state="scanning"):
    d = two.folder(".hpc-hub", "backup", SCAN)
    (d / "pid").write_text(note + "\n")
    (d / "state").write_text(state + "\n")
    return d


def test_cancel_stops_the_scan_on_its_machine(two):
    p, note = two.start("scan.sbatch", machine="n0002")
    d = a_scan(two, note)
    assert backup_copy.cancel("wulver", SCAN) == {}
    assert ended(p) and (d / "state").read_text() == "cancelled\n"


@pytest.mark.usefixtures("gives_up_soon")
def test_a_scan_that_runs_on_is_not_marked_as_stopped(two, program):
    p, note = program("trap '' TERM; : scan.sbatch; sleep 120; :")  # the last one alone: bash 5.2 becomes it
    d = a_scan(two, note)
    with pytest.raises(RuntimeError, match="still runs"):
        backup_copy.cancel("wulver", SCAN)
    assert runs_on(p) and (d / "state").read_text() == "scanning\n"


def test_cancel_leaves_a_number_used_again_alone(two):
    p, note = two.start("scan.sbatch")
    d = a_scan(two, another_start(note))
    assert backup_copy.cancel("wulver", SCAN) == {}
    assert runs_on(p) and (d / "state").read_text() == "cancelled\n"


def test_cancel_leaves_the_same_number_on_another_machine_alone(two):
    """The node of the scan can't be reached, and this one has a program with its number: your job is there still."""
    p, note = two.start("scan.sbatch", machine="n0009")
    (two.home / "jobs").write_text("4242\n")
    d = a_scan(two, note)
    with pytest.raises(RuntimeError, match="n0009, which can't be reached"):
        backup_copy.cancel("wulver", SCAN)
    assert runs_on(p) and (d / "state").read_text() == "scanning\n"
    assert "-w n0009" in (two.home / "squeue.log").read_text()


def test_cancel_when_slurm_cant_say_either_keeps_the_scan(two):
    p, note = two.start("scan.sbatch", machine="n0009")
    (two.home / "squeue.fails").touch()
    d = a_scan(two, note)
    with pytest.raises(RuntimeError, match="can't be reached"):
        backup_copy.cancel("wulver", SCAN)
    assert runs_on(p) and (d / "state").read_text() == "scanning\n"


def test_cancel_after_the_job_on_that_machine_ended(two):
    p, note = two.start("scan.sbatch", machine="n0009")
    d = a_scan(two, note)
    with pytest.raises(RuntimeError, match="no job any more"):
        backup_copy.cancel("wulver", SCAN)
    assert runs_on(p) and (d / "state").read_text() == "cancelled\n"


def test_cancel_with_a_number_only_stops_nothing(two):
    p, note = two.start("scan.sbatch")
    d = a_scan(two, note.split()[1])
    with pytest.raises(RuntimeError, match="earlier version"):
        backup_copy.cancel("wulver", SCAN)
    assert runs_on(p) and (d / "state").read_text() == "cancelled\n"


def test_cancel_of_a_copy_doesnt_look_for_its_finished_scan(two):
    p, note = two.start("scan.sbatch", machine="n0009")
    a_scan(two, note, state="done")
    assert backup_copy.cancel("wulver", SCAN) == {} and runs_on(p)


def test_jobs_are_cancelled_by_id_and_name(two):
    d = a_scan(two, "")
    for name, job in (("job_id", "11;wulver"), ("copy.job_id", "12"), ("dry.job_id", "13")):
        (d / name).write_text(job + "\n")
    backup_copy.cancel("wulver", SCAN)
    me = two.on("n0001", "id -un").stdout.strip()
    assert sorted((two.home / "scancel.log").read_text().splitlines()) == sorted(
        f"--name={name} --user={me} {job}" for name, job in (
            (f"{scan.JOB_PREFIX}{SCAN}", 11), (f"{copy.JOB_PREFIX}copy-{SCAN}", 12),
            (f"{copy.JOB_PREFIX}dry-{SCAN}", 13)))


# -- the GitHub sign-in ----------------------------------------------------------------------------------------

def a_sign_in(two, note):
    d = two.folder(".hpc-hub")
    (d / "gh-login.pid").write_text(note + "\n")
    (d / "gh-login.log").write_text("waiting\n")
    return d / "gh-login.pid"


def gh_words():
    return ("gh auth login -h github.com",)


def test_the_sign_in_is_stopped_on_its_machine(two):
    p, note = two.start(*gh_words(), machine="n0002")
    path = a_sign_in(two, note)
    assert research.gh_login_poll("wulver") == {"state": "waiting"}
    assert research.gh_login_cancel("wulver") == {}
    assert ended(p) and not path.exists()


def test_the_sign_ins_number_used_again_is_left_alone(two):
    p, note = two.start(*gh_words(), machine="login01")
    path = a_sign_in(two, another_start(note))
    assert research.gh_login_poll("wulver")["state"] == "failed"
    assert research.gh_login_cancel("wulver") == {}
    assert runs_on(p) and not path.exists()


def test_a_gh_that_runs_another_one_is_still_the_sign_in(two):
    p, note = two.start("/opt/gh/bin/gh-real", machine="login01")
    a_sign_in(two, note)
    assert research.gh_login_poll("wulver") == {"state": "waiting"}
    assert research.gh_login_cancel("wulver") == {} and ended(p)


def test_a_sign_ins_cancel_without_an_answer_says_so(two, monkeypatch):
    p, note = two.start(*gh_words(), machine="login01")
    a_sign_in(two, note)
    monkeypatch.setattr(two, "on_login", lambda c, timeout=60, fast=None: subprocess.CompletedProcess(c, 0, "", ""))
    with pytest.raises(RuntimeError, match="didn't answer"):
        research.gh_login_cancel("wulver")
    assert runs_on(p)


@pytest.mark.usefixtures("gives_up_soon")
def test_a_sign_in_that_runs_on_says_so(two, program):
    _, note = program("trap '' TERM; sleep 120")
    a_sign_in(two, note.replace("n0001", "login01"))
    with pytest.raises(RuntimeError, match="still waits"):
        research.gh_login_cancel("wulver")


@pytest.mark.usefixtures("gives_up_soon")
def test_a_second_cancel_of_a_sign_in_that_runs_on_asks_it_again(two, program, tmp_path, monkeypatch):
    """The first Cancel takes the note away."""
    monkeypatch.setattr(research, "_still", {})
    go = tmp_path / "go"
    p, note = program(f"trap '' TERM; : > {go}.ready; {comes(go)}; trap - TERM; "
                      f": > {go}.heard; exec sleep 120", ready=tmp_path / "go.ready")
    path = a_sign_in(two, note.replace("n0001", "login01"))
    for _ in range(2):
        with pytest.raises(RuntimeError, match="still waits. Its code stops working after about 15 minutes"):
            research.gh_login_cancel("wulver")
        assert runs_on(p) and not path.exists()
    go.touch()
    assert until((tmp_path / "go.heard").exists)
    assert research.gh_login_cancel("wulver") == {} and ended(p) and research._still == {}


@pytest.mark.parametrize("number", ["", "0", "1", "-1", "01", "x"])
def test_a_number_that_names_no_program_is_never_asked(two, number):
    res = two.on("n0001", f"{noted.SH}{noted.GROUP_SH}\nkill() {{ echo asked; }}\n"
                 f"hh_group() {{ echo read; echo '{number}:5'; }}\nhh_num='{number}'; hh_again '{number}:5'; echo $?")
    assert res.stdout == "1\n"


def test_a_stop_that_waits_holds_no_quick_call_up():
    assert {"code.ask_cancel", "latex.agent_cancel", "tools.gh_login_cancel", "backup.cancel"} <= server.SLOW


def test_a_new_sign_in_stops_the_one_that_waits_on_another_machine(two):
    p, note = two.start(*gh_words(), machine="n0002")
    a_sign_in(two, note)
    gh = two.home.parent / "bin" / "gh"
    gh.write_text("#!/bin/sh\necho 'First copy your one-time code: ABCD-1234'\n"
                  "echo 'Open this URL: https://github.com/login/device'\n")
    gh.chmod(0o755)
    assert research.gh_login_start("wulver")["code"] == "ABCD-1234" and ended(p)


def test_a_sign_in_on_a_machine_out_of_reach_says_so(two):
    p, note = two.start(*gh_words(), machine="login02")
    path = a_sign_in(two, note)
    got = research.gh_login_poll("wulver")
    assert got["state"] == "failed" and "login02, which can't be reached" in got["message"]
    with pytest.raises(RuntimeError, match="login02, which can't be reached"):
        research.gh_login_cancel("wulver")
    assert runs_on(p) and path.exists()


def test_a_sign_ins_number_alone_stops_nothing(two):
    p, note = two.start(*gh_words(), machine="login01")
    a_sign_in(two, note.split()[1])
    assert research.gh_login_cancel("wulver") == {} and runs_on(p)


# -- an ask, the writing agent, copies on one cluster ----------------------------------------------------------

ASK = "20261101-120000-abcd"


def meta(node):
    return json.dumps({"id": ASK, "node": node, "kind": "explain", "agent": "claude", "path": "a"})


def an_ask(two, note, node="n0002"):
    d = two.folder(asks.ROOT, ASK)
    (d / "pid").write_text(note + "\n")
    (d / "meta.json").write_text(meta(node))
    (d / "state").write_text("running")
    return d


@pytest.mark.parametrize("change,stops", [(lambda n: n, True), (another_start, False)])
def test_an_ask_is_stopped_only_as_noted(two, monkeypatch, change, stops):
    p, note = two.start(machine="n0002")
    d = an_ask(two, change(note))
    code_ask.ask_cancel("wulver", ASK)
    assert (d / "cancelled").exists() and (ended(p) if stops else runs_on(p))


@pytest.mark.usefixtures("gives_up_soon")
def test_an_ask_that_runs_on_is_not_shown_as_stopped(two, program):
    p, note = program("trap '' TERM; sleep 120")
    d = an_ask(two, note, "n0001")
    with pytest.raises(RuntimeError, match="n0001 was asked to stop several times, but it still runs"):
        code_ask.ask_cancel("wulver", ASK)
    assert runs_on(p) and (d / "state").read_text() == "running"


def test_an_ask_on_a_node_out_of_reach_says_so(two):
    p, note = two.start(machine="n0009")
    (two.home / "jobs").write_text("4242\n")
    an_ask(two, note, "n0009")
    with pytest.raises(RuntimeError, match="n0009, which can't be reached"):
        code_ask.ask_cancel("wulver", ASK)
    assert runs_on(p)


def test_an_ask_whose_job_ended_is_marked_as_stopped(two):
    p, note = two.start(machine="n0009")
    d = an_ask(two, note, "n0009")
    with pytest.raises(RuntimeError, match="n0009, where you have no job any more"):
        code_ask.ask_cancel("wulver", ASK)
    assert runs_on(p) and (d / "state").read_text() == "cancelled"


@pytest.mark.parametrize("state", ["done", "failed", "cancelled"])
def test_an_ask_that_has_ended_stays_as_it_is(two, state):
    p, note = two.start(machine="n0009")
    d = an_ask(two, note, "n0009")
    (d / "state").write_text(state)
    assert code_ask.ask_cancel("wulver", ASK)["state"] == state
    assert runs_on(p) and (d / "state").read_text() == state and not (d / "cancelled").exists()


SHOWN = {"unkept": "failed"}  # what the app calls it


@pytest.mark.parametrize("state", ["done", "failed", "unkept"])
def test_an_ask_that_ends_while_its_node_is_looked_for_stays_as_it_is(two, monkeypatch, state):
    _, note = two.start(machine="n0009")
    d = an_ask(two, note, "n0009")
    real = noted.job_there_command
    monkeypatch.setattr(noted, "job_there_command", lambda host: (d / "state").write_text(state) and real(host))
    assert code_ask.ask_cancel("wulver", ASK)["state"] == SHOWN.get(state, state)
    assert (d / "state").read_text() == state and not (d / "cancelled").exists()


@pytest.mark.parametrize("state, after", [("failed", "failed"), ("done", "done"), ("unkept", "unkept"),
                                          ("running", "cancelled")])
def test_an_ask_that_ended_before_its_agent_was_noted_stays_as_it_is(two, monkeypatch, state, after):
    """It ends between the look at it and the stop on its node, which finds no note there."""
    d = an_ask(two, "", "n0002")
    (d / "pid").unlink()
    real = noted.ask
    monkeypatch.setattr(noted, "ask", lambda *a, **kw: (d / "state").write_text(state) and real(*a, **kw))
    assert code_ask.ask_cancel("wulver", ASK)["state"] == SHOWN.get(after, after)
    assert (d / "state").read_text() == after


def test_an_ask_without_an_answer_from_the_cluster_says_so(two, monkeypatch):
    p, note = two.start(machine="n0002")
    an_ask(two, note)
    monkeypatch.setattr(two, "on_login", lambda c, timeout=60, fast=None: subprocess.CompletedProcess(c, 0, "", ""))
    with pytest.raises(RuntimeError, match="didn't answer, so the agent may still run"):
        code_ask.ask_cancel("wulver", ASK)
    assert runs_on(p)


@pytest.mark.parametrize("words", [(), (f"{asks.ROOT}/{ASK}/log",)])
def test_an_earlier_versions_ask_that_isnt_certain_says_how_to_stop_it(two, words):
    """Another program with the number, and one that began after the number was noted, though it names the folder."""
    p, note = two.start(*words, machine="n0002")
    d = an_ask(two, note.split()[1])
    if words:
        os.utime(d / "pid", (time.time() - 3600,) * 2)
    with pytest.raises(RuntimeError, match=f"terminal on n0002 and look at program {p.pid} with ps -fp {p.pid}"):
        code_ask.ask_cancel("wulver", ASK)
    assert runs_on(p) and (d / "state").read_text() == "running"


@pytest.mark.parametrize("me,stops", [("", True), ("id() { echo 1; }", False)])
def test_a_number_alone_is_only_ever_your_own_program(two, me, stops):
    p, note = two.start(f"{asks.ROOT}/{ASK}/log")
    d = an_ask(two, note.split()[1])
    res = two.on("n0001", f"{noted.SH}{noted.OLD_SH}\n{me}\nhh_is=old; hh_old {p.pid} {asks.ROOT}/{ASK} "
                          f"{shlex.quote(str(d / 'pid'))}; echo hh=$hh_is")
    assert res.stdout == f"hh={'stopped' if stops else 'old'}\n" and (ended(p) if stops else runs_on(p))


def test_an_earlier_versions_ask_that_ended_is_no_error(two):
    p, note = two.start(machine="n0002")
    os.killpg(p.pid, 9)
    p.wait()
    an_ask(two, note.split()[1])
    assert code_ask.ask_cancel("wulver", ASK)["id"] == ASK


@pytest.mark.parametrize("runs", [True, pytest.param(False, marks=pytest.mark.skipif(
    not os.path.exists("/proc/self/environ"), reason="another program's variables are read from /proc"))])
def test_an_earlier_versions_ask_is_stopped_where_it_is_certain(two, runs):
    """run.sh, in the ask's folder, is the agent's parent; when it is gone, the agent's OUT is still that folder.
    Each alone is enough."""
    d = an_ask(two, "")
    (d / "pid").unlink()
    (d / "run.sh").write_text(
        ("" if runs else "export ") + f'OUT="$HOME"/{asks.ROOT}/{ASK}\n'
        "S=; command -v setsid >/dev/null && S=setsid\n"
        '$S bash -c "exec sleep 120" & echo $! > "$OUT/pid"\n'
        + ('wait $!; echo "$?" > "$OUT/ended"\n' if runs else ""))
    run = subprocess.Popen(["bash", str(d / "run.sh")], env=two.env("n0002"), start_new_session=True)
    two.started.append(run)
    until(lambda: (d / "pid").exists() and (d / "pid").read_text().strip() and (runs or run.poll() is not None))
    pid = int((d / "pid").read_text())
    time.sleep(0.3)  # its own command line is there
    try:
        code_ask.ask_cancel("wulver", ASK)
        for _ in range(600):
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
            if state.strip()[:1] in ("", "Z"):
                break
            time.sleep(0.05)
        assert state.strip()[:1] in ("", "Z") and (d / "cancelled").exists()
        if runs:
            assert run.wait(30) == 0 and (d / "ended").read_text() == "143\n"
    finally:
        if state.strip()[:1] not in ("", "Z"):
            os.kill(pid, 9)


@pytest.mark.parametrize("change,stops", [(lambda n: n, True), (another_start, False), (lambda n: n.split()[1], False)])
def test_the_writing_agent_is_stopped_only_as_noted(two, change, stops):
    p, note = two.start()
    (two.folder(assist.RUN_ROOT, "abc126") / "pid").write_text(change(note) + "\n")
    two.on("n0001", assist.cancel_line("abc126"))
    assert ended(p) if stops else runs_on(p)


def test_a_cancel_while_the_agent_is_being_noted_still_stops_it(two, tmp_path):
    (two.home / "a.py").write_text("x\n")
    a = asks.Ask(id=ASK, agent="claude", agent_name="Claude", kind="explain", path="~/a.py")
    out = two.home / asks.ROOT / ASK
    subprocess.run(["bash", "-c", asks.start_command(a, asks.run_line(a))], input=asks.script(a, "exec sleep 120"),
                   env={**two.env("n0001"), "CANCEL": str(out / "cancelled")}, text=True, timeout=30, check=True)
    assert (out / "state").read_text() == "cancelled"


@pytest.mark.skipif(not shutil.which("timeout"), reason="run.sh uses GNU timeout, as the clusters have it")
def test_a_cancel_while_the_writing_agent_is_being_noted_still_stops_it(two, tmp_path):
    (tmp_path / "bin" / "claude").write_text("#!/bin/sh\nexec sleep 120\n")
    (tmp_path / "bin" / "claude").chmod(0o755)
    d = two.home / assist.RUN_ROOT / "abc127"
    env = {**two.env("n0001"), "CANCEL": str(d / "cancelled")}
    run_sh = assist.run_script("abc127", CLAUDE, "claude", assist.Choice(), timeout=60)
    subprocess.run(["bash", "-c", assist.prepare_script("abc127")], input=assist.prepare_input(run_sh, "x"),
                   env=env, check=True)
    assert subprocess.run(["bash", str(d / "run.sh")], env=env, timeout=30, capture_output=True).returncode != 0


@pytest.mark.parametrize("change,stops", [(lambda n: n, True), (another_start, False), (lambda n: n.split()[1], False)])
def test_a_copy_on_the_cluster_is_stopped_only_as_noted(two, change, stops):
    p, note = two.start(machine="login01")
    noted.ask(two, transfer.cancel_command(change(note)), login=True)
    assert ended(p) if stops else runs_on(p)


def test_a_copy_that_cant_be_stopped_is_not_called_cancelled(two, monkeypatch):
    """The machine it runs on can't be reached: the local ssh ends, the copy may go on."""
    monkeypatch.setattr(files_copy, "emit", lambda t: None)
    two.popen = lambda command, **kw: subprocess.Popen(["bash", "-c", command], env=two.env("n0009"), text=True,
                                                       stdin=subprocess.DEVNULL, start_new_session=True, **kw)
    for on_cluster in (True, False):
        if on_cluster:
            monkeypatch.setattr(files_copy, "_cp_command",
                                lambda *a: f'{noted.SH}\necho "PID:$(hh_note $$)"; exec sleep 120')
            work = partial(files_copy._on_cluster, ssh=two, src_path="a", dst_dir="b")
        else:
            monkeypatch.setattr(transfer, "rsync_command",
                                lambda *a, **k: f'{noted.SH}\necho "PID:$(hh_note $$)"; exec sleep 120')
            two.argv = lambda command: ["env", "MACHINE=n0009", f"PATH={two.path}", "bash", "-c", command]
            work = partial(lambda t: transfer.copy_here(two, "a", "b", t.progress, total=1))
        t = files_copy.Transfer("1", "x", "cluster")
        threading.Timer(1, t.progress.cancelled.set).start()
        files_copy._run(t, work)
        assert "may still go on" in t.status and t.json()["finished"] and not t.json()["cancelled"]


@pytest.mark.gnu
def test_the_copies_say_which_program_they_are(two, tmp_path):
    (tmp_path / "a").write_text("x")
    (tmp_path / "s").mkdir()
    (tmp_path / "d").mkdir()
    first = two.on("login01", files_copy._cp_command(str(tmp_path / "a"), str(tmp_path / "d"))).stdout.splitlines()[0]
    assert first.startswith("PID:login01 ") and len(first.split()) == 3
    first = two.on("login01", transfer.rsync_command(str(tmp_path / "s"), str(tmp_path / "d"))).stdout.splitlines()[0]
    assert first.startswith("PID:login01 ") and len(first.split()) == 3
