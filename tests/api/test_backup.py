"""The backup agent's methods end to end on the stand-in cluster (tests/backup/conftest.py): the local bash runs
the scan, the trial run and the copy as the cluster would."""

import json
import os
import subprocess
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
from tests.backup.conftest import Cluster, make_tree, snapshot


class FakeHub:
    def __init__(self, s):
        self.s = s

    def connected(self, cluster):
        if cluster != "wulver":
            raise RuntimeError(f"Connect to {cluster} first")
        return self.s

    session = connected


@pytest.fixture
def env(tmp_path, monkeypatch):
    c = Cluster(tmp_path)
    make_tree(c)
    cfg = next(x for x in config.default_clusters() if x.id == "wulver")
    monkeypatch.setattr(hub_module, "_hub", FakeHub(SimpleNamespace(ssh=c, cfg=cfg, allocation=None)))
    rows = [Storage("mygroup project", 10, 100, 2, {"jdoe": 2.0, "other": 8.0}),
            Storage("mygroup scratch", 1, 100, 1, files=19), Storage("Home", 1, 50, 1)]
    monkeypatch.setattr(backup.quotas, "storage", lambda ssh, account: (rows, ""))
    places = [Place("Home", str(c.home)), Place("Project", str(c.project)), Place("Scratch", str(c.scratch))]
    monkeypatch.setattr(backup, "remote_fs", SimpleNamespace(places=lambda ssh: places, storage=lambda p: p))
    monkeypatch.setattr(backup_plan, "_plans", {})
    monkeypatch.setattr(backup, "_summaries", {})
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

    alerts = backup_reminders.alerts()
    assert alerts[0]["cluster"] == "wulver" and alerts[0]["title"].startswith("Scratch on Wulver")
    assert "—" not in alerts[0]["text"] and "–" not in alerts[0]["text"]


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
