"""The backup agent's methods end to end on the stand-in cluster (tests/backup/conftest.py): the local bash runs
the scan, the trial run and the copy as the cluster would."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import backup, backup_copy, backup_plan, backup_reminders
from hpc_hub.backup import policy
from hpc_hub.compute.usage.storage import Storage
from hpc_hub.core import config
from hpc_hub.core.config import ComputeProfile
from hpc_hub.files.remote_fs import Place
from tests.backup.conftest import Cluster, make_tree, put, snapshot


class FakeHub:
    def __init__(self, s):
        self.s = s

    def connected(self, cluster):
        if cluster != "wulver":
            raise RuntimeError(f"Connect to {cluster} first")
        return self.s

    session = connected

    @property
    def sessions(self):
        return {"wulver": self.s}


@pytest.fixture
def env(tmp_path, monkeypatch):
    c = Cluster(tmp_path)
    make_tree(c)
    cfg = next(x for x in config.default_clusters() if x.id == "wulver")
    monkeypatch.setattr(hub_module, "_hub",
                        FakeHub(SimpleNamespace(ssh=c, cfg=cfg, allocation=None, connected=True)))
    rows = [Storage("mygroup project", 10, 100, 2, {"jdoe": 2.0, "other": 8.0}),
            Storage("mygroup scratch", 1, 100, 1, files=19), Storage("Home", 1, 50, 1)]
    monkeypatch.setattr(backup.quotas, "storage", lambda ssh, account: (rows, ""))
    places = [Place("Home", str(c.home)), Place("Project", str(c.project)), Place("Scratch", str(c.scratch))]
    monkeypatch.setattr(backup, "remote_fs", SimpleNamespace(places=lambda ssh: places, storage=lambda p: p))
    monkeypatch.setattr(backup_plan, "_plans", {})
    monkeypatch.setattr(backup, "_summaries", {})
    for kept in ("_weekly", "_asked", "_gone"):
        monkeypatch.setattr(backup, kept, {})
    return c


def test_scan_plan_try_and_copy(env):
    before = snapshot(env.scratch)
    pol = backup.get_policy("wulver")
    assert pol["purge"]["days"] == 30 and pol["scratch"] == str(env.scratch)
    assert [d["label"] for d in pol["destinations"]] == ["Home", "Project"]
    assert [d["kind"] for d in pol["destinations"]] == ["home", "project"]  # what the app compares
    assert pol["destinations"][1]["free_gb"] == 90.0 and pol["destinations"][1]["shared_with"] == 2

    started = backup.start_scan("wulver", horizon_days=14)
    assert started["job_id"] == "4242"
    listed = backup.scans("wulver")
    assert listed[0]["id"] == started["id"] and listed[0]["state"] == "done" and listed[0]["detail"] == "Done"
    s = backup.summary("wulver", started["id"])
    assert s["at_risk_files"] == 18 and s["destinations"]
    alerts = backup_reminders.alerts()
    assert alerts[0]["cluster"] == "wulver" and alerts[0]["title"].startswith("Scratch on Wulver")
    assert "—" not in alerts[0]["text"] and "–" not in alerts[0]["text"]

    with pytest.raises(RuntimeError, match="Make the plan first"):
        backup_copy.dry_run("wulver", started["id"])
    p = backup_plan.make_plan("wulver", started["id"])
    assert p["dest"] == f"{env.project}/from-scratch" and not p["exact"] and p["space"]["fits"]
    with pytest.raises(RuntimeError, match="Try it first"):
        backup_copy.start("wulver", started["id"], confirm=p["hash"])
    with pytest.raises(ValueError):
        backup_plan.make_plan("wulver", started["id"], dest=str(env.scratch / "from-scratch"))

    backup_copy.dry_run("wulver", started["id"])
    p = backup_plan.make_plan("wulver", started["id"])
    assert p["exact"] and p["will_replace"] == 0
    with pytest.raises(RuntimeError, match="plan changed"):
        backup_copy.start("wulver", started["id"], confirm="0" * 16)

    out = backup_copy.start("wulver", started["id"], confirm=p["hash"])
    prog = backup_copy.progress("wulver", out["copy_id"])
    assert prog["state"] == "done" and prog["files_done"] == prog["files_total"] == p["files"]
    res = backup_copy.result("wulver", out["copy_id"])
    assert res["copied_files"] == p["files"] and res["mismatches"] == 0 and res["verified"] == "checksum"
    assert (env.project / "from-scratch/runs/sweep/results/table.csv").exists()
    assert snapshot(env.scratch) == before
    end = backup_copy.last_copy("wulver")
    assert (end["copy_id"], end["result"]) == (started["id"], res)

    # of the three files that the plan left out by itself, the two older checkpoints are told, and only they: the
    # third one can be installed again, and the others are in project
    assert p["files"] == 15
    [a] = backup_reminders.alerts()
    assert (a["kind"], a["files"], a["bytes"]) == ("at_risk", 2, 600) and a["text"].startswith("2 files")


def test_a_copy_whose_job_was_killed_ends_without_a_word(env, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(backup_copy, "clock", lambda: now[0])
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    backup_plan.make_plan("wulver", scan_id)
    backup_copy.dry_run("wulver", scan_id)
    p = backup_plan.make_plan("wulver", scan_id)
    real = backup_copy._job
    monkeypatch.setattr(backup_copy, "_job", lambda *a: real(*a).replace(
        "\nstate copying", "\nstate copying\nkill -9 $$"))
    backup_copy.start("wulver", scan_id, confirm=p["hash"])

    def look(later, squeue="", state="copying"):
        """The page looks again after so many seconds, while Slurm answers so."""
        now[0] += later
        (env.bin / "squeue").write_text(f"#!/bin/bash\n{squeue}\n")
        got = backup_copy.progress("wulver", scan_id)
        assert got["state"] == state, (now[0], got)
        return got

    look(0), look(100)  # just sent: Slurm may not list it yet
    d = env.home / ".hpc-hub/backup" / scan_id
    for name, at in (("dry", 200), ("copy", 100)):
        os.utime(d / f"{name}.job_id", (time.time() - at,) * 2)
    look(20), look(50)
    look(11, "echo 'Unable to contact slurm controller' >&2; exit 1")  # no answer: it counts from the start again
    look(11), look(50)
    look(11, "echo RUNNING")
    look(11), look(30), look(29)
    got = look(1, state="failed")
    assert "did not say how it ended" in got["detail"] and got["again"]
    assert backup_copy.last_copy("wulver")["progress"] == got  # and the first page says the same
    (d / "copy.state").write_text("done\n")  # its end is seen after all
    look(1, state="done")
    monkeypatch.setattr(backup_copy, "_job", real)
    (env.bin / "sbatch").write_text("#!/bin/bash\necho 4243\n")
    backup_copy.start("wulver", scan_id, confirm=p["hash"])  # another one is not taken for the dead one
    look(1)


def test_your_choices_are_kept_for_later_scans(env):
    sid = backup.start_scan("wulver")["id"]
    p = backup_plan.make_plan("wulver", sid, changes=[{"path": "runs/sweep", "class": "code", "keep": False},
                                                 {"path": "bad"}])
    assert next(i for i in p["left_out"] if i["folder"] == "runs/sweep" and i["kind"] == "code")["by"] == "you"
    saved = json.loads((env.home / ".hpc-hub/backup/choices.json").read_text())
    assert saved == [{"path": "runs/sweep", "class": "code", "keep": False}]
    again = backup_plan.make_plan("wulver", sid)
    assert again["hash"] == p["hash"]


def test_reminders_are_a_scheduled_job(env):
    assert backup_reminders.reminders("wulver")["enabled"] is False
    got = backup_reminders.set_reminders("wulver", True, days=[1], time="03:00")
    assert got["enabled"] and got["days"] == [1]
    run = next((env.home / ".hpc-hub").rglob("backup-check/run.sbatch"))
    assert "summarize.py" in run.read_text()


def test_cancel_and_not_connected(env):
    sid = backup.start_scan("wulver")["id"]
    backup_copy.cancel("wulver", sid)
    assert backup.scans("wulver")[0]["state"] == "done"  # it ended just before
    (env.home / ".hpc-hub/backup" / sid / "state").write_text("scanning\n")
    backup_copy.cancel("wulver", sid)
    assert backup.scans("wulver")[0]["state"] == "cancelled"
    with pytest.raises(RuntimeError, match="Connect"):
        backup.get_policy("yale")
    with pytest.raises(RuntimeError, match="Connect"):
        backup_copy.dry_run("yale", sid)
    with pytest.raises(ValueError):
        backup.summary("wulver", "../../x")


class NodeSsh:
    def __init__(self, left):
        self.left, self.on_node = left, []

    def run(self, command, timeout=60, fast=None):
        return subprocess.CompletedProcess(command, 0, self.left, "")

    def once_on_host(self, node, command, timeout=30):
        self.on_node.append((node, command))
        return subprocess.CompletedProcess(command, 0, "99\n", "")


@pytest.mark.parametrize("left,node", [("1-02:00:00", "n1"), ("1:31:00", "n1"), ("45:00", ""), ("", ""),
                                       ("UNLIMITED", "n1")])
def test_a_scan_needs_a_node_with_time_for_all_of_it(left, node):
    s = SimpleNamespace(ssh=NodeSsh(left), allocation=SimpleNamespace(job_id="7", node="n1"))
    assert backup._node_with_time(s) == node


@pytest.mark.parametrize("node,job,ends", [
    ((0, ""), None, "7"), (None, (0, ""), "99"), ((1, "no space"), (0, ""), "99"), ("timeout", None, "may be running"),
    ((255, "connection to the node broke: x"), None, "may be running"), (None, "timeout", "may be running"),
    (None, (255, "connection to the cluster broke: x"), "may be running"), (None, (1, "sbatch: no"), "sbatch: no")])
def test_a_scan_is_started_once(monkeypatch, node, job, ends):
    """node and job: what the start on the job's node and the one as a job of its own say; None: not asked, or for the
    node: it never ran there."""
    asked = []

    def says(where, what):
        asked.append(where)
        if what == "timeout":
            raise subprocess.TimeoutExpired("x", 60)
        return what and subprocess.CompletedProcess("x", what[0], "99\n", what[1])
    ssh = SimpleNamespace(once_on_host=lambda n, c, timeout: says("node", node),
                          run=lambda c, timeout: says("job", job))
    s = SimpleNamespace(ssh=ssh, allocation=SimpleNamespace(job_id="7", node="n1"),
                        cfg=SimpleNamespace(id="wulver", profile=ComputeProfile()))
    monkeypatch.setattr(backup, "hub", lambda: SimpleNamespace(connected=lambda cluster: s))
    monkeypatch.setattr(backup, "_node_with_time", lambda s: "n1")
    pol = {"scratch": "/s", "files_in_scratch": 0}
    monkeypatch.setattr(backup, "_scratch_policy", lambda c: (pol, policy.Purge(30)))
    if ends in ("7", "99"):
        assert backup.start_scan("wulver")["job_id"] == ends
    else:
        with pytest.raises(RuntimeError, match=ends):
            backup.start_scan("wulver")
    assert asked == ["node"] + (["job"] if job else [])


def test_no_job_means_no_node():
    assert backup._node_with_time(SimpleNamespace(ssh=NodeSsh("1:00:00"), allocation=None)) == ""



# your choices, when their file can't be read, are kept as a copy before the next save writes over them (2026-12-07:
# a half-written file was read as empty and the next save wrote only the new choice: the rest was lost)

def _said(env):
    lines = []
    hub_module._hub.s._log = lines.append
    return lines


def test_choices_that_cant_be_read_are_kept_before_a_save(env):
    lines = _said(env)
    sid = backup.start_scan("wulver")["id"]
    choices = env.home / ".hpc-hub/backup/choices.json"
    half = '[{"path": "runs/old", "class": "", "keep": true}, {"path": "runs/sw'
    choices.write_text(half)
    backup_plan.make_plan("wulver", sid, changes=[{"path": "runs/sweep", "class": "code", "keep": False}])
    kept = env.home / ".hpc-hub/backup/choices.json.bad"
    assert kept.read_text() == half
    assert json.loads(choices.read_text()) == [{"path": "runs/sweep", "class": "code", "keep": False}]
    assert f"Couldn't read your backup choices on Wulver (NJIT); kept a copy at {kept}." in lines


def test_choices_that_stay_unreadable_are_copied_once(env):
    lines = _said(env)
    folder = env.home / ".hpc-hub/backup"
    folder.mkdir(parents=True)
    (folder / "choices.json").write_text("[{")
    for _ in range(3):
        assert backup_plan._choices("wulver") == []
    assert sorted(p.name for p in folder.iterdir()) == ["choices.json", "choices.json.bad"]
    assert all(x.endswith(f"kept a copy at {folder / 'choices.json.bad'}.") for x in lines if "kept" in x)
    (folder / "choices.json").write_text("[{]")  # broken another way: a copy of its own
    backup_plan._choices("wulver")
    assert (folder / "choices.json.bad").read_text() == "[{"
    assert (folder / "choices.json.bad2").read_text() == "[{]"


def test_choices_that_cant_be_copied_stop_the_plan_and_stay(env, monkeypatch):
    folder = env.home / ".hpc-hub/backup"
    folder.mkdir(parents=True)
    (folder / "choices.json").write_text("[{")

    def full(ssh, path):
        raise backup_plan.remote_fs.FsError("Disk quota exceeded")
    monkeypatch.setattr(backup_plan.remote_fs, "keep_bad_copy", full)
    with pytest.raises(RuntimeError, match="or keep a copy of them, so they are left as they are: Disk quota"):
        backup_plan._choices("wulver")
    assert (folder / "choices.json").read_text() == "[{"


def test_choices_are_saved_to_a_new_file_that_takes_the_old_ones_place(env):
    """2026-12-07: printf > file emptied the file first, so a save cut off left it half-written."""
    folder = env.home / ".hpc-hub/backup"
    folder.mkdir(parents=True)
    choices = folder / "choices.json"
    choices.write_text('[{"path": "runs/old", "class": "", "keep": true}]')
    before = choices.stat().st_ino
    backup_plan._save_choices("wulver", [{"path": "runs/sweep", "class": "code", "keep": False}])
    assert choices.stat().st_ino != before  # written whole elsewhere, then moved in: never half
    assert json.loads(choices.read_text()) == [{"path": "runs/sweep", "class": "code", "keep": False}]
    assert sorted(p.name for p in folder.iterdir()) == ["choices.json"]  # no leftover


@pytest.mark.parametrize("text", ["[]", "null", '"done"', "{not json", '{"purge": [30]}', '{"purge": "30 days"}'])
def test_a_summary_of_another_shape_says_so_in_words(monkeypatch, text):
    """summary.json comes from the cluster (a job that was cut off, an older or newer HPC Hub, a hand edit);
    one the app can't read is said in words, never a Python error."""
    monkeypatch.setattr(backup, "_fetch", lambda cluster, scan_id, name: text)
    monkeypatch.setattr(backup, "scans", lambda cluster, limit=10: [{"id": "s1", "policy": {"purge": {"days": 30}}}])
    monkeypatch.setattr(backup, "_summaries", {})
    with pytest.raises(RuntimeError) as e:
        backup._summary("wulver", "s1")
    assert type(e.value) is RuntimeError and "summary" in str(e.value).lower()


