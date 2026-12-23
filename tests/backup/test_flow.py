"""The whole backup on a stand-in cluster: scan, plan, trial run, copy and check. Scratch must come out exactly as
it went in, and only the planned files may land in project."""

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from hpc_hub.backup import copy, plan, scan
from hpc_hub.backup.model import Destination, Purge
from hpc_hub.core.config import ComputeProfile

from .conftest import SBATCH, put, snapshot

PURGE = Purge(days=30, basis="mtime")


def work(cluster, scan_id):
    return cluster.home / ".hpc-hub/backup" / scan_id


def run_scan(cluster, purge=PURGE, horizon=14):
    scan_id = scan.new_id()
    job = scan.script(scan_id, str(cluster.scratch), purge, horizon, ComputeProfile())
    res = cluster.run(scan.start_command(scan_id, {"id": scan_id}, job))
    assert res.returncode == 0, res.stderr
    d = work(cluster, scan_id)
    assert (d / "state").read_text().strip() == "done", (d / "find.err").read_text()
    return scan_id, json.loads((d / "summary.json").read_text())


def make_plan(cluster, summary, quota_gb=100.0, used_gb=1.0):
    dest = Destination(path=str(cluster.project), label="Project", used_gb=used_gb, quota_gb=quota_gb)
    return plan.build(summary, dest)


def job(cluster, scan_id, p, mode):
    j = copy.script(mode, scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                    hardlinks=True, total_bytes=p.bytes)
    res = cluster.run(copy.start_command(scan_id, mode, j, plan.rules_json(p) if mode == "dry" else ""))
    assert res.returncode == 0, res.stderr
    d = work(cluster, scan_id)
    state = (d / "copy.state").read_text().strip()
    if state == "failed":  # why, with the test's failure
        for f in sorted(d.glob("copy.why")) + sorted(d.glob("*.err")) + sorted(d.glob("*.out")):
            print(f"{f.name}: {f.read_text(errors='replace')[-2000:]}")
    return state


def copied(cluster):
    dest = cluster.project / "from-scratch"
    return {str(p.relative_to(dest)) for p in dest.rglob("*") if (p.is_file() or p.is_symlink())
            and ".hpc-hub" not in p.parts and p.name != "BACKUP-NOTES.md"}


def test_scan_plan_try_copy_check(cluster, tree):
    before = snapshot(cluster.scratch)
    scan_id, summary = run_scan(cluster)
    assert summary["files"] == 19 and summary["at_risk_files"] == 18  # all but today's file
    assert summary["hardlinks"] == 2 and summary["soonest_days"] < 0
    folders = {f["path"]: f for f in summary["folders"]}
    assert folders["proj"]["git"] and folders["proj"]["links_out"] == 2 and folders["proj"]["sparse"] == 1
    p = make_plan(cluster, summary)
    kept = {(i.folder, i.kind) for i in p.items}
    assert ("runs/sweep/results", "results") in kept and ("runs/sweep", "code") in kept
    assert ("runs/sweep/__pycache__", "regen") not in kept

    assert job(cluster, scan_id, p, "dry") == "tried"
    dry = json.loads((work(cluster, scan_id) / "dry.json").read_text())
    assert dry["hash"] == p.hash and dry["files"] > 0 and dry["will_replace"] == 0
    assert copied(cluster) == set()  # a trial run copies nothing

    assert job(cluster, scan_id, p, "copy") == "done"
    got = copied(cluster)
    assert {"runs/sweep/results/table.csv", "runs/sweep/results/plot.png", "runs/sweep/train.py",
            "proj/main.c", "proj/-rf", "proj/new\nline.txt", "proj/tab\tname.csv", "proj/résumé.md",
            "proj/.git/config", "proj/inside_link", "proj/outside_link", "proj/dangling_link"} <= got
    assert "runs/sweep/ckpt_epoch3.pt" in got  # the newest checkpoint goes anyway
    assert not {"runs/sweep/ckpt_epoch1.pt", "runs/sweep/ckpt_epoch2.pt"} & got
    assert not any("__pycache__" in g for g in got) and "runs/sweep/new_today.csv" not in got
    dest = cluster.project / "from-scratch"
    assert os.path.islink(dest / "proj/outside_link")  # links stay links, never followed
    assert os.readlink(dest / "proj/outside_link") == "/etc/hostname"
    result = json.loads((work(cluster, scan_id) / "result.json").read_text())
    assert result["mismatches"] == 0 and result["verified"] == "checksum" and not result["failed"]
    notes = (dest / "BACKUP-NOTES.md").read_text()
    assert "Nothing in scratch was changed or deleted" in notes and "Left out" in notes

    assert snapshot(cluster.scratch) == before  # not one file in scratch changed, moved or went away


def test_copy_needs_the_trial_run_of_the_same_plan(cluster, tree):
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    assert job(cluster, scan_id, p, "copy") == "failed"
    assert "Try it first" in (work(cluster, scan_id) / "copy.why").read_text()
    assert job(cluster, scan_id, p, "dry") == "tried"
    other = plan.build(summary, Destination(str(cluster.project), "Project", quota_gb=100),
                       choices=[{"path": "runs/sweep", "class": "code", "keep": False}])
    assert other.hash != p.hash and job(cluster, scan_id, other, "copy") == "failed"  # changed after the trial run
    assert copied(cluster) == set()


def test_refuses_without_space(cluster, tree):
    (cluster.bin / "df").write_text("#!/bin/bash\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\n"
                                    "echo 'fake 100 99 1 99% /'\n")
    (cluster.bin / "df").chmod(0o755)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    assert job(cluster, scan_id, p, "dry") == "failed"
    assert "Not enough space" in (work(cluster, scan_id) / "copy.why").read_text()
    assert copied(cluster) == set()


def test_destination_must_be_from_scratch_outside_scratch(cluster, tree):
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    inside = str(cluster.scratch / "x" / "from-scratch")
    j = copy.script("dry", scan_id, str(cluster.scratch), inside, "", p.hash, ComputeProfile())
    cluster.run(copy.start_command(scan_id, "dry", j, plan.rules_json(p)))
    assert "inside scratch" in (work(cluster, scan_id) / "copy.why").read_text()
    j = copy.script("dry", scan_id, str(cluster.scratch), str(cluster.project), "", p.hash, ComputeProfile())
    cluster.run(copy.start_command(scan_id, "dry", j, plan.rules_json(p)))
    assert "from-scratch" in (work(cluster, scan_id) / "copy.why").read_text()
    with pytest.raises(ValueError):
        plan.check_dest(inside, [Destination(str(cluster.scratch / "x"), "Project")], str(cluster.scratch))


def test_newer_files_in_project_win_and_replaced_ones_are_kept(cluster, tree):
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    assert job(cluster, scan_id, p, "dry") == "tried" and job(cluster, scan_id, p, "copy") == "done"
    dest = cluster.project / "from-scratch"
    mine = dest / "runs/sweep/train.py"
    mine.write_text("my newer edit\n")  # changed in project after the copy
    old = dest / "proj/main.c"
    old.write_text("older and different\n")
    t = time.time() - 60 * 86400
    os.utime(old, (t, t))
    before = snapshot(cluster.scratch)
    assert job(cluster, scan_id, p, "dry") == "tried"
    assert json.loads((work(cluster, scan_id) / "dry.json").read_text())["will_replace"] == 1
    assert job(cluster, scan_id, p, "copy") == "done"
    assert mine.read_text() == "my newer edit\n"  # --update: never overwritten
    assert old.read_text() == "int main(){}\n"
    kept = list((dest / ".hpc-hub-replaced").rglob("main.c"))
    assert len(kept) == 1 and kept[0].read_text() == "older and different\n"
    assert snapshot(cluster.scratch) == before


