import concurrent.futures
import json
import os
import subprocess

import pytest

from hpc_hub.agents import schedules
from hpc_hub.agents.schedules import Schedule
from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import schedules as m
from hpc_hub.core.config import ClusterConfig, ComputeProfile
from tests.helpers import LocalShell


class Session:
    def __init__(self):
        self.cfg = ClusterConfig("wulver", "Wulver", profile=ComputeProfile(cpus=4, mem_gb=16, account="mygroup"))
        self.ssh = LocalShell()


class FakeHub:
    def __init__(self):
        self.s = Session()

    def session(self, cluster):
        return self.s

    def connected(self, cluster):
        if cluster != "wulver":
            raise RuntimeError("Connect to Yale first")
        return self.s


# $HOME/waiting: the ids of the jobs that wait. $HOME/full: why sbatch says no
SLURM = {
    "sbatch": """if [ -e "$HOME/full" ]; then cat "$HOME/full" >&2; exit 1; fi
case "$*" in *--begin=*) sleep 0.2
  n=$(($(wc -l < "$HOME/count" 2>/dev/null || echo 0) + 4242)); echo x >> "$HOME/count"
  echo "$n" >> "$HOME/waiting" ;; *) n=4242 ;; esac
echo "$n\"""",
    "squeue": """case "$*" in *"-n hpc-hub-once-"*) ;; *"-o %i"*) cat "$HOME/waiting" 2>/dev/null ;; esac; true""",
    "scancel": """for id in "$@"; do sed -i "/^$id\\$/d" "$HOME/waiting" 2>/dev/null; done; true""",
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder and fake Slurm commands that only write down how they were called."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in SLURM.items():
        (bin_ / name).write_text(f'#!/bin/bash\necho "{name} $*" >> "$HOME/slurm.log"\n{text}\n')
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(hub_mod, "_hub", FakeHub())
    monkeypatch.setattr(m, "_failed", {}, raising=False)
    return tmp_path


def slurm(home):
    path = home / "slurm.log"
    return path.read_text() if path.exists() else ""


NEW = {"name": "clean thesis", "agent": "claude", "folder": "~/thesis", "task": "Tidy up.", "time": "02:00",
       "days": [5, 1, 1], "minutes": 90, "enabled": True}


def test_options_offer_agents_presets_and_the_node_settings(home):
    got = m.options("wulver")
    assert [a["id"] for a in got["agents"]] == ["claude", "codex", "agy", "cursor"]
    assert got["presets"][0]["label"] == "Clean the code" and got["presets"][-1]["task"] == ""
    assert got["profile"]["cpus"] == 4 and "extra_args" not in got["profile"] and got["days"][0] == "Mon"
    assert [p["id"] for p in got["presets"]] == ["cleanup", "bugs", "jobs", "task"]
    assert got["presets"][0]["label"].key == "backend.schedules.preset.cleanup"  # the app shows it in its language
    assert [d.key for d in got["days"]][::6] == ["backend.schedules.day.mon", "backend.schedules.day.sun"]


def test_save_writes_files_and_queues(home):
    [st] = m.save("wulver", NEW)
    assert st["name"] == "clean-thesis" and st["days"] == [1, 5] and st["when"] == "Mon, Fri at 02:00"
    assert st["agent_name"] == "Claude" and st["compute"] == {}
    d = home / ".hpc-hub/schedules/clean-thesis"
    assert (d / "task.md").read_text() == "Tidy up." and (d / "enabled").exists()
    run = (d / "run.sbatch").read_text()
    assert "--cpus-per-task=4" in run and "--account=mygroup" in run and "--time=01:30:00" in run
    assert "sbatch --parsable --begin=" in slurm(home)
    with pytest.raises(ValueError, match="exists"):
        m.save("wulver", NEW)


def test_own_compute_and_rename(home):
    m.save("wulver", NEW)
    got = m.save("wulver", {**NEW, "name": "tidy", "compute": {"cpus": 8, "gpus": 1, "partition": "gpu",
                                                                "bogus": 1}}, old_name="clean-thesis")
    assert [st["name"] for st in got] == ["tidy"] and got[0]["compute"] == {"cpus": 8, "gpus": 1, "partition": "gpu"}
    run = (home / ".hpc-hub/schedules/tidy/run.sbatch").read_text()
    assert "--cpus-per-task=8" in run and "--gres=gpu:1" in run and "--partition=gpu" in run
    assert not (home / ".hpc-hub/schedules/clean-thesis").exists()


@pytest.mark.parametrize("bad, why", [({"task": " "}, "Write a task"), ({"time": "2am"}, "02:00"),
                                      ({"days": [0]}, "Days"), ({"minutes": 0}, "minute"), ({"agent": "vim"}, "agent"),
                                      ({"compute": {"cpus": "8"}}, "whole number"),
                                      ({"compute": {"partition": "gpu; rm"}}, "invalid")])
def test_save_refuses_bad_input(home, bad, why):
    with pytest.raises(ValueError, match=why):
        m.save("wulver", {**NEW, **bad})
    assert not (home / ".hpc-hub/schedules").exists()


def test_toggle_run_now_log_and_delete(home):
    m.save("wulver", NEW)
    [st] = m.toggle("wulver", "clean-thesis", False)
    assert not st["enabled"] and not (home / ".hpc-hub/schedules/clean-thesis/enabled").exists()
    assert json.loads((home / ".hpc-hub/schedules/clean-thesis/schedule.json").read_text())["enabled"] is False
    assert m.run_now("wulver", "clean-thesis") == {"job": "4242"} and "HPCHUB_ONCE=1" in slurm(home)
    assert m.log("wulver", "clean-thesis")["path"] == ""
    older, runs = (home / ".hpc-hub/schedules/clean-thesis" / d for d in ("logs", "runs"))
    older.mkdir()  # where an older HPC Hub kept the answers
    (older / "2026-10-23-0200.md").write_text("Nothing to do.\n")
    os.utime(older / "2026-10-23-0200.md", (1000, 1000))
    got = m.log("wulver", "clean-thesis")
    assert got["text"] == "Nothing to do.\n" and got["folder"].endswith("/logs")
    assert m.list_schedules("wulver")[0]["last_log"].endswith("logs/2026-10-23-0200.md")
    (runs / "2026-10-24-0200.md").write_text("  Done. Two files changed.\n")
    (older / "2026-10-25-0200.md").symlink_to(home / "elsewhere.md")  # a link isn't an answer
    (home / "elsewhere.md").write_text("another file\n")
    got = m.log("wulver", "clean-thesis")
    assert got["path"].endswith("runs/2026-10-24-0200.md") and got["text"] == "  Done. Two files changed.\n"
    assert got["folder"].endswith("/runs")
    assert m.list_schedules("wulver")[0]["last_log"].endswith("runs/2026-10-24-0200.md")
    with pytest.raises(ValueError, match="No schedule"):
        m.run_now("wulver", "other")
    m.delete("wulver", "clean-thesis")
    assert m.list_schedules("wulver") == []
    assert "scancel --quiet --name=hpc-hub-sched-clean-thesis,hpc-hub-once-clean-thesis" in slurm(home)


def test_profile_for_keeps_the_node_settings_without_own_compute():
    base = ComputeProfile(cpus=2, mem_gb=8, partition="general")
    assert schedules.profile_for(Schedule("a"), base) == base
    assert schedules.profile_for(Schedule("a", compute={"mem_gb": 32}), base).mem_gb == 32
    with pytest.raises(ValueError, match="Cores"):
        schedules.profile_for(Schedule("a", compute={"cpus": 0}), base)


def test_a_schedule_can_ask_for_a_gpu_slice():
    p = schedules.profile_for(Schedule("a", compute={"gpus": 1, "gpu_type": "a100_10g", "partition": "gpu"}),
                              ComputeProfile())
    assert (p.gpus, p.gpu_type, p.partition) == (1, "a100_10g", "gpu")


def test_a_schedule_an_older_hpc_hub_saved_gets_the_new_script_once(home):
    """Its waiting job queues the old script again and again, which starts the agent without the checks."""
    m.save("wulver", NEW)
    run = home / ".hpc-hub/schedules/clean-thesis/run.sbatch"
    new = run.read_text()
    run.write_text("#!/bin/bash -l\nclaude -p x\n")
    (home / "slurm.log").write_text("")
    [st] = m.list_schedules("wulver")
    assert run.read_text() == new and st["name"] == "clean-thesis" and st["enabled"] is True
    calls = [x for x in slurm(home).splitlines() if x.startswith(("sbatch", "scancel"))]
    assert [x.split()[0] for x in calls] == ["sbatch", "scancel"] and calls[1] == "scancel --quiet 4242"
    assert (home / "waiting").read_text().split() == ["4243"] and st["problem"] == ""
    (home / "slurm.log").write_text("")
    m.list_schedules("wulver")
    assert "sbatch" not in slurm(home)


def test_an_old_schedule_that_is_off_stays_off(home):
    m.save("wulver", {**NEW, "enabled": False})
    d = home / ".hpc-hub/schedules/clean-thesis"
    (d / "run.sbatch").write_text("old\n")
    (home / "slurm.log").write_text("")
    [st] = m.list_schedules("wulver")
    assert st["enabled"] is False and "hpchub_own_folder" in (d / "run.sbatch").read_text()
    assert "sbatch" not in slurm(home) and not (d / "enabled").exists()


def test_a_save_slurm_refuses_leaves_the_schedule_as_it_was(home):
    m.save("wulver", NEW)
    d = home / ".hpc-hub/schedules/clean-thesis"
    before = {n: (d / n).read_text() for n in ("run.sbatch", "schedule.json", "task.md")}
    (home / "full").write_text("sbatch: error: Invalid account\n")
    with pytest.raises(ValueError, match="Invalid account"):
        m.save("wulver", {**NEW, "task": "Something else."}, old_name="clean-thesis")
    assert {n: (d / n).read_text() for n in before} == before and (d / "enabled").exists()
    assert (home / "waiting").read_text().split() == ["4242"]


def test_an_old_schedule_slurm_refuses_keeps_waiting_says_why_and_is_tried_again(home, monkeypatch):
    m.save("wulver", NEW)
    run = home / ".hpc-hub/schedules/clean-thesis/run.sbatch"
    run.write_text("old\n")
    (home / "full").write_text("sbatch: error: Invalid account\n")
    [st] = m.list_schedules("wulver")
    assert "Invalid account" in st["problem"] and run.read_text() == "old\n"
    assert (home / "waiting").read_text().split() == ["4242"]
    (home / "slurm.log").write_text("")
    [st] = m.list_schedules("wulver")  # not at every look, but it still says why
    assert "Invalid account" in st["problem"] and "sbatch" not in slurm(home)
    (home / "full").unlink()
    monkeypatch.setattr(m, "RETRY", -1)
    [st] = m.list_schedules("wulver")
    assert st["problem"] == "" and run.read_text() != "old\n"
    assert (home / "waiting").read_text().split() == ["4243"]


def test_two_saves_at_once_leave_one_waiting_job(home):
    """The phone and the computer open the tab at the same time."""
    m.save("wulver", NEW)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for f in [pool.submit(m.toggle, "wulver", "clean-thesis", True) for _ in range(4)]:
            f.result()
    assert len((home / "waiting").read_text().split()) == 1


def test_a_run_queues_the_next_one_only_when_none_waits(home):
    m.save("wulver", NEW)
    script = home / ".hpc-hub/schedules/clean-thesis/run.sbatch"
    for waiting, queued in (("77\n", False), ("", True)):
        (home / "waiting").write_text(waiting)
        (home / "slurm.log").write_text("")
        subprocess.run(["bash", str(script)], capture_output=True, timeout=60)  # ~/thesis isn't there: it ends then
        assert ("sbatch" in slurm(home)) == queued


def test_the_list_opens_when_an_old_schedule_cant_be_saved_again(home, monkeypatch):
    m.save("wulver", NEW)
    (home / ".hpc-hub/schedules/clean-thesis/run.sbatch").write_text("old\n")

    def full(*a, **k):
        raise ValueError("Disk quota exceeded")
    monkeypatch.setattr(schedules, "save", full)
    assert [st["name"] for st in m.list_schedules("wulver")] == ["clean-thesis"]


def test_a_waiting_run_now_job_is_not_the_next_run(home):
    """Run now pressed on a full cluster waits; the timed run that starts first must still queue the next one. Run now
    itself queues none, so the schedule would end there."""
    m.save("wulver", NEW)
    (home / "waiting").write_text("")
    (home / "jobs").write_text("")
    bin_ = home / "bin"
    (bin_ / "sbatch").write_text("""#!/bin/bash
name=$(sed -n 's/^#SBATCH --job-name=//p' "${@: -1}")
for a in "$@"; do case "$a" in --job-name=*) name=${a#*=} ;; esac; done
echo "$name $*" >> "$HOME/jobs"; echo 1
""")
    (bin_ / "squeue").write_text("""#!/bin/bash
while [ $# -gt 0 ]; do [ "$1" != -n ] || want=$2; shift; done
awk -v w="$want" '$1 == w {print NR}' "$HOME/jobs"
""")
    m.run_now("wulver", "clean-thesis")
    script = home / ".hpc-hub/schedules/clean-thesis/run.sbatch"
    subprocess.run(["bash", str(script)], capture_output=True, timeout=60)  # the timed run starts
    subprocess.run(["bash", str(script)], capture_output=True, timeout=60, env={**os.environ, "HPCHUB_ONCE": "1"})
    names = [x.split()[0] for x in (home / "jobs").read_text().splitlines()]
    assert names == ["hpc-hub-once-clean-thesis", "hpc-hub-sched-clean-thesis"]


def test_a_run_now_job_shows_while_it_runs_and_not_as_the_next_run():
    def listed(*jobs):
        text = '@@SCHED\n{"name": "clean", "enabled": true}\n@@JOBS\n' + "".join(f"{j}\n" for j in jobs)
        [st] = schedules.parse_list(text)
        return st.job_id, st.state
    timed, once = "hpc-hub-sched-clean|5|PENDING|2026-10-20T02:00:00", "hpc-hub-once-clean|6|{}|N/A"
    assert listed(once.format("PENDING")) == ("", "") and listed(timed, once.format("PENDING")) == ("5", "PENDING")
    assert listed(timed, once.format("RUNNING")) == ("6", "RUNNING")


def test_two_lists_at_once_may_both_take_a_failure_away(home, monkeypatch):
    """The other list takes the entry away right after this one saw it."""
    class Vanishing(dict):
        def __contains__(self, key):
            return self.pop(key, None) is not None

        def get(self, key, default=None):
            return self.pop(key, default)
    monkeypatch.setattr(m, "_failed", Vanishing({("wulver", "x"): (m.time.monotonic(), "no such partition")}))
    st = schedules.Status(Schedule("x"), old=True)
    m._renew(FakeHub().s, [st])
    assert st.problem == "no such partition"


def test_run_now_queues_the_next_run_when_none_waits(home):
    """An older app's Run now may have been the job the timed run took for the next one."""
    m.save("wulver", NEW)
    script = home / ".hpc-hub/schedules/clean-thesis/run.sbatch"
    for waiting, queued in (("", True), ("77\n", False)):
        (home / "waiting").write_text(waiting)
        (home / "slurm.log").write_text("")
        subprocess.run(["bash", str(script)], capture_output=True, timeout=60, env={**os.environ, "HPCHUB_ONCE": "1"})
        assert ("--begin" in slurm(home)) == queued