@pytest.mark.parametrize("pol", [{"purge": [1]}, {"purge": None, "destinations": "x"}, "policy"])
def test_a_summary_with_a_saved_policy_of_another_shape_still_reads(monkeypatch, pol):
    monkeypatch.setattr(backup, "_fetch", lambda cluster, scan_id, name: '{"id": "s1", "files": 3}')
    monkeypatch.setattr(backup, "scans", lambda cluster, limit=10: [{"id": "s1", "policy": pol}])
    monkeypatch.setattr(backup, "_policy", lambda cluster: {"purge": {"days": 30}, "destinations": []})
    monkeypatch.setattr(backup, "_summaries", {})
    got = backup._summary("wulver", "s1")
    assert got["files"] == 3 and isinstance(got["purge"], dict) and isinstance(got["destinations"], list)


# -- a scan that did not see all of scratch ----------------------------------------------------------------------------

FIND = """#!/bin/bash
case "$*" in *-printf*) %s;; esac
PATH=${PATH#*:}; exec find "$@"
"""
SOME = "PATH=${PATH#*:} find \"$@\" | head -c 700"  # the first files, the last of them cut off
ENDS = {  # how the search ends: what stands in the place of find, or of timeout
    "killed": ("find", f"{SOME}; kill -9 $$"),
    "out of time": ("timeout", "PATH=${PATH#*:}; shift; \"$@\" | head -c 700; exit 124"),
    "no timeout": ("timeout", "exit 127"),
    "breaks off": ("find", f"{SOME}; echo 'find: memory exhausted' >&2; exit 1"),
    "scratch closed": ("find", "echo \"find: '${2%/}': Stale file handle\" >&2; exit 1"),
}