def test_a_killed_copy_starts_again_where_it_was(cluster, tree):
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    assert job(cluster, scan_id, p, "dry") == "tried"
    d = work(cluster, scan_id)
    (d / "copy.sbatch").write_text(copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash,
                                               ComputeProfile(), hardlinks=True, total_bytes=p.bytes))
    proc = subprocess.Popen(["bash", "copy.sbatch"], cwd=d, env={**cluster.env, "SLOW_RSYNC": "1"},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + 20
    while time.time() < end and (d / "copy.state").read_text().strip() != "copying":
        time.sleep(0.1)
    os.killpg(proc.pid, signal.SIGKILL)  # the node went away
    proc.wait(timeout=20)
    before = snapshot(cluster.scratch)
    assert job(cluster, scan_id, p, "copy") == "done"
    assert json.loads((d / "result.json").read_text())["mismatches"] == 0
    assert snapshot(cluster.scratch) == before


def test_the_weekly_check_scans_like_a_scan_by_hand(cluster, tree):
    from hpc_hub.agents import catalog, schedules
    from hpc_hub.backup import remind
    from hpc_hub.core.config import AgentSettings
    sc = remind.schedule(str(cluster.scratch), PURGE, "wulver")
    text = schedules.script(sc, catalog.CLAUDE, AgentSettings(), ComputeProfile())
    sdir = cluster.home / "sched"
    sdir.mkdir()
    (sdir / "run.sbatch").write_text(text.replace(schedules.folder_of(sc.name), str(sdir), 1))
    res = subprocess.run(["bash", "run.sbatch"], cwd=sdir, env={**cluster.env, "HPCHUB_ONCE": "1"},
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    found = list((cluster.home / ".hpc-hub/backup").glob("*/summary.json"))
    assert len(found) == 1 and json.loads(found[0].read_text())["at_risk_files"] == 18
    assert (found[0].parent / "state").read_text().strip() == "done"
    assert scan.ID.match(found[0].parent.name)


def test_a_copy_out_of_time_goes_on_in_a_new_job(cluster, tree):
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    assert job(cluster, scan_id, p, "dry") == "tried"
    d = work(cluster, scan_id)
    j = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(), hardlinks=True,
                    total_bytes=p.bytes)
    (d / "copy.sbatch").write_text(j)
    env = {**cluster.env, "SLOW_RSYNC": "1"}
    proc = subprocess.Popen(["bash", "copy.sbatch"], cwd=d, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    end = time.time() + 20
    while time.time() < end and (d / "copy.state").read_text().strip() != "copying":
        time.sleep(0.1)
    time.sleep(0.5)
    proc.send_signal(signal.SIGUSR1)  # what Slurm sends five minutes before the time limit
    assert proc.wait(timeout=20) == 0
    assert (d / "copy.state").read_text().strip() == "resubmitted" and (d / "resubmits").read_text().strip() == "1"
    assert "HPCHUB_RESUBMIT=1" in Path(cluster.env["FAKE_SBATCH_LOG"]).read_text()
    res = subprocess.run(["bash", "copy.sbatch"], cwd=d, env={**cluster.env, "HPCHUB_RESUBMIT": "1"},
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0 and (d / "copy.state").read_text().strip() == "done"
    assert "runs/sweep/results/table.csv" in copied(cluster)


def wait_for(path, text, seconds=20):
    for _ in range(int(seconds * 20)):
        if path.exists() and path.read_text().strip() == text:
            return True
        time.sleep(0.05)
    return False


def test_a_scan_runs_on_the_node_without_a_new_job(cluster):
    scan_id = scan.new_id()
    job = scan.script(scan_id, str(cluster.scratch), PURGE, 14, ComputeProfile())
    res = cluster.run(scan.start_command(scan_id, {"id": scan_id}, job, on_node=True))
    assert res.returncode == 0, res.stderr
    d = work(cluster, scan_id)
    assert res.stdout.strip() == (d / "pid").read_text().strip()
    assert wait_for(d / "state", "done"), (d / "slurm.out").read_text()
    assert (d / "summary.json").exists() and not (cluster.root / "sbatch.log").exists()


def test_cancelling_stops_a_scan_on_the_node(cluster):
    scan_id = scan.new_id()
    job = "#!/bin/bash\nsleep 30\necho done > state\n"
    cluster.run(scan.start_command(scan_id, {"id": scan_id}, job, on_node=True))
    d = work(cluster, scan_id)
    pid = (d / "pid").read_text().strip()
    time.sleep(0.2)
    cluster.run(scan.cancel_command(scan_id))
    assert (d / "state").read_text().strip() == "cancelled"
    for _ in range(100):
        if subprocess.run(["kill", "-0", pid], capture_output=True).returncode:
            return
        time.sleep(0.05)
    raise AssertionError("the scan is still running")


def test_a_file_that_changed_during_the_copy_goes_where_its_folder_goes(cluster):
    """Code goes to home here. train.py is edited between the copy and the check: the second copy goes to home too,
    not to the project folder with home's old one called fine. A file that can't be read counts once."""
    s = cluster.scratch
    put(s / "proj" / "src" / "train.py", b"print(1)\n", 40)
    put(s / "proj" / "results" / "t.csv", b"1\n" * 50, 40)
    locked = put(s / "proj" / "results" / "locked.csv", b"secret\n", 40)
    locked.chmod(0)
    if os.access(locked, os.R_OK):
        pytest.skip("root reads everything")
    scan_id, summary = run_scan(cluster)
    home = cluster.home / "from-scratch"
    p = plan.build(summary, Destination(path=str(cluster.project), label="Project", used_gb=1, quota_gb=100),
                   home=Destination(path=str(cluster.home), label="Home", used_gb=1, quota_gb=100), code_to_home=True)
    for mode in ("dry", "copy"):
        script = copy.script(mode, scan_id, str(s), p.dest, str(home), p.hash, ComputeProfile(), hardlinks=True,
                             total_bytes=p.bytes)
        if mode == "copy":
            edit = f"printf 'print(2222)\\n' > {s}/proj/src/train.py"
            assert script.count("\nstate verifying") == 1
            script = script.replace("\nstate verifying", f"\n{edit}\nstate verifying")
        res = cluster.run(copy.start_command(scan_id, mode, script, plan.rules_json(p) if mode == "dry" else ""))
        assert res.returncode == 0, res.stderr
    assert (home / "proj" / "src" / "train.py").read_bytes() == b"print(2222)\n"
    assert not list(cluster.project.rglob("train.py"))
    result = json.loads((work(cluster, scan_id) / "result.json").read_text())
    assert [(f["path"], f["why"]) for f in result["failed"]] == [(str(locked), "Permission denied (13)")]
    assert result["copied_files"] == 2


# names that rsync, a shell or a pattern could take for something else, at the top of scratch and deeper
NAMES = ["#notes.csv", ";old.csv", "#dir/a.csv", ";dir/deep/b.csv", "# x.csv", "-n.csv", " space.csv", "run[1].csv",
         "new\nline.csv", "a -> b.csv", "\\#101.csv", 'say "hi": x.csv', "*.csv", "proj/#notes.csv", "proj/;x/c.csv",
         "proj/# y/run[2].csv", "proj/-f.csv", "plain.csv"]


def released_list(cluster, scan_id):
    """The list of an earlier version: bare names."""
    path = work(cluster, scan_id) / "listfilter.py"
    path.write_text(path.read_text().replace('fh.write(b"/" + os.fsencode(name)', "fh.write(os.fsencode(name)"))


def do(cluster, scan_id, p, mode, change=lambda script: script, before=lambda: None, home=""):
    """A trial run or a copy whose job script is changed first; before runs once its files are written."""
    script = change(copy.script(mode, scan_id, str(cluster.scratch), p.dest, home, p.hash, ComputeProfile(),
                                hardlinks=True, total_bytes=p.bytes))
    line = copy.start_command(scan_id, mode, script, plan.rules_json(p) if mode == "dry" else "")
    write, submit = line.split(" && sbatch ")
    assert cluster.run(write).returncode == 0
    before()
    assert cluster.run(f"cd {work(cluster, scan_id)} && sbatch {submit}").returncode == 0
    d = work(cluster, scan_id)
    why = (d / "copy.why").read_text() if (d / "copy.why").exists() else ""
    assert (d / "copy.state").read_text().strip() == ("tried" if mode == "dry" else "done"), why
    return json.loads((d / ("dry.json" if mode == "dry" else "result.json")).read_text())


def test_every_name_arrives(cluster):
    for name in NAMES:
        put(cluster.scratch / name, name.encode(), 40)
    os.symlink("plain.csv", cluster.scratch / "#link")
    os.link(cluster.scratch / "#notes.csv", cluster.scratch / ";hard.csv")
    t = time.time() - 40 * 86400
    os.utime(cluster.scratch / "#link", (t, t), follow_symlinks=False)
    before = snapshot(cluster.scratch)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    dry = do(cluster, scan_id, p, "dry")
    assert dry["files"] == len(NAMES) + 2 and not dry.get("first_time")
    result = do(cluster, scan_id, p, "copy")
    dest = cluster.project / "from-scratch"
    assert copied(cluster) == {*NAMES, "#link", ";hard.csv"}
    assert all((dest / name).read_bytes() == name.encode() for name in NAMES)
    assert (dest / "#notes.csv").samefile(dest / ";hard.csv")
    assert (result["copied_files"], result["mismatches"], result["failed"], result.get("differ", [])) == \
        (len(NAMES) + 2, 0, [], [])
    assert snapshot(cluster.scratch) == before


def test_a_name_that_the_copy_passed_over_comes_the_second_time(cluster):
    """The check goes by what the scan found, not by the list that rsync got."""
    for name in NAMES:
        put(cluster.scratch / name, name.encode(), 40)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    do(cluster, scan_id, p, "dry")
    shorter = "python3 -I -c 'open(\"copy.list0\", \"wb\").write(b\"/plain.csv\\0\")'"
    result = do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate copying", f"\n{shorter}\nstate copying"))
    assert copied(cluster) == set(NAMES) and (result["copied_files"], result["mismatches"]) == (len(NAMES), 0)


def test_a_file_that_never_arrives_is_counted_and_named(cluster):
    for name in NAMES:
        put(cluster.scratch / name, name.encode(), 40)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    do(cluster, scan_id, p, "dry")
    result = do(cluster, scan_id, p, "copy", before=lambda: released_list(cluster, scan_id))
    gone = {n for n in NAMES if n[0] in "#;"}
    assert copied(cluster) == set(NAMES) - gone and set(result["differ"]) == gone
    assert (result["copied_files"], result["mismatches"]) == (len(NAMES) - len(gone), len(gone))
    assert f"Copied {len(NAMES) - len(gone)} files" in (cluster.project / "from-scratch/BACKUP-NOTES.md").read_text()


def test_the_next_copy_brings_what_an_earlier_version_left_out_and_says_so(cluster):
    for name in NAMES:
        put(cluster.scratch / name, name.encode(), 40)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    dest = cluster.project / "from-scratch"
    gone = {n for n in NAMES if n[0] in "#;"}
    for name in set(NAMES) - gone:
        put(dest / name, name.encode())
        shutil.copystat(cluster.scratch / name, dest / name)
    (dest / "BACKUP-NOTES.md").write_text(f"## 2026-12-01 10:00 from {cluster.scratch}\n\nCopied 18 files, 0 MB\n")
    assert do(cluster, scan_id, p, "dry")["first_time"] == len(gone)
    released_list(cluster, scan_id)  # as when the trial run was an earlier version's
    result = do(cluster, scan_id, p, "copy")
    assert copied(cluster) == set(NAMES) and (result["copied_files"], result["mismatches"]) == (len(NAMES), 0)
    assert f"First copied now: {len(gone)} files" in (dest / "BACKUP-NOTES.md").read_text()
    assert do(cluster, scan_id, p, "dry")["first_time"] == 0


def test_a_file_changed_in_the_copy_is_found_by_its_own_name(cluster):
    """Also where rsync prints a name another way, and in a link: what it points to isn't a part of its name."""
    odd = [n for n in NAMES if n != "plain.csv"]
    for name in NAMES:
        put(cluster.scratch / name, name.encode(), 40)
    os.symlink("a.csv", cluster.scratch / "#link")
    t = time.time() - 40 * 86400
    os.utime(cluster.scratch / "#link", (t, t), follow_symlinks=False)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    do(cluster, scan_id, p, "dry")
    dest = cluster.project / "from-scratch"

    def spoil(j):  # the same size and time, so only the checksum tells
        lines = "import os\n" + "".join(
            f"s = os.stat({str(dest / n)!r}); open({str(dest / n)!r}, 'r+b').write(b'?'); "
            f"os.utime({str(dest / n)!r}, ns=(s.st_atime_ns, s.st_mtime_ns))\n" for n in odd)
        lines += f"os.remove({str(dest / '#link')!r}); os.symlink('b.csv', {str(dest / '#link')!r})\n"
        (cluster.root / "spoil.py").write_text(lines)
        return j.replace("\nstate verifying", f"\npython3 {cluster.root}/spoil.py\nstate verifying")
    result = do(cluster, scan_id, p, "copy", spoil)
    assert all((dest / n).read_bytes() == n.encode() for n in NAMES) and os.readlink(dest / "#link") == "a.csv"
    assert (result["copied_files"], result["mismatches"]) == (len(NAMES) + 1, 0)
    listed = (work(cluster, scan_id) / "mismatch.list0").read_bytes().split(b"\0")
    assert sorted(listed) == sorted([b"", b"/#link", *(b"/" + n.encode() for n in odd)])


def tried(cluster, *files):
    """files in scratch, 40 days old, scanned and tried: (scan id, plan, what the trial run found)."""
    for name in files:
        put(cluster.scratch / name, name.encode(), 40)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    return scan_id, p, do(cluster, scan_id, p, "dry")


# rsync where one of its two processes loses the race for the folder of the replaced files, each time that folder isn't
# there yet: links stay as they are and it says nothing (0), or it stops before the first file (11)
LOSES = r"""#!/bin/bash
for a in "$@"; do case $a in --backup-dir=*) old=${a#*=};; esac; done
case " $* " in *"--files-from=LIST"*) [ -z "${old:-}" ] || [ -d "$old" ] || LOSER;; esac
exec REAL "$@"
"""


def loses(cluster, listed, loser):
    real = cluster.bin / "rsync-real"
    (cluster.bin / "rsync").rename(real)
    (cluster.bin / "rsync").write_text(LOSES.replace("LIST", listed).replace("LOSER", loser)
                                       .replace("REAL", str(real)))
    (cluster.bin / "rsync").chmod(0o755)


def an_older_one(cluster, name):
    """name is in project already, with an older text."""
    return put(cluster.project / "from-scratch" / name, b"older", 60)


def test_a_changed_link_is_mended_however_rsyncs_processes_meet(cluster):
    put(cluster.scratch / "a.csv", b"a", 40)
    os.symlink("a.csv", cluster.scratch / "link")
    t = time.time() - 40 * 86400
    os.utime(cluster.scratch / "link", (t, t), follow_symlinks=False)
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    do(cluster, scan_id, p, "dry")
    link = cluster.project / "from-scratch/link"
    loses(cluster, "mismatch", 'set -- "${@/#-l/--no-links}"')
    result = do(cluster, scan_id, p, "copy", lambda j: j.replace(
        "\nstate verifying", f"\nln -sfn b.csv {link}\nstate verifying"))
    assert os.readlink(link) == "a.csv" and (result["copied_files"], result["mismatches"]) == (2, 0)
    kept = list(link.parent.glob(".hpc-hub-replaced/*/link"))
    assert len(kept) == 1 and os.readlink(kept[0]) == "b.csv"


@pytest.mark.parametrize("listed", ["copy", "mismatch"])
def test_a_changed_file_is_replaced_however_rsyncs_processes_meet(cluster, listed):
    old = cluster.project / "from-scratch/a.csv"
    if listed == "copy":  # else the first copy replaces nothing, and only the second needs the folder
        an_older_one(cluster, "a.csv")
    scan_id, p, _ = tried(cluster, "a.csv")
    loses(cluster, listed, "exit 11")
    spoil = f"\nprintf '?.csv' > {old}; touch -r {cluster.scratch}/a.csv {old}\nstate verifying"
    result = do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate verifying", spoil))
    assert old.read_text() == "a.csv" and (result["copied_files"], result["mismatches"]) == (1, 0)


def replacing_copy(cluster, scan_id, p, number, umask="000", name="d/b.csv"):
    """A copy, as Slurm job number, that puts scratch's name in the place of an older one: the folder of that one."""
    an_older_one(cluster, name)
    old = cluster.project / "from-scratch/.hpc-hub-replaced"
    before = set(old.iterdir()) if old.exists() else set()
    cluster.env["SLURM_JOB_ID"] = str(number)
    result = do(cluster, scan_id, p, "copy", lambda j: j.replace("set -u", f"set -u\numask {umask}", 1))
    assert (result["copied_files"], result["mismatches"]) == (2, 0)
    (new,) = set(old.iterdir()) - before
    assert (new / name).read_text() == "older" and (cluster.project / "from-scratch" / name).read_text() == name
    return new


def test_the_folder_of_replaced_files_is_for_you_alone(cluster):
    """Also an empty one, which stays: the next copy goes on beside it and takes nothing for a replaced file. The
    folder around them is as open as from-scratch."""
    dest = cluster.project / "from-scratch"
    dest.mkdir()
    dest.chmod(0o2775)
    scan_id, p, _ = tried(cluster, "a.csv", "d/b.csv")
    cluster.env["SLURM_JOB_ID"] = "1"
    do(cluster, scan_id, p, "copy", lambda j: j.replace("set -u", "set -u\numask 077", 1))
    old = dest / ".hpc-hub-replaced"
    (first,) = old.iterdir()
    assert not list(first.iterdir()) and copied(cluster) == {"a.csv", "d/b.csv"}
    second = replacing_copy(cluster, scan_id, p, 2)
    assert [oct(d.stat().st_mode)[-3:] for d in (old, first, second)] == ["775", "700", "700"]


def test_a_group_copies_into_one_folder(cluster):
    """Someone else's copy, who has only the group's rights on what the first one made."""
    scan_id, p, _ = tried(cluster, "a.csv", "d/b.csv")
    dest = cluster.project / "from-scratch"
    (dest / "d").mkdir(parents=True)
    for d in (dest, dest / "d"):
        d.chmod(0o2775)
    replacing_copy(cluster, scan_id, p, 1, "002")
    modes = {d: d.stat().st_mode & 0o7777 for d in [dest, *dest.rglob("*")] if d.is_dir()}
    try:
        for d, mode in sorted(modes.items(), reverse=True):  # what is inside first
            d.chmod(mode & 0o7077 | (mode & 0o070) << 3)
        cluster.env["SLURM_JOB_ID"] = "2"
        do(cluster, scan_id, p, "copy")
        assert len(list((dest / ".hpc-hub-replaced").iterdir())) == 2
        replacing_copy(cluster, scan_id, p, 3, "002")
    finally:
        for d, mode in sorted(modes.items()):
            d.chmod(mode)


def test_two_copies_in_the_same_second_keep_their_old_files_apart(cluster):
    scan_id, p, _ = tried(cluster, "a.csv", "d/b.csv")
    real = shutil.which("date")
    (cluster.bin / "date").write_text(f"""#!/bin/bash
[ "$*" != +%F-%H%M%S ] || {{ echo 2026-12-22-200000; exit 0; }}
exec {real} "$@"
""")
    (cluster.bin / "date").chmod(0o755)
    both = [replacing_copy(cluster, scan_id, p, n).name for n in (11, 12)]
    assert both == ["2026-12-22-200000-11", "2026-12-22-200000-12"]


def no_place(cluster, how):
    """No folder for replaced files can be made in from-scratch."""
    old = cluster.project / "from-scratch/.hpc-hub-replaced"
    if how == "a dangling link":
        old.symlink_to("nowhere/at/all")
    elif how == "not yours to write":
        old.mkdir()
        old.chmod(0o500)
    else:
        real = shutil.which("mkdir")
        (cluster.bin / "mkdir").write_text(f"""#!/bin/bash
case "$*" in *.hpc-hub-replaced*) echo "mkdir: No space left on device" >&2; exit 1;; esac
exec {real} "$@"
""")
        (cluster.bin / "mkdir").chmod(0o755)


@pytest.mark.parametrize("how", ["a dangling link", "not yours to write", "no room"])
def test_a_copy_that_replaces_nothing_needs_no_folder_for_it(cluster, how):
    scan_id, p, _ = tried(cluster, "a.csv", "d/b.csv")
    for name in ("a.csv", "d/b.csv"):  # there already
        put(cluster.project / "from-scratch" / name, name.encode(), 40)
        shutil.copystat(cluster.scratch / name, cluster.project / "from-scratch" / name)
    no_place(cluster, how)
    result = do(cluster, scan_id, p, "copy")
    assert (result["copied_files"], result["mismatches"]) == (2, 0)


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root may write anywhere")
def test_a_file_is_not_replaced_where_the_older_one_cannot_be_kept(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    old = an_older_one(cluster, "a.csv")
    no_place(cluster, "not yours to write")
    assert "The copy stopped. rsync said:" in failed_copy(cluster, scan_id, p, lambda: None)
    assert old.read_text() == "older"


def failed_copy(cluster, scan_id, p, before):
    with pytest.raises(AssertionError) as e:
        do(cluster, scan_id, p, "copy", before=before)
    assert (work(cluster, scan_id) / "copy.state").read_text().strip() == "failed"
    return str(e.value)


def test_the_from_scratch_folder_keeps_its_own_mode(cluster):
    cluster.scratch.chmod(0o777)
    dest = cluster.project / "from-scratch"
    dest.mkdir()
    os.chown(dest, -1, os.getgid())  # a Mac gives it the group of the folder above, and drops the 2 of one not yours
    dest.chmod(0o2750)
    scan_id, p, _ = tried(cluster, "#a.csv", "d/b.csv")
    do(cluster, scan_id, p, "copy")
    assert copied(cluster) == {"#a.csv", "d/b.csv"} and oct(dest.stat().st_mode)[-4:] == "2750"


def test_a_folder_that_closed_is_named_with_its_reason(cluster):
    scan_id, p, _ = tried(cluster, "a.csv", "d/b.csv", "d/c.csv")
    closed = cluster.scratch / "d"
    closed.chmod(0)
    if os.access(closed, os.X_OK):
        pytest.skip("root reads everything")
    try:
        dry = do(cluster, scan_id, p, "dry")
        result = do(cluster, scan_id, p, "copy")
    finally:
        closed.chmod(0o755)
    assert (dry["unread_count"], dry["gone_count"]) == (2, 0)
    assert dry["unread"][0] == {"path": "d/b.csv", "why": "Permission denied (13)"}
    assert (result["copied_files"], result["mismatches"], result["gone_count"]) == (1, 2, 0)
    assert result["failed"] == [{"path": str(closed / n), "why": "Permission denied (13)"} for n in ("b.csv", "c.csv")]
    assert do(cluster, scan_id, p, "copy")["copied_files"] == 3  # open again


@pytest.mark.parametrize("how", ["missing", "empty"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_a_scratch_that_is_not_there_is_no_finished_copy(cluster, how, when):
    scan_id, p, _ = tried(cluster, "a.csv", "d/b.csv")
    away = cluster.root / "away"
    empty = f" && mkdir {cluster.scratch}" if how == "empty" else ""
    move = f"mv {cluster.scratch} {away}{empty}"
    if when == "before":
        why = failed_copy(cluster, scan_id, p, lambda: cluster.run(move))
    else:  # nothing had arrived yet
        with pytest.raises(AssertionError) as e:
            do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate copying", f"\n{move}\nstate copying"))
        why = str(e.value)
    said = "None of the files" if how == "empty" else "can not be opened now" if when == "before" else "change_dir"
    assert said in why
    assert not (cluster.project / "from-scratch/BACKUP-NOTES.md").exists()


def test_files_that_went_are_counted_and_named(cluster):
    scan_id, p, _ = tried(cluster, "a.csv", "#b.csv", "c.csv", "d.csv")

    def two_go():
        for name in ("#b.csv", "c.csv"):
            (cluster.scratch / name).unlink()
    late = f"\npython3 -c 'import os; os.unlink(\"{cluster.scratch}/d.csv\")'\nstate verifying"
    result = do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate verifying", late), before=two_go)
    assert (sorted(result["gone"]), result["gone_count"]) == (["#b.csv", "c.csv"], 2)
    assert (result["copied_files"], result["mismatches"]) == (2, 0)  # d.csv went after it was copied
    assert do(cluster, scan_id, p, "dry")["gone_count"] == 3


def test_the_counts_are_of_all_files_not_of_the_list(cluster):
    names = [f"f{i:03}.csv" for i in range(620)]
    scan_id, p, _ = tried(cluster, "keep.csv", "gone0.csv", *names)
    now = time.time()
    for name in names:
        os.utime(cluster.scratch / name, (now, now))
    dry = do(cluster, scan_id, p, "dry")
    result = do(cluster, scan_id, p, "copy")
    assert (dry["busy_count"], len(dry["busy"]), result["busy_count"], len(result["busy"])) == (620, 500, 620, 500)
    assert result["copied_files"] == 2
    for name in names:
        (cluster.scratch / name).unlink()
    result = do(cluster, scan_id, p, "copy")
    assert (result["gone_count"], len(result["gone"]), result["busy_count"]) == (620, 500, 0)


def test_a_folder_where_scratch_has_a_file_is_told_and_the_rest_comes(cluster):
    put(cluster.project / "from-scratch/x.csv/mine", b"mine")
    scan_id, p, _ = tried(cluster, "x.csv", "y.csv")
    result = do(cluster, scan_id, p, "copy")
    named = [f["path"].rsplit("/", 1)[-1] for f in result["failed"]] + result["differ"]
    assert named == ["x.csv"] and result["copied_files"] == 1 and (cluster.project / "from-scratch/y.csv").exists()
    assert (cluster.project / "from-scratch/x.csv/mine").read_bytes() == b"mine"


def test_a_full_project_is_said(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    (cluster.bin / "rsync").write_text(
        "#!/bin/bash\necho 'rsync: [receiver] write failed on \"/p/a.csv\": No space left on device (28)' >&2\n"
        "for i in 1 2 3 4; do echo later line $i >&2; done\nexit 11\n")
    assert "No space left on device" in failed_copy(cluster, scan_id, p, lambda: None)


def test_the_time_limit_is_heard_while_the_copy_is_checked(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    d = work(cluster, scan_id)
    script = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                         total_bytes=p.bytes)
    slow = script.replace("run python3 -I listfilter.py check", "run sleep 60; run python3 -I listfilter.py check")
    assert slow != script
    (d / "copy.sbatch").write_text(slow)
    proc = subprocess.Popen(["bash", "copy.sbatch"], cwd=d, env=cluster.env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    assert wait_for(d / "copy.state", "verifying")
    time.sleep(0.5)
    proc.send_signal(signal.SIGUSR1)
    assert proc.wait(timeout=20) == 0 and (d / "copy.state").read_text().strip() == "resubmitted"


@pytest.mark.parametrize("found", ["", "{}", '{"copied_files": 1, "bytes": 5, "busy_count": 0, "gone_count": 0}'])
def test_a_result_that_can_not_be_read_is_never_called_done(cluster, found):
    scan_id, p, _ = tried(cluster, "a.csv")
    d = work(cluster, scan_id)
    script = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                         total_bytes=p.bytes)
    cut = script.replace("\nFIRST=", f"\nprintf %s '{found}' > result.json\nFIRST=")
    assert cut != script
    (d / "copy.sbatch").write_text(cut)
    res = subprocess.run(["bash", "copy.sbatch"], cwd=d, env=cluster.env, capture_output=True, text=True)
    assert (d / "copy.state").read_text().strip() == "failed" and "are in project" not in res.stdout
    assert (d / "copy.why").read_text() == "Could not check the copy."


def test_an_earlier_version_reads_the_new_lists(cluster):
    """The trial run is this version's, the copy an earlier app's: it calls the filter with three words and gives the
    list to rsync."""
    scan_id, _, _ = tried(cluster, "#a.csv", "d/b.csv")
    d, dest = work(cluster, scan_id), cluster.project / "from-scratch"
    res = cluster.run(f"cd {d} && python3 -I listfilter.py {cluster.scratch} {d} $(date +%s) && rsync -r -l -p -t "
                      f"--from0 --files-from=copy.list0 {cluster.scratch}/ {dest}/")
    assert res.returncode == 0, res.stderr
    assert copied(cluster) == {"#a.csv", "d/b.csv"}


@pytest.mark.parametrize("how", ["missing", "empty", "its disk"])
@pytest.mark.parametrize("when", ["a follow-up job", "before the check"])
def test_all_copied_and_then_scratch_was_emptied(cluster, how, when):
    scan_id, p, _ = tried(cluster, "a.csv", "d/#b.csv")
    empty = f" && mkdir {cluster.scratch}" if how == "empty" else ""
    what = cluster.scratch.parent if how == "its disk" else cluster.scratch
    move = f"mv {what} {cluster.root}/away{empty}"
    if when == "a follow-up job":
        assert do(cluster, scan_id, p, "copy")["scratch_empty"] is False
        result = do(cluster, scan_id, p, "copy", before=lambda: cluster.run(move))
    else:
        result = do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate verifying", f"\n{move}\nstate verifying"))
    assert (result["scratch_empty"], result["copied_files"], result["by_date_count"]) == (True, 2, 2)
    assert copied(cluster) == {"a.csv", "d/#b.csv"}
    notes = (cluster.project / "from-scratch/BACKUP-NOTES.md").read_text()
    assert "had been copied before" in notes and "size and date only: 2 files" in notes


def test_a_scratch_that_closes_before_the_check_is_named(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    close = f"chmod 0 {cluster.scratch}"
    if os.geteuid() == 0:
        pytest.skip("root reads everything")
    try:
        with pytest.raises(AssertionError) as e:
            do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate verifying", f"\n{close}\nstate verifying"))
    finally:
        cluster.scratch.chmod(0o755)
    assert "can not be opened now: Permission denied (13)" in str(e.value)


def test_a_check_that_breaks_off_says_what_rsync_said(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    real = (cluster.bin / "rsync").read_text().splitlines()[-1]
    (cluster.bin / "rsync").write_text(
        "#!/bin/bash\ncase \"$*\" in *--out-format*) echo 'rsync: it broke' >&2; echo more >&2; exit 12;; esac\n"
        + real + "\n")
    assert "Could not check the copy. rsync said: rsync: it broke" in failed_copy(cluster, scan_id, p, lambda: None)


def test_a_newer_link_in_project_is_kept_beside_the_file_that_replaces_it(cluster):
    """rsync's --update spares only newer files: a link there gives way to scratch's file, as in every version."""
    scan_id, p, _ = tried(cluster, "a.csv")
    dest = cluster.project / "from-scratch"
    dest.mkdir(exist_ok=True)
    put(cluster.root / "elsewhere.csv", b"mine")
    (dest / "a.csv").symlink_to(cluster.root / "elsewhere.csv")
    assert do(cluster, scan_id, p, "copy")["mismatches"] == 0
    [kept] = (dest / ".hpc-hub-replaced").rglob("a.csv")
    assert os.readlink(kept) == str(cluster.root / "elsewhere.csv")
    assert (cluster.root / "elsewhere.csv").read_bytes() == b"mine" and (dest / "a.csv").read_bytes() == b"a.csv"


def test_the_trial_run_counts_links_that_give_way(cluster):
    old = time.time() - 50 * 86400
    names = ("over_link.csv", "older.csv", "new.csv", "same.csv")
    for name in names:
        put(cluster.scratch / name, name.encode(), 40)
    dest = cluster.project / "from-scratch"
    dest.mkdir()
    (dest / "over_link.csv").symlink_to("mine")
    put(dest / "older.csv", b"old", 50)
    shutil.copy2(cluster.scratch / "same.csv", dest / "same.csv")
    for name, there in (("link1.csv", "file"), ("link2.csv", "link"), ("link3.csv", "")):
        os.symlink("to", cluster.scratch / name)
        os.utime(cluster.scratch / name, (old, old), follow_symlinks=False)
        if there == "file":
            put(dest / name, b"file", 50)
        elif there == "link":
            (dest / name).symlink_to("another")
    scan_id, summary = run_scan(cluster)
    p = make_plan(cluster, summary)
    dry = do(cluster, scan_id, p, "dry")
    result = do(cluster, scan_id, p, "copy")
    kept = {f.name for f in (dest / ".hpc-hub-replaced").rglob("*") if f.is_symlink() or f.is_file()}
    assert kept == {"over_link.csv", "older.csv", "link1.csv", "link2.csv"} and result["mismatches"] == 0
    assert (dry["new"], dry["will_replace"]) == (1, len(kept))


@pytest.mark.parametrize("all_go", [True, False])
def test_a_file_that_waited_in_a_job_that_ran_out_of_time_and_then_went_is_named(cluster, all_go):
    scan_id, p, _ = tried(cluster, "a.csv", "b.csv")
    assert do(cluster, scan_id, p, "copy")["copied_files"] == 2
    put(cluster.scratch / "b.csv", b"a newer text of b")
    out_of_time = "\nstate copying\nexit 1"
    with pytest.raises(AssertionError):
        do(cluster, scan_id, p, "copy", lambda j: j.replace("\nstate copying", out_of_time))
    for name in ("a.csv", "b.csv") if all_go else ("b.csv",):
        (cluster.scratch / name).unlink()
    for _ in range(2):  # each later job says it too
        if all_go:
            assert "Files that are not in project: 1." in failed_copy(cluster, scan_id, p, lambda: None)
        else:
            result = do(cluster, scan_id, p, "copy")
            assert (result["gone"], result["copied_files"]) == (["b.csv"], 1)
    notes = (cluster.project / "from-scratch/BACKUP-NOTES.md").read_text()
    assert ("Not copied: 1 file" in notes) == (not all_go) and "had been copied before" not in notes


def test_a_big_backup_says_how_many_files_were_not_compared_with_scratch(cluster):
    scan_id, p, _ = tried(cluster, "a.csv", "b.csv")
    p.bytes = copy.CHECKSUM_UP_TO + 1
    gone = f"\npython3 -c 'import os; os.unlink(\"{cluster.scratch}/b.csv\")'\nstate verifying"
    script = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                         total_bytes=p.bytes).replace("\nstate verifying", gone)
    cluster.run(copy.start_command(scan_id, "copy", script))
    result = json.loads((work(cluster, scan_id) / "result.json").read_text())
    assert (result["verified"], result["by_date_count"]) == ("quick", 1)
    assert "Newer here or no longer in scratch at the check: 1" in (
        cluster.project / "from-scratch/BACKUP-NOTES.md").read_text()


@pytest.mark.parametrize("missing, said", [
    ("none", "All 3 files are in project."), ("some", "Copied 1 of 3 files."), ("all", "The copy did not finish.")])
def test_the_jobs_own_words_say_done_only_when_every_file_is_in_project(cluster, missing, said):
    """Its output is what the Jobs page shows of it. Slurm calls the job completed either way."""
    (cluster.bin / "sbatch").write_text('#!/bin/bash\nbash "${@: -1}" > job.out 2>&1\necho 4242\n')
    scan_id, p, _ = tried(cluster, "a.csv", "b.csv", "c.csv")
    if missing == "some":
        put(cluster.scratch / "b.csv", b"being written")  # waits
        (cluster.scratch / "c.csv").unlink()
    elif missing == "all":
        for name in ("a.csv", "b.csv", "c.csv"):
            (cluster.scratch / name).unlink()
    j = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(), total_bytes=p.bytes)
    cluster.run(copy.start_command(scan_id, "copy", j))
    d, notes = work(cluster, scan_id), cluster.project / "from-scratch/BACKUP-NOTES.md"
    out = (d / "job.out").read_text()
    assert said in out and ("before you delete anything in scratch" in out) == (missing != "none")
    if missing == "all":
        assert "Files that are not in project: 3. Names: a.csv, b.csv, c.csv." in out and not notes.exists()
        assert "copying again cannot bring them back" in out and "Copy again before" not in out
    else:
        assert (said in notes.read_text()) == (missing == "some")
    progress = copy.parse_progress(cluster.run(copy.progress_command(scan_id)).stdout)
    assert (progress.state == "failed") == (missing == "all") and progress.detail != "Done"
    assert progress.again == (missing != "all")


def last(cluster):
    res = cluster.run(copy.last_command())
    assert res.returncode == 0, res.stderr
    return copy.parse_last(res.stdout)


def test_the_last_copy_is_told_whatever_ran_after_it(cluster):
    assert last(cluster) == {}
    scan_id, p, _ = tried(cluster, "a.csv", "b.csv")
    assert last(cluster) == {}  # a trial run is no copy
    start = int(time.time())
    result = do(cluster, scan_id, p, "copy")
    got = last(cluster)
    assert (got["copy_id"], got["progress"]["state"], got["result"]) == (scan_id, "done", result | {
        k: v for k, v in got["result"].items() if k not in result})
    assert start <= got["ended"] <= time.time() and (got["horizon"], got["everything"]) == (14, False)
    do(cluster, scan_id, p, "dry")  # takes result.json away
    other, _ = run_scan(cluster)
    cluster.run(scan.cancel_command(other))
    assert last(cluster) == got


def test_the_last_copy_is_told_when_it_failed(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    do(cluster, scan_id, p, "copy")
    (cluster.scratch / "a.csv").unlink()
    (cluster.project / "from-scratch/a.csv").unlink()
    assert "Names: a.csv." in failed_copy(cluster, scan_id, p, lambda: None)
    do_dry = pytest.raises(AssertionError, do, cluster, scan_id, p, "dry")  # fails for the same reason
    assert "a.csv" in str(do_dry.value)
    got = last(cluster)
    assert (got["copy_id"], got["progress"]["state"], got["progress"]["again"]) == (scan_id, "failed", False)
    assert "Names: a.csv." in got["progress"]["detail"] and got["result"]["verified"] == ""


def test_the_last_copy_of_an_earlier_version_is_its_result(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    do(cluster, scan_id, p, "copy", lambda script: script.replace("last-copy", "other"))
    beside = work(cluster, scan_id).parent / "last-copy"
    beside.unlink()
    got = last(cluster)
    assert (got["copy_id"], got["progress"]["state"], got["result"]["copied_files"]) == (scan_id, "done", 1)
    assert abs(got["started"] - time.time()) < 600 and got["horizon"] == 14
    beside.write_text("cut off")  # a full disk
    with pytest.raises(RuntimeError, match="can not be read"):  # never the copy before, nor none
        last(cluster)


def shown(cluster):
    got = last(cluster)
    return got["copy_id"], "running" if got["running"] else got["progress"]["state"]


def sent_before(d, seconds=100):
    for name, at in (("dry", seconds + 5), ("copy", seconds)):
        os.utime(d / f"{name}.job_id", (time.time() - at,) * 2)


@pytest.mark.parametrize("squeue, seconds, state, gone", [
    ("", 100, "copying", True), ("", 5, "copying", False), ("echo RUNNING", 100, "copying", False),
    ("echo COMPLETING", 100, "copying", False), ("", 100, "verifying", True), ("", 100, "done", False),
    ("echo 'slurm_load_jobs error: Invalid job id specified' >&2; exit 1", 100, "copying", True),
    ("echo 'slurm_load_jobs error: Invalid job id specified' >&2; exit 1", 5, "copying", False),
    ("echo 'Unable to contact slurm controller' >&2; exit 1", 100, "copying", False),
    ("echo 'Invalid account or partition' >&2; exit 1", 100, "copying", False), ("exit 1", 100, "copying", False)])
def test_a_copys_job_is_gone_only_when_slurm_says_so(cluster, squeue, seconds, state, gone):
    d = cluster.home / ".hpc-hub/backup" / (scan_id := scan.new_id())
    d.mkdir(parents=True)
    for name, text in (("dry.job_id", "1"), ("copy.job_id", "2"), ("copy.state", state)):
        (d / name).write_text(text + "\n")
    sent_before(d, seconds)
    (cluster.bin / "squeue").write_text(f"#!/bin/bash\n{squeue}\n")
    out = cluster.run(copy.progress_command(scan_id, ask=True)).stdout
    assert copy.is_gone(out) == gone and copy.parse_progress(out).state == state
    assert not copy.is_gone(cluster.run(copy.progress_command(scan_id)).stdout)
    os.utime(d / "dry.job_id")  # a trial run came after it: that one is not the copy
    assert not copy.is_gone(cluster.run(copy.progress_command(scan_id, ask=True)).stdout)


QUEUE = "#!/bin/bash\necho 4243\n"  # it takes the job, which waits


@pytest.mark.parametrize("what, state", [
    ("queued", "running"), ("queue unknown", "running"), ("killed", "failed"), ("stopped", "cancelled"),
    ("ended by TERM", "cancelled"), ("fails, home full", "failed"), ("done, home full", "done"), ("refused", "failed"),
    ("earlier version, queued", "running"), ("earlier version, killed", "failed"), ("earlier version, fails", "failed"),
    ("earlier version, done", "done")])
def test_a_newer_copy_is_never_shown_as_the_one_before_it(cluster, what, state):
    """The older one is done, and the newer one has files that aren't in project."""
    first, p, _ = tried(cluster, "a.csv")
    do(cluster, first, p, "copy")
    assert shown(cluster) == (first, "done")
    scan_id, p, _ = tried(cluster, "a.csv", "new.csv")
    assert shown(cluster) == (first, "done")
    script = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                         total_bytes=p.bytes)
    d = work(cluster, scan_id)
    if "queue" in what or what == "stopped":
        (cluster.bin / "sbatch").write_text(QUEUE)
        (cluster.bin / "squeue").write_text("#!/bin/bash\necho PENDING\n" if what != "queue unknown" else
                                            "#!/bin/bash\necho no answer >&2\nexit 1\n")
    elif what == "refused":
        (cluster.bin / "sbatch").write_text("#!/bin/bash\necho no such queue >&2\nexit 1\n")
    at = "\nstate copying"
    add = {"killed": "\nkill -9 $$", "ended by TERM": "\nkill -TERM $$; sleep 1", "fails": '\nfail "no space"'}
    for word, then in add.items():
        if word in what:
            script = script.replace(at, at + then, 1)
    if "home full" in what:  # nothing new can be written beside the scans once the job runs
        script = script.replace("> ../last-copy.$$", "> /nowhere/x")
    if what.startswith("earlier version"):
        script = script.replace("last-copy", "other")
        write = f"cd {d} && echo copying > copy.state && sbatch --parsable copy.sbatch | tee copy.job_id"
        (d / "result.json").unlink(missing_ok=True)
        (d / "copy.sbatch").write_text(script)
        time.sleep(0.02)
        cluster.run(write)
    else:
        cluster.run(copy.start_command(scan_id, "copy", script))
    if what == "stopped":
        cluster.run(copy.cancel_command(scan_id))
    if "killed" in what:  # just sent: Slurm may not list it yet
        assert shown(cluster) == (scan_id, "running")
        sent_before(d)
    assert shown(cluster) == (scan_id, state)
    assert last(cluster)["horizon"] == 14
    assert ("did not take the job" in last(cluster)["progress"]["detail"]) == (what == "refused")
    if state == "running":  # nor does a trial run that comes while it runs
        cluster.run(copy.start_command(scan_id, "dry", "true"))
        assert shown(cluster) == (scan_id, state)
        return
    if not what.startswith("earlier") and "home full" not in what:  # and a trial run takes nothing of it away
        (cluster.bin / "sbatch").write_text(SBATCH)
        do(cluster, scan_id, p, "dry")
        assert shown(cluster) == (scan_id, state)


@pytest.mark.parametrize("mode, end", [("copy", "done"), ("copy", "failed"), ("dry", "tried")])
def test_what_ends_as_it_is_stopped_stays_what_it_is(cluster, mode, end):
    """Stop wrote over a copy that was done that it was stopped."""
    scan_id, p, _ = tried(cluster, "a.csv")
    d = work(cluster, scan_id)
    script = copy.script(mode, scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                         total_bytes=p.bytes)
    if end == "failed":
        script = script.replace("\nstate copying", '\nfail "no space"', 1)
    (cluster.bin / "sbatch").write_text(QUEUE)
    cluster.run(copy.start_command(scan_id, mode, script, plan.rules_json(p)))
    (cluster.bin / "scancel").write_text(f"#!/bin/bash\ncd {d} && bash {mode}.sbatch > /dev/null 2>&1\n")
    cluster.run(copy.cancel_command(scan_id))
    assert (d / "copy.state").read_text() == end + "\n"
    if mode == "copy":
        assert shown(cluster) == (scan_id, end)


def test_a_stop_after_the_check_of_a_copy_leaves_it_done(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    script = copy.script("copy", scan_id, str(cluster.scratch), p.dest, "", p.hash, ComputeProfile(),
                         total_bytes=p.bytes)
    for at in ("\nCOPIED=", "\nkeep done", "\nstate done"):
        assert script.count(at) == 1
        cluster.run(copy.start_command(scan_id, "copy", script.replace(at, "\nkill -TERM $$" + at)))
        assert (work(cluster, scan_id) / "copy.state").read_text() == "done\n"
        assert shown(cluster) == (scan_id, "done")


def test_a_copy_is_not_started_when_nothing_can_be_kept_of_it(cluster):
    scan_id, p, _ = tried(cluster, "a.csv")
    (work(cluster, scan_id).parent / "last-copy").mkdir()
    (work(cluster, scan_id).parent / "last-copy" / "x").write_text("")
    beside = work(cluster, scan_id).parent
    beside.chmod(0o555)
    try:
        if os.access(beside, os.W_OK):
            pytest.skip("root may write anywhere")
        res = cluster.run(copy.start_command(scan_id, "copy", "true"))
    finally:
        beside.chmod(0o755)
    assert res.returncode and not (work(cluster, scan_id) / "copy.job_id").exists()


def test_of_two_copies_at_once_the_one_that_started_last_counts(cluster):
    first, p, _ = tried(cluster, "a.csv")
    second, q, _ = tried(cluster, "a.csv", "b.csv")
    (cluster.bin / "sbatch").write_text(QUEUE)
    (cluster.bin / "squeue").write_text("#!/bin/bash\necho RUNNING\n")
    for scan_id, plan_ in ((first, p), (second, q)):
        cluster.run(copy.start_command(scan_id, "copy", copy.script(
            "copy", scan_id, str(cluster.scratch), plan_.dest, "", plan_.hash, ComputeProfile(), total_bytes=1)))
    cluster.run(f"cd {work(cluster, first)} && bash copy.sbatch")
    assert (work(cluster, first) / "copy.state").read_text() == "done\n" and shown(cluster) == (second, "running")
    cluster.run(f"cd {work(cluster, second)} && bash copy.sbatch")
    assert shown(cluster) == (second, "done") and last(cluster)["result"]["copied_files"] == 2


@pytest.mark.gnu
@pytest.mark.parametrize("squeue, files, state, gone", [
    ("", {"job_id": "7"}, "scanning", True), ("echo 17; echo 70", {"job_id": "7;main"}, "thinking", True),
    ("", {"job_id": "7"}, "", True), ("", {"job_id": "7"}, "starting", True), ("", {"job_id": "7"}, "done", False),
    ("", {"job_id": "7"}, "cancelled", False), ("echo 7", {"job_id": "7"}, "scanning", False),
    *((f"echo 6 RUNNING; echo 7 {of}", {"job_id": "7"}, "scanning", of in scan.ENDED) for of in (
        *scan.ENDED, "PENDING", "RUNNING", "SUSPENDED", "COMPLETING", "CONFIGURING", "STOPPED", "REQUEUE_HOLD",
        "REQUEUED", "SPECIAL_EXIT", "STAGE_OUT", "SIGNALING", "RESIZING", "NEW_IN_SOME_VERSION")),
    ("echo 6; echo 7; echo 8", {"job_id": "7;main"}, "scanning", False),
    ("echo 'Unable to contact slurm controller' >&2; exit 1", {"job_id": "7"}, "scanning", False),
    ("exit 1", {"job_id": "7"}, "scanning", False), ("", {}, "scanning", False),
    ("", {"pid": "n0007.cluster 812 a-9"}, "scanning", True), ("echo 41", {"pid": "n0007 812 a-9"}, "scanning", False),
    ("exit 1", {"pid": "n0007 812 a-9"}, "scanning", False)])
def test_a_scans_job_is_gone_only_when_slurm_says_so(cluster, squeue, files, state, gone):
    d = cluster.home / ".hpc-hub/backup" / scan.new_id()
    d.mkdir(parents=True)
    for name, text in {"meta.json": "{}", "scan.sbatch": "", "state": state, **files}.items():
        (d / name).write_text(text + "\n")
    (cluster.bin / "squeue").write_text(f"#!/bin/bash\necho \"$*\" >> {cluster.root}/asked\n{squeue}\n")
    [row] = scan.parse_list(cluster.run(scan.list_command(ask=True)).stdout)
    assert row["gone"] is gone and row["state"] == (state or "starting")
    asked = (cluster.root / "asked").read_text() if (cluster.root / "asked").exists() else ""
    assert bool(asked) == (bool(files) and state not in ("done", "cancelled"))
    assert not asked or ("-t all -o %A %T" in asked if "job_id" in files else "-w n0007 " in asked)
    [row] = scan.parse_list(cluster.run(scan.list_command()).stdout)
    assert not row["gone"]
    assert not asked or asked == (cluster.root / "asked").read_text()  # not asked for: Slurm is left alone
