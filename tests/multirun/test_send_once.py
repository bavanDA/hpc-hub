"""Each job of a run goes into a cluster's queue once, whatever breaks off while it is sent (bin/send.sh, bin/tidy.sh,
submit.sh and ops.submit): the time limit, the connection, HPC Hub, the script itself at any step, two windows that
submit, a Slurm that doesn't say whether it took a job. Submitted again, the run goes on from there. Every sbatch here
is a stand-in (world.py)."""

import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from hpc_hub.core.ssh import REFUSED
from hpc_hub.files import remote_fs
from hpc_hub.multirun import ops, run_files
from tests.multirun.test_ops import Lab, many
from tests.multirun.world import RUN, World

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
NAME = f"hpc-hub-run-{RUN}-"
CL = "bouchet"


def until_sent(w: World, n: int) -> None:
    """Waits until n jobs are in the queue."""
    end = time.monotonic() + 60
    while len(taken(w.fake(CL))) < n:
        assert time.monotonic() < end, "nothing was sent"
        time.sleep(0.02)


def taken(fake: Path) -> list[str]:
    """The jobs Slurm took, one for each time it took it."""
    f = fake / "taken.txt"
    return [line.split("|")[1].removeprefix(NAME) for line in f.read_text().splitlines()] if f.exists() else []


def slow(fake: Path, before: float, after: float = 0.0) -> None:
    """sbatch takes its time: before Slurm has the job, and after, until it says so."""
    f = fake / "bin" / "sbatch"
    f.write_text(f.read_text().replace("#!/bin/sh\n", f"#!/bin/sh\nsleep {before}\n").replace(
        '\necho "$n" ', f'\nsleep {after}\necho "$n" '))


def left_alone(base: Path) -> None:
    """As after the wait for a holder that died, and for an sbatch that was cut off."""
    lock = base / "sync" / ".git" / "hpchub.lock"
    if lock.exists():
        os.utime(lock, (time.time() - 700,) * 2)
    index = base / "sync" / ".git" / "index.lock"
    if index.exists():
        os.utime(index, (time.time() - 700,) * 2)
    for mark in base.glob("sending/*/*"):
        mark.write_text(re.sub(r"^(\d+)(?= .* sbatch$)", lambda m: str(int(m[1]) - 1000), mark.read_text(), flags=re.M))


def all_noted(w: World, c: str, names: set[str]) -> None:
    """Each job is in the queue once, and noted and logged with the id it has there."""
    got = taken(w.fake(c))
    assert Counter(got) == Counter(names)
    ids = {line.split("|")[1].removeprefix(NAME): line.split("|")[0]
           for line in w.log(c, "taken.txt").splitlines()}
    for d in ("ids", "sent"):
        assert {p.name: p.read_text().strip() for p in (w.base(c) / d).iterdir()} == ids
    logged = [(r[3], r[4]) for r in w.events("submitted") if r[1] == c]
    assert sorted(logged) == sorted((j, f"job {i}") for j, i in ids.items())
    assert not list((w.base(c) / "sending").glob("*/*"))
    assert not (w.sync(c) / ".git" / "hpchub.lock").exists()


# -- cut off at every step

STEPS = ["awk", "cat", "date", "find", "git", "grep", "mkdir", "rm", "sbatch", "sed", "squeue", "touch"]


def cut_at_a_step(w: World, c: str) -> None:
    """Each command of the scripts counts, and the one numbered cut-at ends the script there, before or after it."""
    fb, real = w.fake(c) / "bin", w.fake(c) / "real"
    real.mkdir()
    for name in STEPS:
        found = fb / name
        if found.exists():
            found.rename(real / name)
        else:
            (real / name).symlink_to(shutil.which(name, path=w.env(c)["PATH"]))
        (fb / name).write_text(f'''#!/bin/sh
PATH="$FAKE/real:$REAL_PATH"
[ -f "$FAKE/cut-at" ] || exec "$FAKE/real/{name}" "$@"
echo . >> "$FAKE/steps"
read -r at when < "$FAKE/cut-at"
if [ "$(wc -l < "$FAKE/steps")" -lt "$at" ] || ! "$FAKE/real/mkdir" "$FAKE/was-cut" 2>/dev/null; then
  exec "$FAKE/real/{name}" "$@"
fi
[ "$when" = before ] || "$FAKE/real/{name}" "$@"
kill -9 -- "-$(cat "$FAKE/group")"
exit 1
''')
        (fb / name).chmod(0o755)