def stand_in(env, how):
    name, does = ENDS[how]
    (env.bin / name).write_text(FIND % does if name == "find" else f"#!/bin/bash\n{does}\n")
    (env.bin / name).chmod(0o755)


def copied_now(env, scan_id, scope="at_risk", horizon=None):
    """Plan, trial run and copy: (the plan, the result, what the job said, the notes in project)."""
    (env.bin / "sbatch").write_text('#!/bin/bash\nbash "${@: -1}" > job.out 2>&1\necho 4242\n')
    backup_plan.make_plan("wulver", scan_id, scope=scope, horizon_days=horizon)
    backup_copy.dry_run("wulver", scan_id)
    p = backup_plan.make_plan("wulver", scan_id, scope=scope, horizon_days=horizon)
    backup_copy.start("wulver", scan_id, confirm=p["hash"])
    assert backup_copy.progress("wulver", scan_id)["state"] == "done"
    said = (env.home / ".hpc-hub/backup" / scan_id / "job.out").read_text()
    notes = (env.project / "from-scratch/BACKUP-NOTES.md").read_text()
    return p, backup_copy.result("wulver", scan_id), said, notes


@pytest.mark.gnu
@pytest.mark.parametrize("how", ENDS)
def test_a_search_that_did_not_end_well_is_never_a_whole_scan(env, how):
    stand_in(env, how)
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    [row] = backup.scans("wulver")
    assert (row["state"], row["partial"], row["detail"]) == ("done", True, "The check did not see all of scratch")
    s = backup.summary("wulver", scan_id)
    assert s["partial"] and s["unseen"] == ("time" if how == "out of time" else "stopped") and s["files"] < 18
    if how in ("no timeout", "scratch closed"):
        assert s["files"] == 0
    (env.bin / ENDS[how][0]).unlink()
    p, res, said, notes = copied_now(env, scan_id)
    assert p["unseen"] == res["unseen"] == s["unseen"] and res["copied_files"] == p["files"]
    for text in (said, notes):
        assert "are in project" not in text and "The check did not see all of scratch" in text
        assert "Check scratch again before you delete anything there." in text
    end = backup_copy.last_copy("wulver")
    assert end["result"]["unseen"] == s["unseen"]


@pytest.mark.gnu
def test_a_folder_that_cant_be_read_is_named_and_the_scan_is_whole(env):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    shut = env.scratch / "runs" / "shut 'one'"
    shut.mkdir()
    (shut / "in.csv").write_text("x")
    shut.chmod(0)
    try:
        scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
        s = backup.summary("wulver", scan_id)
        assert (s["partial"], s["unseen"], s["at_risk_files"], s["unread_count"]) == (False, "", 18, 1)
        assert s["unread"] == [["runs/shut 'one'", "Permission denied"]]
        p, res, said, notes = copied_now(env, scan_id)
    finally:
        shut.chmod(0o755)
    assert (p["unseen"], p["scan_unread"], res["unseen"], res["unread_count"]) == ("", 1, "", 1)
    for text in (said, notes):
        assert "are in project" not in text and "did not read, so they were not copied: 1." in text


@pytest.mark.gnu
def test_a_whole_scan_says_so_and_a_copy_of_nothing_does_not(env):
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    _, res, said, _ = copied_now(env, scan_id)
    assert f"All {res['copied_files']} files are in project." in said and res["unseen"] == ""
    empty = env.scratch.with_name("empty")
    env.scratch.rename(env.scratch.with_name("away"))
    empty.mkdir()
    env.scratch.symlink_to(empty)
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    s = backup.summary("wulver", scan_id)
    assert (s["files"], s["partial"]) == (0, False)
    _, _, said, _ = copied_now(env, scan_id)
    assert "There were no files to copy." in said and "are in project" not in said


@pytest.mark.gnu
def test_a_scratch_that_is_a_link_is_looked_through(env):
    env.scratch.rename(env.scratch.with_name("disk"))
    env.scratch.symlink_to(env.scratch.with_name("disk"))
    s = backup.summary("wulver", backup.start_scan("wulver", horizon_days=14)["id"])
    assert (s["at_risk_files"], s["partial"]) == (18, False)


@pytest.mark.gnu
@pytest.mark.parametrize("ends", ["at its start", "part way", "before its results", "after its results",
                                  "its folder is full"])
def test_a_scan_whose_sum_was_cut_off_did_not_finish(env, monkeypatch, ends):
    """The sum ends itself at a set place: a time limit of a few milliseconds is a race that it can win, and then the
    scan is done, and rightly."""
    kill = "import os as o; o.kill(o.getpid(), 9)"
    real_write = "    os.replace(tmp, path)\n"
    results = "    if path.endswith('summary.json'):\n        "
    old, new = {
        "at its start": ("", f"{kill}\n"),
        "part way": ("        n += 1\n", f"        n += 1\n        if n == 9:\n            {kill}\n"),
        "before its results": (real_write, f"{results}{kill}\n{real_write}"),
        "after its results": (real_write, f"{real_write}{results}{kill}\n"),
        "its folder is full": (real_write, f"{results}raise OSError(28, 'No space left')\n{real_write}"),
    }[ends]
    source = backup.scan.remote_source

    def cut_off(*names):
        text = source(*names)
        assert old in text
        return text.replace(old, new, 1)
    monkeypatch.setattr(backup.scan, "remote_source", cut_off)
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    d = env.home / ".hpc-hub/backup" / scan_id
    assert (d / "summary.json").exists() == (ends == "after its results")
    [row] = backup.scans("wulver")
    assert row["state"] == "failed"
    if ends != "after its results":
        with pytest.raises(RuntimeError, match="no results yet"):
            backup.summary("wulver", scan_id)


@pytest.mark.gnu
@pytest.mark.parametrize("change, unseen", [
    ({}, ""), ({"find.rc": "137\n"}, "stopped"), ({"find.rc": "124\n"}, "time"), ({"find.rc": None}, "stopped"),
    ({"files": 0}, "stopped"), ({"many": True}, "stopped")])
def test_a_scan_of_an_earlier_version_is_judged_by_what_it_kept(env, monkeypatch, change, unseen):
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    d = env.home / ".hpc-hub/backup" / scan_id
    if "find.rc" in change:
        (d / "find.rc").unlink()
        if change["find.rc"]:
            (d / "find.rc").write_text(change["find.rc"])
    summary = json.loads((d / "summary.json").read_text())
    for key in ("unseen", "old_only", "unread", "unread_count"):
        del summary[key]
    (d / "summary.json").write_text(json.dumps({**summary, "partial": False, "files": change.get("files", 18)}))
    if change.get("many"):  # there it may have been lfs find, whose errors were not kept
        meta = json.loads((d / "meta.json").read_text())
        meta["policy"]["files_in_scratch"] = 5_000_000
        (d / "meta.json").write_text(json.dumps(meta))
    s = backup.summary("wulver", scan_id)
    assert (s["unseen"], s["partial"], s["unread_count"]) == (unseen, bool(unseen), 0)


LFS = """#!/bin/bash
echo "$*" >> "$HOME/lfs.log"
/usr/bin/env find "$2" -type f -print0
%s
"""


@pytest.mark.gnu
@pytest.mark.parametrize("does, unseen", [
    ("", ""), ("case $* in *--mtime*) echo 'lfs find: failed' >&2; exit 5;; esac", "stopped")])
def test_the_search_on_a_big_lustre_scratch(env, monkeypatch, does, unseen):
    for name, text in (("lfs", LFS % does), ("findmnt", "#!/bin/bash\n")):
        (env.bin / name).write_text(text)
        (env.bin / name).chmod(0o755)
    monkeypatch.setattr(backup.scan, "LFS_CANDIDATES", 5)
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    s = backup.summary("wulver", scan_id)
    assert len((env.home / "lfs.log").read_text().splitlines()) == 3
    assert (s["unseen"], s["old_only"], s["files"] > 0) == (unseen, True, True)
    assert backup_plan.make_plan("wulver", scan_id)["unseen"] == unseen
    p, res, said, _ = copied_now(env, scan_id, scope="everything")  # its list never had the others
    assert p["unseen"] == res["unseen"] == (unseen or "old") and "are in project" not in said


@pytest.mark.gnu
def test_a_big_lustre_scratch_with_nothing_old_says_that_the_plan_is_not_everything(env, monkeypatch):
    for name in ("lfs", "findmnt"):
        (env.bin / name).write_text("#!/bin/bash\n")
        (env.bin / name).chmod(0o755)
    monkeypatch.setattr(backup.scan, "LFS_CANDIDATES", 5)
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    s = backup.summary("wulver", scan_id)
    assert (s["files"], s["unseen"], s["old_only"]) == (0, "", True)
    assert backup_plan.make_plan("wulver", scan_id, scope="everything")["unseen"] == "old"