def send_all(w: World, c: str, **env) -> subprocess.CompletedProcess:
    return w.sh(c, "send.sh", RUN, c, HPCHUB_LOCK_WAIT=1, **env)


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("part", range(6))
def test_cut_off_at_any_step_and_sent_again_each_job_goes_once(tmp_path, when, part):
    home = tmp_path / "w"
    home.mkdir()
    w = World(home, clusters=(CL,), n_jobs=2)
    cut_at_a_step(w, CL)
    path = w.env(CL)["PATH"].split(":", 1)[1]
    env = {"REAL_PATH": path, "HPCHUB_PAUSE": "0"}
    shutil.copytree(home, tmp_path / "first", symlinks=True)
    at, cuts = part + 1, 0
    while True:
        (w.fake(CL) / "cut-at").write_text(f"{at} {when}\n")
        p = subprocess.Popen(["sh", "-c", 'echo $$ > "$FAKE/group"; exec sh "$@"', "sh", w.bin(CL, "send.sh"), RUN, CL],
                             env=w.env(CL, **env), start_new_session=True, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        p.wait(60)
        if not (w.fake(CL) / "was-cut").exists():
            break
        cuts += 1
        time.sleep(0.05)  # an sbatch in a group of its own ends by itself
        (w.fake(CL) / "cut-at").unlink()
        send_all(w, CL, **env)  # at once: what isn't known yet waits, and nothing goes twice
        assert max(Counter(taken(w.fake(CL))).values(), default=0) <= 1, (at, when)
        left_alone(w.base(CL))
        out = send_all(w, CL, **env)
        assert sorted(x[:6] for x in out.stdout.splitlines()) == ["ok g00", "ok g01"], (at, when, out)
        all_noted(w, CL, {"g00", "g01"})
        shutil.rmtree(home)
        shutil.copytree(tmp_path / "first", home, symlinks=True)
        at += 6
    all_noted(w, CL, {"g00", "g01"})
    assert cuts > 5


def test_cut_off_between_any_two_notes_of_a_job_it_goes_once(tmp_path):
    """The steps of submit.sh that start no command of their own."""
    w = World(tmp_path, clusters=(CL,), n_jobs=2)
    submit = w.base(CL) / "submit.sh"
    whole = submit.read_text()
    a, b = whole.index("note() {"), whole.index("unwritten() {")
    writes = [m.end() for m in re.finditer(r'> "\$BASE/[a-z-]+/\$JOB"|>> "\$R/events.log"', whole[a:b])]
    assert len(writes) >= 6
    sent = set()
    for n, at in enumerate(writes):
        submit.write_text(whole[:a + at] + " && kill -9 $$" + whole[a + at:])
        w.sh(CL, "send.sh", RUN, CL, "g00", HPCHUB_LOCK_WAIT=1)
        submit.write_text(whole)
        assert taken(w.fake(CL)) == ["g00"] * (n + 1)
        out = w.sh(CL, "send.sh", RUN, CL, "g00", HPCHUB_LOCK_WAIT=1).stdout
        sid = 500 + n
        assert out == f"ok g00 {sid}\n" and taken(w.fake(CL)) == ["g00"] * (n + 1), n
        assert [r[4] for r in w.events("submitted")][n:] == [f"job {sid}"]
        sent.add(sid)
        # you cancel it: submitted again, it goes again
        (w.fake(CL) / "squeue.txt").write_text("")
        w.ended(CL, str(sid), "CANCELLED by 1000")


# -- the time limit and the connection

@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def test_a_submit_ends_in_its_time_and_the_rest_goes_later_each_job_once(lab, monkeypatch):
    """One limit for all clusters, which hpchub waits for: they go side by side."""
    monkeypatch.setattr(ops, "SEND_LEAST", 5)
    lab.run["jobs"] = many(150)
    assert lab.setup()["ok"]
    for cid in lab.sessions:
        slow(lab.fake(cid), 0.1)
    start = time.monotonic()
    out = ops.submit(lab.sessions, lab.run, lab.said.append, until=start + 1)
    assert time.monotonic() - start < 30
    names = {j["name"] for j in lab.run["jobs"]}
    for cid, name in (("wulver", "Wulver"), ("expanse", "Expanse"), ("bouchet", "Bouchet")):
        n = len(out[cid]["jobs"])
        assert 0 < n < 150 and len(out[cid]["later"]) == 150 - n and not out[cid]["error"], out[cid]["error"]
        assert f"{name} has {n} jobs in its queue so far. The other {150 - n} follow over the next minutes" in lab.said
        assert not (lab.base(cid) / "sync" / ".git" / "hpchub.lock").exists()
    assert out["wulver"]["watcher"] == "scrontab"
    events = lab.shared(f"{run_files.BRANCH}:.hpchub/runs/{RUN}/events.log")
    assert events.count(" submitted ") == sum(len(r["jobs"]) for r in out.values())
    for _ in range(9):
        if ops.tidy(lab.sessions["expanse"], RUN, "expanse") and set(taken(lab.fake("expanse"))) == names:
            break
    assert Counter(taken(lab.fake("expanse"))) == Counter(names)


def test_a_send_cut_off_by_the_time_limit_says_what_was_sent_and_goes_on(lab, monkeypatch):
    lab.run["jobs"] = many(60)
    assert lab.setup()["ok"]
    slow(lab.fake("wulver"), 0.1)
    one = {"wulver": lab.sessions["wulver"]}
    ssh = lab.sessions["wulver"].ssh
    plain, going = ssh.run, []

    def short(command, timeout=60):
        if "send.sh" not in command:
            return plain(command, timeout)
        # the app stops waiting; on the cluster the command goes on, with nobody at the other end
        p = subprocess.Popen(["bash", "-c", command], env=ssh.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(4)
        p.stdout.close()
        p.stderr.close()
        going.append(p)
        raise subprocess.TimeoutExpired(command, 4)
    monkeypatch.setattr(ssh, "run", short)
    out = ops.submit(one, lab.run, lab.said.append)["wulver"]
    assert 0 < len(out["jobs"]) < 60 and len(out["later"]) == 60 - len(out["jobs"])
    assert "no answer in 4 seconds" in out["error"] and f"It has {len(out['jobs'])} jobs" in out["error"]
    assert "send.sh" not in out["error"] and "HPCHUB" not in out["error"]
    going[0].wait(60)
    assert Counter(taken(lab.fake("wulver"))) == Counter(j["name"] for j in lab.run["jobs"])
    assert not (lab.base("wulver") / "sync" / ".git" / "hpchub.lock").exists()
    assert "watch.sh" in lab.log("wulver", "scrontab.txt")  # the watcher started all the same
    events = lab.shared(f"{run_files.BRANCH}:.hpchub/runs/{RUN}/events.log")
    assert events.count(" wulver submitted ") == 60
    monkeypatch.setattr(ssh, "run", plain)
    again = ops.submit(one, lab.run, lab.said.append)["wulver"]
    assert len(again["jobs"]) == 60 and not again["later"] and not again["error"]
    assert len(taken(lab.fake("wulver"))) == 60


def test_a_stop_signal_ends_the_send_after_its_job_and_lets_the_lock_go(tmp_path):
    w = World(tmp_path, clusters=(CL,), n_jobs=30)
    slow(w.fake(CL), 0.1, 0.1)
    p = subprocess.Popen(["sh", w.bin(CL, "send.sh"), RUN, CL], env=w.env(CL), start_new_session=True,
                         stdout=subprocess.PIPE, text=True)
    until_sent(w, 3)
    os.killpg(p.pid, signal.SIGTERM)
    p.communicate(timeout=60)
    assert len(taken(w.fake(CL))) < 10
    left_alone(w.base(CL))
    assert w.sh(CL, "tidy.sh", RUN, CL).stdout == "state=open\n"
    all_noted(w, CL, {f"g{i:02d}" for i in range(30)})


# -- two at once

def test_two_windows_that_submit_send_each_job_once(lab):
    lab.run["jobs"] = many(40)
    assert lab.setup()["ok"]
    for cid in lab.sessions:
        slow(lab.fake(cid), 0.02)
    got = []
    windows = [threading.Thread(target=lambda: got.append(lab.submit())) for _ in range(2)]
    for th in windows:
        th.start()
    for th in windows:
        th.join()
    for cid in lab.sessions:
        assert Counter(taken(lab.fake(cid))) == Counter(j["name"] for j in lab.run["jobs"])
        assert [(len(g[cid]["jobs"]), g[cid]["error"]) for g in got] == [(40, "")] * 2


def test_a_lock_taken_from_a_script_still_at_work_sends_no_job_twice(tmp_path):
    """One that was held up for ten minutes (a node put to sleep, a disk that hung) goes on beside the next."""
    w = World(tmp_path, clusters=(CL,), n_jobs=60)
    slow(w.fake(CL), 0.03, 0.03)
    first = w.start(CL, "send.sh", RUN, CL)
    until_sent(w, 5)
    os.utime(w.sync(CL) / ".git" / "hpchub.lock", (time.time() - 700,) * 2)
    second = w.start(CL, "send.sh", RUN, CL)
    for p in (first, second):
        p.communicate(timeout=100)
    assert Counter(taken(w.fake(CL))) == Counter(f"g{i:02d}" for i in range(60))


def test_a_job_sent_by_another_script_after_the_look_does_not_go_again(tmp_path):
    w = World(tmp_path, clusters=(CL,), n_jobs=3)
    script = """
        RUN=$1 CL=$2 R=$3 BASE=$4
        . "$R/bin/common.sh"
        queue
        copies >/dev/null
        sh "$BASE/submit.sh" g01 >/dev/null
        send auto g01 g02"""
    res = subprocess.run(["sh", "-c", script, "sh", RUN, CL, Path(w.bin(CL, "send.sh")).parent.parent, w.base(CL)],
                         env=w.env(CL), capture_output=True, text=True, timeout=60)
    assert Counter(taken(w.fake(CL))) == Counter(["g01", "g02"]), res
    assert "ok g01 500" in res.stdout


def test_a_busy_cluster_says_what_is_in_its_queue_and_sends_nothing(tmp_path):
    w = World(tmp_path, clusters=(CL,), n_jobs=3)
    assert w.sh(CL, "send.sh", RUN, CL, "g01").stdout == "ok g01 500\n"
    (w.sync(CL) / ".git" / "hpchub.lock").mkdir()
    res = send_all(w, CL)
    assert res.stdout.splitlines() == ["ok g01 500", "busy"] and taken(w.fake(CL)) == ["g01"]


def test_the_watcher_job_is_not_queued_twice(tmp_path):
    lab = Lab(tmp_path, agent="expanse")
    assert lab.setup()["ok"]
    (lab.fake("expanse") / "scrontab-off").write_text("")
    first = lab.submit()["expanse"]
    queue = lab.fake("expanse") / "squeue.txt"
    queue.write_text(queue.read_text().replace("503||", f"503|{NAME}watch|"))  # its name is in the script
    again = lab.submit()["expanse"]
    assert first["watcher"] == again["watcher"] == "job:503" and first["jobs"] == again["jobs"]
    assert lab.log("expanse", "sbatch.log").count("watch-job.sh") == 1


def test_stop_ends_a_send_at_work_and_a_new_submit_sends_what_was_cancelled(tmp_path):
    w = World(tmp_path, clusters=(CL,), n_jobs=40)
    slow(w.fake(CL), 0.1)
    p = w.start(CL, "send.sh", RUN, CL)
    until_sent(w, 3)
    res = w.sh(CL, "stop.sh", RUN, CL)
    p.communicate(timeout=60)
    sent = len(taken(w.fake(CL)))
    assert res.returncode == 0 and sent < 40 and w.log(CL, "squeue.txt") == ""  # none came after the stop
    out = send_all(w, CL)
    assert out.returncode == 0 and out.stdout.count("ok ") == 40
    waiting = [line.split("|")[1] for line in w.log(CL, "squeue.txt").splitlines()]
    assert len(waiting) == len(set(waiting)) == 40


# -- Slurm doesn't say

@pytest.mark.parametrize("says", ["Socket timed out on send/recv operation", ""])
def test_a_job_slurm_took_without_saying_so_does_not_go_again(tmp_path, says):
    w = World(tmp_path, clusters=(CL,), n_jobs=2)
    f = w.fake(CL) / "bin" / "sbatch"
    whole = f.read_text()
    f.write_text(whole.replace('\necho "$n" ', f'\necho "sbatch: error: {says}" >&2; exit 1 ' if says else "\nexit 0"))
    res = send_all(w, CL)
    assert res.returncode == 1 and "did not say whether" in res.stdout and taken(w.fake(CL)) == ["g00"]
    f.write_text(whole)
    (w.fake(CL) / "squeue-fails").write_text("")
    assert send_all(w, CL).stdout.startswith("wait g00 ")  # nothing on a guess, and the others go
    (w.fake(CL) / "squeue-fails").unlink()
    assert send_all(w, CL).stdout.count("ok ") == 2
    all_noted(w, CL, {"g00", "g01"})


def test_a_job_slurm_did_not_take_goes_once_that_is_sure(tmp_path):
    w = World(tmp_path, clusters=(CL,), n_jobs=1)
    slow(w.fake(CL), 30)
    f = w.fake(CL) / "bin" / "sbatch"
    res = send_all(w, CL, HPCHUB_SBATCH_TIME=1)
    assert "did not say whether" in res.stdout and taken(w.fake(CL)) == []
    f.write_text(f.read_text().replace("sleep 30\n", ""))
    assert "a moment ago" in send_all(w, CL).stdout and taken(w.fake(CL)) == []
    left_alone(w.base(CL))
    assert send_all(w, CL).stdout == "ok g00 500\n"


def test_a_fixed_job_goes_again_once_and_a_running_one_stays(tmp_path):
    w = World(tmp_path, clusters=(CL,), n_jobs=2)
    send_all(w, CL)
    w.queue(CL, f"501|{NAME}g01|RUNNING")
    w.ended(CL, "500", "FAILED")
    assert w.sh(CL, "tidy.sh", RUN, CL).stdout == "state=open\n" and len(taken(w.fake(CL))) == 2
    w.change("events.log", f"2000 {CL} fixed g00 try 1\n")
    for _ in range(2):
        assert send_all(w, CL).stdout.splitlines() in (["ok g01 501", "ok g00 502"], ["ok g00 502", "ok g01 501"])
    assert taken(w.fake(CL)) == ["g00", "g01", "g00"] and [r[3] for r in w.events("resubmitted")] == ["g00"]


def test_the_time_limit_does_not_reach_the_jobs(tmp_path):
    """sbatch gives a job the variables it is started with."""
    w = World(tmp_path, clusters=(CL,), n_jobs=1)
    f = w.fake(CL) / "bin" / "sbatch"
    f.write_text(f.read_text().replace("#!/bin/sh\n", '#!/bin/sh\nenv > "$FAKE/env.txt"\n'))
    send_all(w, CL)
    assert "HPCHUB_SEND" not in w.log(CL, "env.txt")


# -- thousands

def test_ten_thousand_jobs_in_the_queue_are_looked_through_in_seconds(lab):
    """A round that took longer than its time limit never came to sending the rest."""
    lab.run["jobs"] = many(10_000)
    assert lab.setup()["ok"]
    (lab.fake("bouchet") / "sbatch-fails").write_text("sbatch: error: QOSMaxSubmitJobPerUserLimit\n")
    ops.submit({"bouchet": lab.sessions["bouchet"]}, lab.run, lab.said.append)
    (lab.fake("bouchet") / "sbatch-fails").unlink()
    base, names = lab.base("bouchet"), [j["name"] for j in lab.run["jobs"]]
    for d in ("ids", "sent", "round"):
        (base / d).mkdir(exist_ok=True)
    for i, name in enumerate(names[:-5]):
        (base / "ids" / name).write_text(f"{i + 500}\n")
        (base / "sent" / name).write_text(f"{i + 500}\n")
        (base / "round" / name).write_text("0\n")
    (lab.fake("bouchet") / "squeue.txt").write_text(
        "".join(f"{i + 500}|{NAME}{name}|PENDING\n" for i, name in enumerate(names[:-5])))
    (lab.fake("bouchet") / "next-id").write_text("20000\n")
    start = time.monotonic()
    assert ops.tidy(lab.sessions["bouchet"], RUN, "bouchet") == "open"
    assert time.monotonic() - start < 60
    assert sorted(taken(lab.fake("bouchet"))) == names[-5:] and "scancel.log" not in os.listdir(lab.fake("bouchet"))
    out = ops.submit({"bouchet": lab.sessions["bouchet"]}, lab.run, lab.said.append)["bouchet"]
    assert len(out["jobs"]) == 10_000 and not out["later"] and len(taken(lab.fake("bouchet"))) == 5


# -- a run that an older HPC Hub set up, and what the files of a run do

def test_the_scripts_of_an_older_run_get_only_the_jobs_not_in_the_queue(lab):
    assert lab.setup()["ok"]
    one = {"bouchet": lab.sessions["bouchet"]}
    ops.submit({"expanse": lab.sessions["expanse"]}, lab.run, lab.said.append)
    seen = lab.home("bouchet") / "asked"
    old = ('#!/bin/sh\nshift 2; echo "$*" >> "$HOME/asked"\nfor j in "$@"; do\n'
           f'  echo "ok $j $(sh "$HOME/.hpc-hub/runs/{RUN}/submit.sh" "$j")"\ndone\n')
    sync = lab.base("expanse") / "sync"
    (sync / ".hpchub" / "runs" / RUN / "bin" / "send.sh").write_text(old)
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.edu", "commit", "-qam", "old"], cwd=sync,
                   check=True, env=env)
    subprocess.run(["git", "push", "-q"], cwd=sync, check=True, env=env)
    (lab.fake("bouchet") / "squeue.txt").write_text(f"77|{NAME}g01|PENDING\n78|{NAME}watch|RUNNING\n")
    out = ops.submit(one, lab.run, lab.said.append)["bouchet"]
    assert out["jobs"] == {"g01": "77", "g02": "500", "g00": "501"} and not out["error"], out
    assert sorted(seen.read_text().split()) == ["g00", "g02"]


def test_who_may_read_the_runs_files_stays_as_you_set_it_and_old_leftovers_go(lab):
    assert lab.setup()["ok"]
    one = {"expanse": lab.sessions["expanse"]}
    ops.submit(one, lab.run, lab.said.append)
    base, hub = lab.base("expanse"), lab.home("expanse") / ".hpc-hub"
    (base / "job.sh").chmod(0o700)
    (base / "conf").chmod(0o600)
    left = [hub / "files-abc123", base / ".files-abc123" / "all" / "conf"]
    fresh = hub / "files-def456"
    for f in (*left, fresh):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("half")
    for f in (left[0], base / ".files-abc123"):
        os.utime(f, (time.time() - 2 * 86400,) * 2)
    ops.submit(one, lab.run, lab.said.append)
    assert (base / "job.sh").stat().st_mode & 0o777 == 0o700 and (base / "conf").stat().st_mode & 0o777 == 0o600
    assert not left[0].exists() and not (base / ".files-abc123").exists() and fresh.exists()


def test_files_wait_for_a_free_session_of_the_login(monkeypatch, tmp_path):
    """The server ends a session over its limit before anything ran in it."""
    held = []

    class Ssh:
        _plain = threading.BoundedSemaphore(1)
        asked = 0

        def node_argv(self, command):
            self.asked += 1
            if self.asked < 3:
                return ["sh", "-c", f'cat > /dev/null; echo "{REFUSED}" >&2; exit 255']
            return ["bash", "-c", command]
    monkeypatch.setattr(remote_fs, "REFUSED_WAITS", (0.01, 0.01, 0.01))
    ssh, real = Ssh(), subprocess.run
    monkeypatch.setattr(remote_fs.subprocess, "run", lambda *a, **k: (held.append(ssh._plain._value), real(*a, **k))[1])
    res = remote_fs.fed(ssh, 'cat > "$1"', [str(tmp_path / "f")], b"whole")
    assert res.returncode == 0 and (tmp_path / "f").read_bytes() == b"whole"
    assert ssh.asked == 3 and held == [0, 0, 0] and ssh._plain._value == 1