@pytest.mark.gnu
@pytest.mark.parametrize("big", [False, True])
def test_a_language_that_the_node_lacks_changes_nothing(env, monkeypatch, big):
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    monkeypatch.setitem(env.env, "LC_ALL", "xx_XX.UTF-8")
    if big:  # no bash in lfs: it would complain of the language itself
        lists = ("import os, sys\nfor d, _, names in os.walk(sys.argv[2]):\n"
                 "    for n in names:\n        sys.stdout.write(os.path.join(d, n) + chr(0))\n")
        for name, text in (("lfs", f"#!{sys.executable}\n{lists}"), ("findmnt", "#!/bin/bash\n")):
            (env.bin / name).write_text(text)
            (env.bin / name).chmod(0o755)
        monkeypatch.setattr(backup.scan, "LFS_CANDIDATES", 5)
    shut = env.scratch / "runs/shut"
    shut.mkdir()
    shut.chmod(0)
    try:
        s = backup.summary("wulver", backup.start_scan("wulver", horizon_days=14)["id"])
    finally:
        shut.chmod(0o755)
    err = next((env.home / ".hpc-hub/backup").glob("*/find.err")).read_text()
    assert "locale" not in err and s["files"] > 0
    assert (s["unseen"], s["unread"]) == ("", [] if big else [["runs/shut", "Permission denied"]])


def with_mounts(env, monkeypatch, table):
    """The scan reads this file for the list of mounts, on macOS too."""
    real = backup.scan.remote_source
    monkeypatch.setattr(backup.scan, "remote_source", lambda *names: real(*names).replace(
        "/proc/self/mountinfo", str(table)).replace('sys.platform.startswith("linux")', "True"))


@pytest.mark.gnu
def test_another_disk_in_scratch_is_named_and_its_files_are_not_said_to_be_copied(env, monkeypatch):
    (env.scratch / "runs/a disk").symlink_to("/dev")  # stands in for the mount: another device
    table = env.root / "mountinfo"
    table.write_text(f"1 0 8:1 / / rw - ext4 x rw\n2 1 8:2 / {env.scratch}/runs/a\\040disk rw - ext4 y rw\n"
                     f"3 1 8:1 /home {env.scratch}/proj rw - ext4 x rw\n")
    with_mounts(env, monkeypatch, table)
    scan_id = backup.start_scan("wulver", horizon_days=14)["id"]
    s = backup.summary("wulver", scan_id)
    assert (s["partial"], s["unread"], s["unread_count"]) == (False, [["runs/a disk", "another disk"]], 1)
    _, res, said, notes = copied_now(env, scan_id)
    assert res["unread_count"] == 1 and "are in project" not in said + notes and "did not read" in said


@pytest.mark.gnu
def test_a_scan_that_cant_ask_for_other_disks_is_not_whole(env, monkeypatch):
    with_mounts(env, monkeypatch, env.root / "none")
    s = backup.summary("wulver", backup.start_scan("wulver", horizon_days=14)["id"])
    assert (s["partial"], s["unseen"], s["at_risk_files"]) == (True, "stopped", 18)


def weekly_run(env):
    """The weekly check's own job, now; its folder."""
    run = env.home / ".hpc-hub/schedules/backup-check/run.sbatch"
    had = set((env.home / ".hpc-hub/backup").glob("*-*-*"))
    while any(p.name.startswith(time.strftime("%Y%m%d-%H%M%S")) for p in had):
        time.sleep(0.05)  # names of the same second sort by chance; real checks are a week apart
    subprocess.run(["bash", str(run)], cwd=run.parent, env={**env.env, "HPCHUB_ONCE": "1"}, capture_output=True,
                   timeout=60)
    [made] = set((env.home / ".hpc-hub/backup").glob("*-*-*")) - had
    return made


def weekly_alert():
    [a] = [a for a in backup_reminders.alerts() if a["kind"] == "weekly"]
    return a


@pytest.mark.gnu
def test_a_weekly_check_tells_what_it_found_without_a_page_that_shows_it(env):
    assert backup_reminders.alerts() == []
    backup_reminders.set_reminders("wulver", True)
    made = weekly_run(env)
    at_risk, weekly = backup_reminders.alerts()
    assert (at_risk["kind"], at_risk["scan"], at_risk["files"]) == ("at_risk", made.name, 18)
    assert (weekly["scan"], weekly["unseen"], weekly["title"], weekly["text"]) == (made.name, "", "", "")


@pytest.mark.gnu
@pytest.mark.parametrize("how, unseen, said", [
    ("killed", "stopped", "did not see all of scratch"), ("out of time", "time", "did not see all of scratch"),
    ("no sum", "failed", "did not finish")])
def test_a_weekly_check_that_is_not_whole_says_so_with_nothing_at_risk(env, how, unseen, said):
    backup_reminders.set_reminders("wulver", True)
    if how == "no sum":
        (env.bin / "python3").write_text('#!/bin/bash\ncase "$*" in *summarize.py*) exit 1;; esac\n'
                                         f'PATH={os.environ["PATH"]}\nexec python3 "$@"\n')
        (env.bin / "python3").chmod(0o755)
    else:
        stand_in(env, how)
    made = weekly_run(env)
    summary = made / "summary.json"
    if summary.exists():
        summary.write_text(json.dumps({**json.loads(summary.read_text()), "deadlines": [], "at_risk_files": 0}))
    [a] = backup_reminders.alerts()
    assert (a["kind"], a["scan"], a["unseen"], a["files"]) == ("weekly", made.name, unseen, 0)
    assert a["title"].startswith("Weekly check of scratch on Wulver") and said in a["text"]


@pytest.mark.gnu
def test_a_weekly_check_names_what_it_did_not_read(env):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    summary = json.loads((d / "summary.json").read_text())
    (d / "summary.json").write_text(json.dumps(
        {**summary, "unread": [["a/shut", "Permission denied"], ["b", "another disk"]], "unread_count": 2}))
    a = weekly_alert()
    assert (a["unseen"], a["places"], a["count"]) == ("", ["a/shut", "b"], 2)
    assert a["text"] == ("The check did not read 2 folders or files, such as a/shut. "
                         "What is in them is not in its numbers.")


@pytest.mark.gnu
def test_a_broken_connection_says_nothing_of_a_weekly_check(env, monkeypatch):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    summary = json.loads((d / "summary.json").read_text())
    del summary["unseen"]
    (d / "summary.json").write_text(json.dumps(summary))
    run = env.run
    broken = subprocess.CompletedProcess("", 255, "", "connection to the node broke")
    monkeypatch.setattr(env, "run", lambda c, **k: broken if "/find.rc;" in c else run(c, **k))
    assert backup_reminders.alerts() == []
    monkeypatch.setattr(env, "run", run)
    assert weekly_alert()["unseen"] == ""


@pytest.mark.gnu
def test_a_check_whose_job_was_killed_is_told_as_stopped(env, monkeypatch):
    """It stayed at "scanning" for ever, and a weekly one gave no notice."""
    now = [1000.0]
    monkeypatch.setattr(backup, "clock", lambda: now[0])
    monkeypatch.setitem(env.env, "SLURM_JOB_ID", "77")
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    assert (d / "job_id").read_text().strip() == "77"
    (d / "state").write_text("scanning\n")  # killed there

    def state():
        return backup.scans("wulver")[0]["state"]
    (env.bin / "squeue").write_text("#!/bin/bash\necho 77\n")
    assert state() == "scanning" and backup_reminders.alerts() == []
    (env.bin / "squeue").write_text("#!/bin/bash\n")
    now[0] += 10
    assert state() == "scanning"  # not asked again yet
    now[0] += 30
    assert state() == "scanning" and backup_reminders.alerts() == []  # it may have ended just now
    now[0] += 59
    assert state() == "scanning"
    now[0] += 2
    [row] = [r for r in backup.scans("wulver") if r["id"] == d.name]
    assert (row["state"], row["detail"]) == ("failed", "The check was stopped before it was done")
    a = weekly_alert()
    assert (a["scan"], a["unseen"]) == (d.name, "failed") and "did not finish" in a["text"]
    (d / "state").write_text("done\n")  # it did end, and its file came late
    assert state() == "done" and weekly_alert()["unseen"] == ""


@pytest.mark.gnu
@pytest.mark.parametrize("squeue", ["echo no answer >&2; exit 1", "echo 4242"])
def test_a_check_is_not_told_as_stopped_while_slurm_does_not_say_so(env, monkeypatch, squeue):
    now = [1000.0]
    monkeypatch.setattr(backup, "clock", lambda: now[0])
    started = backup.start_scan("wulver", horizon_days=14)
    (env.home / ".hpc-hub/backup" / started["id"] / "state").write_text("starting\n")
    for answer in ("", squeue, "", squeue):  # gone once, then not known
        (env.bin / "squeue").write_text(f"#!/bin/bash\n{answer}\n")
        assert backup.scans("wulver")[0]["state"] == "starting"
        now[0] += 45


def earlier(env, d, days):
    """That check, as if it had begun so many days ago."""
    at = time.time() - days * 86400
    if (d / "summary.json").exists():
        s = json.loads((d / "summary.json").read_text())
        (d / "summary.json").write_text(json.dumps({**s, "started": int(at)}))
    os.utime(d / "scan.sbatch", (at, at))


def switched_on(env, days):
    at = time.time() - days * 86400
    os.utime(env.home / ".hpc-hub/schedules/backup-check/enabled", (at, at))


@pytest.mark.gnu
@pytest.mark.parametrize("weekdays, age, on, kinds", [
    ([1], 0, 400, ["at_risk", "weekly"]), ([1], 6, 400, ["at_risk", "weekly"]), ([1], 8.4, 400, ["at_risk", "weekly"]),
    ([1], 9, 400, ["late"]), ([1], 400, 500, ["late"]), ([1], 400, 3, []),  # it was switched on again
    ([1], 400, None, []), ([1], 3, None, ["at_risk", "weekly"]),  # it is off
    ([1, 3, 5], 4, 400, ["at_risk", "weekly"]), ([1, 3, 5], 5, 400, ["late"]), ([], 3, 400, ["late"])])
def test_only_a_fresh_check_is_told_and_one_that_runs_no_more(env, weekdays, age, on, kinds):
    """One of 400 days ago said that its files would be deleted any day now."""
    backup_reminders.set_reminders("wulver", True, days=weekdays or list(range(1, 8)))
    d = weekly_run(env)
    earlier(env, d, age)
    if on is None:
        backup_reminders.set_reminders("wulver", False)
    else:
        switched_on(env, on)
    told = backup_reminders.alerts()
    assert ["late" if a.get("unseen") == "late" else a["kind"] for a in told] == kinds
    if kinds == ["late"]:
        assert abs(told[0]["last"] - (time.time() - age * 86400)) < 60 and told[0]["scan"] == d.name


@pytest.mark.gnu
def test_a_weekly_check_that_never_ran_is_told_after_its_day(env):
    backup_reminders.set_reminders("wulver", True)
    assert backup_reminders.alerts() == []
    switched_on(env, 9)
    [a] = backup_reminders.alerts()
    assert (a["unseen"], a["last"], a["scan"]) == ("late", 0, "")


@pytest.mark.gnu
@pytest.mark.parametrize("change, told", [
    ({}, False), ({"failed_count": 1}, True), ({"busy_count": 1}, True), ({"differ_count": 2}, True),
    ({"mismatches": 1}, True), ({"gone_count": 1}, False), ({"verified": ""}, True)])
def test_files_that_a_later_copy_took_are_not_told(env, monkeypatch, change, told):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    kinds = [a["kind"] for a in backup_reminders.alerts()]
    assert kinds == ["at_risk", "weekly"]
    backup.summary("wulver", d.name)
    copied_now(env, d.name)
    parse = backup_reminders.copy.parse_last

    def last(text):
        got = parse(text)
        assert got["copy_id"] == d.name and got["progress"]["state"] == "done"
        return {**got, "result": {**got["result"], **change}}
    monkeypatch.setattr(backup_reminders.copy, "parse_last", last)
    monkeypatch.setattr(backup_reminders.copy, "left_out", lambda text: None)
    monkeypatch.setattr(backup_reminders.copy, "took_all", lambda text, horizon: True)  # the next test's
    assert [a["kind"] for a in backup_reminders.alerts()] == (["at_risk"] if told else []) + ["weekly"]
    newer = weekly_run(env)  # a check after it, with the same files
    assert newer.name > d.name
    assert [a["kind"] for a in backup_reminders.alerts()] == ["at_risk", "weekly"]


@pytest.mark.gnu
def test_files_left_out_of_a_copys_plan_are_still_told(env):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    backup.summary("wulver", d.name)
    p, *_ = copied_now(env, d.name)
    work = d / "rules.json"
    rules = json.loads(work.read_text())
    (d / "filter.json").write_text("{}")  # an earlier version didn't count them: only the rules tell

    def told(**change):
        work.write_text(json.dumps({**rules, **change}))
        return "at_risk" in [a["kind"] for a in backup_reminders.alerts()]
    every = [{**r, "keep": True} for r in rules["rules"]]
    assert p["hash"] == rules["hash"] and not told(rules=every)
    for i, r in enumerate(every):  # what can be installed again is no loss, unless a pattern of yours left it out
        assert told(rules=[*every[:i], {**r, "keep": False}, *every[i + 1:]]) == (r["class"] != "regen")
    assert "regen" in [r["class"] for r in every]
    assert told(rules=[*every, {"folder": "runs", "glob": "*.pyc", "keep": False}])
    assert told(rules=every, hash="0" * 16)  # another plan than the one that was copied
    work.write_text("cut off")
    assert "at_risk" in [a["kind"] for a in backup_reminders.alerts()]


@pytest.mark.gnu
def test_the_notice_after_a_copy_counts_only_what_is_not_in_project(env):
    def files():
        return [a["files"] for a in backup_reminders.alerts() if a["kind"] == "at_risk"]
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    backup.summary("wulver", d.name)
    assert files() == [18]
    copied_now(env, d.name)
    assert files() == [2]
    kept = json.loads((d / "filter.json").read_text())
    for other in ({**kept, "hash": "0" * 16}, {k: v for k, v in kept.items() if k != "left_out"}):
        (d / "filter.json").write_text(json.dumps(other))  # another plan was tried since; an earlier version's copy
        assert files() == [18]
    (d / "filter.json").write_text(json.dumps({**kept, "left_out": []}))
    assert files() == []


@pytest.mark.gnu
@pytest.mark.parametrize("known", [True, False], ids=["", "an earlier version's copy"])
@pytest.mark.parametrize("horizon, scope, told", [(7, "at_risk", 2), (14, "at_risk", 0), (7, "everything", 0)])
def test_a_plan_for_fewer_days_silences_only_what_was_in_it(env, monkeypatch, horizon, scope, told, known):
    """All of a 7 day plan was copied, and files that go on day 10 were never told."""
    for i, f in enumerate(sorted(env.scratch.rglob("*.pt"))):  # else some are left out by themselves
        f.rename(f.with_name(f"table{i}.csv"))
    put(env.scratch / "runs/sweep/new_today.csv", b"fresh", 2)  # else it waits
    for name in ("runs/sweep/results/a.csv", "runs/sweep/results/b.csv", "runs/sweep/__pycache__/b.cpython-312.pyc"):
        put(env.scratch / name, b"1,2\n", 20)
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    assert backup.summary("wulver", d.name)["at_risk_files"] == 21
    copied_now(env, d.name, scope, horizon)
    if not known:
        kept = json.loads((d / "filter.json").read_text())
        kept.pop("left_out")
        (d / "filter.json").write_text(json.dumps(kept))

    def files(days):
        monkeypatch.setattr(backup_reminders, "clock", SimpleNamespace(time=lambda: time.time() + days * 86400,
                                                                       monotonic=time.monotonic))
        return sum(a["files"] for a in backup_reminders.alerts() if a["kind"] == "at_risk")
    if known:
        assert (files(0), files(5)) == (0, told)
    else:  # then all are told, but for a plan that had them all
        assert files(5) == (21 if told else 0)


@pytest.fixture
def two(env, monkeypatch):
    """A second cluster with the same home folder."""
    one = hub_module._hub.s
    cfg = next(x for x in config.default_clusters() if x.id != "wulver")
    other = SimpleNamespace(ssh=one.ssh, cfg=cfg, allocation=None, connected=True)
    both = {cfg.id: other, "wulver": one}

    class Hub:
        sessions = both

        def connected(self, cluster):
            return both[cluster]
        session = connected
    monkeypatch.setattr(hub_module, "_hub", Hub())
    return cfg.id


@pytest.mark.gnu
def test_two_clusters_with_one_home_tell_a_check_once(env, two):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    told = [(a["cluster"], a["kind"]) for a in backup_reminders.alerts()]
    assert told == [("wulver", "at_risk"), ("wulver", "weekly")]
    meta = json.loads((d / "meta.json").read_text())
    assert meta.pop("cluster") == "wulver"
    (d / "meta.json").write_text(json.dumps(meta))  # of an earlier version: its schedule knows
    backup._weekly.clear()
    assert {a["cluster"] for a in backup_reminders.alerts()} == {"wulver"}
    assert len(backup_reminders.alerts()) == 2 and "Wulver" in backup_reminders.alerts()[0]["title"]


@pytest.mark.gnu
def test_a_cluster_that_does_not_answer_holds_no_other_up(env, two, monkeypatch):
    backup_reminders.set_reminders("wulver", True)
    weekly_run(env)
    free = threading.Event()

    def silent(command, **k):
        free.wait(120)
        raise OSError("no answer")
    hub_module._hub.sessions[two].ssh = SimpleNamespace(run=silent)
    monkeypatch.setattr(backup_reminders, "WAIT", 5.0)
    began = time.monotonic()
    try:
        assert {a["cluster"] for a in backup_reminders.alerts()} == {"wulver"} and time.monotonic() - began < 40
    finally:
        free.set()


@pytest.mark.gnu
def test_a_weekly_check_is_found_behind_many_others(env):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    for n in range(12):
        x = d.parent / f"20991222-1200{n:02d}-abcd"  # made by hand later, or not readable
        x.mkdir()
        (x / "meta.json").write_text("[1]" if n % 2 else '{"scratch": "/s"}')
        (x / "scan.sbatch").write_text("")
    assert weekly_alert()["scan"] == d.name
    (d / "meta.json").write_text('["scheduled", {"scheduled": true}]')
    assert backup_reminders.alerts()  # what it found is known, and nothing raises
    assert backup.scans("wulver", 20)


@pytest.mark.gnu
@pytest.mark.parametrize("text", ["", '{"files": 1', "[]"])
def test_a_weekly_check_without_what_it_found_is_logged(env, monkeypatch, text):
    lines = []
    monkeypatch.setattr(backup, "say", lambda s, line: lines.append(line))
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    (d / "summary.json").write_text(text)
    assert backup_reminders.alerts() == []
    assert any(d.name in line and "missing or can't be read" in line for line in lines)


def slow(env):
    """Slurm hangs, and so do its commands; the limits are short here."""
    (env.bin / "timeout").write_text(f'#!/bin/bash\nshift\nexec {shutil.which("timeout")} 0.3 "$@"\n')
    (env.bin / "timeout").chmod(0o755)
    for name in ("squeue", "scancel"):
        (env.bin / name).write_text(f"#!/bin/bash\necho {name} >> {env.root}/calls\nexec sleep 30\n")


@pytest.mark.gnu
@pytest.mark.parametrize("number", ["job_id", "copy.job_id"])
def test_stop_says_so_when_slurm_hangs(env, number):
    """It ended after a minute with the words of a timeout."""
    sid = backup.start_scan("wulver")["id"]
    d = env.home / ".hpc-hub/backup" / sid
    (d / "state").write_text("scanning\n")
    (d / number).write_text("4242\n")
    slow(env)
    with pytest.raises(RuntimeError, match="Slurm did not say that the job was stopped"):
        backup_copy.cancel("wulver", sid)
    assert (d / "state").read_text() == "scanning\n"
    assert number == "job_id" or not (d / "copy.state").exists()  # the copy isn't told as stopped either


@pytest.mark.gnu
def test_the_list_of_checks_asks_slurm_once(env):
    for _ in range(4):
        sid = backup.start_scan("wulver")["id"]
        (env.home / ".hpc-hub/backup" / sid / "state").write_text("scanning\n")
    (env.bin / "squeue").write_text(f"#!/bin/bash\necho squeue >> {env.root}/calls\necho 4242\n")
    assert len(backup.scans("wulver")) == 4 and (env.root / "calls").read_text().split() == ["squeue"]
    slow(env)
    backup._asked.clear()
    assert len(backup.scans("wulver")) == 4 and (env.root / "calls").read_text().split() == ["squeue"] * 2


# a queue of made-up jobs, "number name user state" each: squeue lists those asked for, scancel takes one out
QUEUE = '''#!{python}
import os, sys
a = sys.argv[1:]
name = os.path.basename(sys.argv[0])
queue = {queue!r}
jobs = [x.split() for x in open(queue)]
LONG = {{"R": "RUNNING", "PD": "PENDING"}}
def arg(flag):
    if flag == "-t" and flag in a and a[a.index(flag) + 1] == "all":
        return None
    return a[a.index(flag) + 1].split(",") if flag in a else None
if name == "squeue":
    if {silent}:
        sys.exit("slurm_load_jobs error: Unable to contact slurm controller")
    if arg("-j") and not any(j[0] in arg("-j") for j in jobs):
        sys.exit("slurm_load_jobs error: Invalid job id specified")
    for j in jobs:
        if all(not arg(f) or j[i] in arg(f) for f, i in (("-j", 0), ("-n", 1), ("-u", 2), ("-t", 3))):
            print(j[1] if arg("-o") == ["%j"] else j[0] + (" " + LONG.get(j[3], j[3]) if "%T" in a[-1] else ""))
else:
    named = [x.split("=")[1] for x in a if x.startswith("--name=")]
    if {refuses}:
        sys.exit(1)
    stay = [j for j in jobs if not (j[0] == a[-1] and [j[1]] == named)]
    open(queue, "w").write("".join(" ".join(j) + "\\n" for j in stay))
'''
ME = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip() if os.name == "posix" else ""
CHECK, NEXT = f"77 hpc-hub-sched-backup-check {ME} R", f"78 hpc-hub-sched-backup-check {ME} PD"


@pytest.mark.gnu
@pytest.mark.parametrize("number, jobs, slurm, left, state, said", [
    ("77", [CHECK, NEXT], "", [NEXT], "cancelled", ""),
    ("77", [CHECK.replace("sched", "once"), NEXT], "", [NEXT], "cancelled", ""),
    ("77;main", [CHECK, NEXT], "", [NEXT], "cancelled", ""),
    ("77", [NEXT], "", [NEXT], "cancelled", ""),  # it ended before
    ("77", [f"77 train {ME} R", NEXT], "", [f"77 train {ME} R", NEXT], "cancelled", ""),  # the number was given again
    ("77", [CHECK.replace(ME, "other"), NEXT], "", [CHECK.replace(ME, "other"), NEXT], "cancelled", ""),
    ("77", [CHECK, NEXT], "silent", [CHECK, NEXT], "scanning", "Slurm did not say"),
    ("77", [CHECK, NEXT], "refuses", [CHECK, NEXT], "scanning", "Slurm did not say"),
    ("", [CHECK, NEXT], "", [CHECK, NEXT], "scanning", "name ends in backup-check"),
    ("7x", [CHECK, NEXT], "", [CHECK, NEXT], "scanning", "name ends in backup-check"),
    ("", [CHECK, NEXT], "silent", [CHECK, NEXT], "scanning", "Slurm did not say"),
    ("77", [CHECK, NEXT], "hangs", [CHECK, NEXT], "scanning", "Slurm did not say"),
    ("", [NEXT], "", [NEXT], "cancelled", ""),  # one of an earlier version whose job was killed
    *(("", [f"{CHECK[:-1]}{of}", NEXT], "", [f"{CHECK[:-1]}{of}", NEXT], *then) for of, then in (
        ("STOPPED", ("scanning", "name ends in backup-check")), ("STAGE_OUT", ("scanning", "ends in backup-check")),
        ("REQUEUE_HOLD", ("scanning", "ends in backup-check")), ("NEW_ONE", ("scanning", "ends in backup-check")),
        ("COMPLETED", ("cancelled", "")), ("TIMEOUT", ("cancelled", ""))))])
def test_stop_ends_the_running_weekly_check_and_not_the_next(env, number, jobs, slurm, left, state, said):
    """Stop only wrote that it was stopped, and its job went on."""
    env.env.pop("SLURM_JOB_ID", None)  # these tests may run in a job themselves
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    (d / "state").write_text("scanning\n")
    if number:
        (d / "job_id").write_text(number + "\n")
    queue = env.root / "queue"
    queue.write_text("".join(j + "\n" for j in jobs))
    for name in ("squeue", "scancel"):
        (env.bin / name).write_text(QUEUE.format(python=sys.executable, queue=str(queue), silent=slurm == "silent",
                                                 refuses=slurm == "refuses"))
    if slurm == "hangs":
        slow(env)
    if said:
        with pytest.raises(RuntimeError, match=said):
            backup_copy.cancel("wulver", d.name)
    else:
        backup_copy.cancel("wulver", d.name)
    assert queue.read_text().splitlines() == left
    assert (d / "state").read_text().strip() == state
    # what you did yourself is no news; a check that ends later, after a Stop that was refused, is
    assert backup_reminders.alerts() == []
    if said:
        (d / "state").write_text("failed\n")
        assert weekly_alert()["unseen"] == "failed"
    assert "by_you" not in backup.scans("wulver")[0]
    assert (env.home / ".hpc-hub/schedules/backup-check/enabled").exists()


@pytest.mark.gnu
def test_a_check_that_ends_as_it_is_stopped_stays_done(env):
    backup_reminders.set_reminders("wulver", True)
    d = weekly_run(env)
    (d / "job_id").write_text("77\n")
    (d / "state").write_text("scanning\n")
    (env.bin / "squeue").write_text("#!/bin/bash\necho hpc-hub-sched-backup-check\n")
    (env.bin / "scancel").write_text(f"#!/bin/bash\necho done > {d}/state\n")
    backup_copy.cancel("wulver", d.name)
    assert (d / "state").read_text() == "done\n" and weekly_alert()["unseen"] == ""
