from hpc_hub.compute import limits
from hpc_hub.core.config import ComputeProfile
from tests.compute.test_guide import EXPANSE

WULVER = """general*|infinite
debug|8:00:00
@QOS
normal|
low|3-00:00:00
standard|3-00:00:00
debug|08:00:00
@ASSOC
debug,low,standard|
course|
"""


def test_minutes():
    assert [limits.minutes(t) for t in ("3-00:00:00", "8:00:00", "04:30:00", "30", "1-06", "infinite", "")] == [
        4320, 480, 270, 30, 1800, None, None]


def test_slurm_time_and_human():
    assert [limits.slurm_time(m) for m in (90, 1830, 4320)] == ["01:30:00", "1-06:30:00", "3-00:00:00"]
    assert [limits.human(m) for m in (4320, 1830, 45)] == ["3 days", "1 day 6 h 30 min", "45 min"]


def test_longest():
    L = limits.parse(WULVER)
    assert L.default_partition == "general" and L.allowed_qos == ["debug", "low", "standard", "course"]
    assert L.longest("general", "low") == (4320, "QoS low")
    assert L.longest("debug", "") == (480, "partition debug")
    assert L.longest("", "") == (4320, "QoS standard")  # no QoS given: the most generous one you may use
    assert limits.Limits().longest("x", "y") == (None, "")


def test_fit_cuts_time():
    L = limits.parse(WULVER)
    p, note = L.fit(ComputeProfile(time="5-00:00:00", partition="general", qos="standard"))
    assert p.time == "3-00:00:00" and "3 days" in note
    p, note = L.fit(ComputeProfile(time="04:00:00", qos="low"))
    assert p.time == "04:00:00" and not note


def test_groups_to_bill_and_their_priorities():
    L = limits.parse("general*|infinite\n@ASSOC\nmygroup|debug,low,standard|\ndept_x|debug,high_dept_x,normal|\n"
                     "@USER\nmygroup\n")
    assert L.account_qos == {"mygroup": ["debug", "low", "standard"], "dept_x": ["debug", "high_dept_x", "normal"]}
    assert L.default_account == "mygroup" and L.allowed_qos == ["debug", "low", "standard", "high_dept_x", "normal"]


def test_biggest_node():
    L = limits.parse("general*|infinite|128|515000\ngeneral*|infinite|64+|256000\ngpu|2-00:00:00|64|512000\n"
                     "debug|8:00:00\n")
    assert L.biggest("") == (128, 502) and L.biggest("gpu") == (64, 500)
    assert L.biggest("debug") == (None, None) and "debug" in L.partitions


def test_priority_caps_and_memory_per_core():
    L = limits.parse("general*|infinite|128|450000+\ngpu|infinite|128|514000\ndebug|8:00:00|128|514000\n"
                     "@QOS\nstandard|3-00:00:00|gres/gpu:l40=0|\ndebug|08:00:00|cpu=4,mem=16G|cpu=4,mem=16G\n"
                     "course|3-00:00:00||cpu=128,gres/gpu=1\n@ASSOC\nmygroup|debug,low,standard|standard\n"
                     "@PARTS\nPartitionName=gpu MaxNodes=UNLIMITED MaxMemPerCPU=4015 State=UP\n"
                     "PartitionName=general MaxMemPerNode=UNLIMITED State=UP\n")
    assert L.biggest("debug", "debug") == (4, 16) and L.biggest("gpu", "standard") == (128, 501)
    assert L.mem_per_core_mb == {"gpu": 4015}
    assert L.gpu_caps("standard") == {"l40": 0} and L.gpu_caps("course") == {"": 1} and L.gpu_caps("low") == {}


def test_billing_weights_and_usage_factor():
    L = limits.parse("general*|infinite|128|450000+\ngpu|infinite|128|514000\n"
                     "@QOS\nstandard|3-00:00:00|||1.000000\nlow|3-00:00:00|||0.000000\n"
                     "@ASSOC\nmygroup|low,standard|standard\n@PARTS\n"
                     "PartitionName=gpu TRESBillingWeights=CPU=1.0,Mem=0.25G,GRES/gpu=0,gres/gpu:a100=16.0 State=UP\n"
                     "PartitionName=bigmem TRESBillingWeights=CPU=1.5,Mem=96 State=UP\n"
                     "PartitionName=general State=UP\n@FLAGS\nPriorityFlags           = MAX_TRES_GRES\n")
    assert L.billing["gpu"] == {"cpu": 1.0, "mem": 0.25, "gpu": 0.0, "gpu:a100": 16.0}
    assert L.billing["bigmem"] == {"cpu": 1.5, "mem": 96 * 1024}
    assert L.billing_for("gpu") == {"weights": L.billing["gpu"], "max": "gres", "factor": 1.0}
    assert L.billing_for("gpu", "low")["factor"] == 0.0
    assert L.billing_for("general") is None


def test_expanse_limits():
    L = limits.parse(EXPANSE)
    assert L.billing["compute"] == {"cpu": 3600.0, "mem": 1800.0, "node": 460800.0} and L.billing_max == "all"
    assert L.biggest("compute") == (128, 243)  # its own QoS, not your default one, which allows 127 cores
    assert L.biggest("shared") == (127, 243)
    assert L.longest("debug", "") == (30, "partition debug")
    assert L.qos_per_user["normal"] == {"cpu": 8192, "node": 64}


def test_qos_is_asked_with_a_field_every_slurm_knows():
    assert "maxtres," in limits.FETCH and "maxtrespj" not in limits.FETCH  # Slurm 23 refuses the whole query for it


def test_a_partition_that_takes_only_its_own_priority():
    L = limits.parse(WULVER)
    L.rules = {"debug": {"AllowQos": "debug"}, "general": {}}
    assert L.qos_choices("debug") == ["debug"]
    assert L.qos_choices("general") == ["debug", "low", "standard", "course"]  # yours to pick, never picked for you
    assert L.refused_qos("debug", "low") == "The debug queue takes priority debug, not low."
    assert L.refused_qos("debug", "debug") == "" and L.refused_qos("general", "low") == ""
    L.default_qos = "low"
    assert L.refused_qos("debug", "") == "The debug queue takes priority debug, not low."  # your default counts
    L.rules["gpu"] = {"AllowQos": "high_x"}
    assert L.refused_qos("gpu", "low") == "Your account can't use the gpu queue."
    assert limits.Limits().refused_qos("debug", "low") == ""  # nothing known yet: Slurm decides


def test_qos_to_name():
    L = limits.parse(WULVER)
    L.rules = {"general": {"DenyQos": "debug,course"}}  # as on Wulver
    L.account_qos = {"lab": ["debug", "low", "standard"], "dept": ["debug", "high_dept", "normal"],
                     "free": ["low", "debug"], "class": ["course"]}
    L.allowed_qos = ["debug", "low", "standard", "high_dept", "normal", "course"]
    assert [L.qos_to_name("general", a) for a in ("lab", "dept", "free", "class")] == ["standard", "normal", "low", ""]
    L.default_qos = "low"
    assert L.qos_to_name("general", "lab") == ""  # your default is fine there: Slurm takes it
    assert L.refused_qos("general", "high_dept", "lab") == (
        "The general queue takes priority low or standard, not high_dept.")
    assert L.refused_qos("general", "course", "class") == "Your account can't use the general queue."


def test_delta_bills_in_thousandths_of_an_su():
    # 2026-12-01: the window said 8192 SU an hour for 4 cores and 16 GB on Delta, 1000 times too much
    from hpc_hub.clusters import delta
    from hpc_hub.compute.limits import _weights
    assert _weights("CPU=1000,Mem=512G") == {"cpu": 1000, "mem": 512}
    assert delta.cluster().billing_per_su == 1000
    hour = max(4 * 1000, 16 * 512) / delta.cluster().billing_per_su  # MAX_TRES: the bigger part
    assert round(hour, 3) == 8.192


# 2026-12-03, the owner: "knowing limit is very slow", and the Limits tab should say how many jobs may run, and be
# submitted, at once.
JOBS = ("@QOSJOBS\nnormal|32|64\npreempt-normal||128\ndebug-normal|2|2\nweird|x|\n"
        "@ASSOCJOBS\nab12|10|\nab12|4|50\ncd34||\n")


def test_how_many_jobs_may_run_and_wait_at_once():
    lim = limits.parse("shared*|2-00:00:00|128|249325\n@ASSOC\nab12|normal,debug-normal|normal\n" + JOBS)
    assert lim.qos_jobs == {"normal": {"running": 32, "submitted": 64}, "preempt-normal": {"submitted": 128},
                            "debug-normal": {"running": 2, "submitted": 2}}  # "x" and empty: no limit
    assert lim.account_jobs == {"ab12": {"running": 4, "submitted": 50}}  # one per queue: the smallest counts


def test_the_job_counts_are_questions_of_their_own():
    """A Slurm that doesn't know a field refuses the whole query: the job counts can only lose themselves."""
    asked = dict(limits.QUESTIONS)
    assert "maxjobspu,maxsubmitpu" in asked["@QOSJOBS"] and "maxjobs,maxsubmitjobs" in asked["@ASSOCJOBS"]
    assert all("maxjobs" not in cmd for marker, cmd in limits.QUESTIONS if marker not in ("@QOSJOBS", "@ASSOCJOBS"))


def test_every_question_runs_at_once_and_the_answers_come_back_in_order(tmp_path):
    """Run for real in bash with stand-in Slurm programs that each end only once all nine run: one after another,
    the first would wait for good. parse reads the same as from the questions one after another."""
    import os
    import shutil
    import subprocess
    import sys
    if not shutil.which("bash") or sys.platform == "win32":
        import pytest
        # the command runs in the cluster's bash; Windows' bash (WSL, Git) can't take this PATH or these programs
        pytest.skip("needs a Unix bash")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    answers = {
        "sinfo": 'case "$*" in *%G*) echo "gpu|gpu:a100:4";; *) echo "shared*|2-00:00:00|128|249325";; esac',
        "sacctmgr": 'case "$*" in *maxjobspu*) echo "normal|32|64";; *maxsubmitjobs*) echo "ab12|4|50";;'
                    ' *usagefactor*) echo "normal|2-00:00:00|||1.000000";; *defaultqos*) echo "ab12|normal|normal";;'
                    ' *defaultaccount*) echo ab12;; esac',
        "scontrol": 'case "$*" in *partition*) echo "PartitionName=shared MaxNodes=1";;'
                    ' *) echo "PriorityFlags = MAX_TRES";; esac',
    }
    here = tmp_path / "here"
    here.mkdir()
    all_here = (f"touch {here}/$$; while [ $(ls {here} | wc -l) -lt {len(limits.QUESTIONS)} ] && [ $SECONDS -lt 90 ]; "
                "do sleep 0.05; done")
    for name, body in answers.items():
        (bin_ / name).write_text(f"#!/bin/bash\n{all_here}\n{body}\n")
        (bin_ / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "USER": "jdoe", "TMPDIR": str(tmp_path)}
    out = subprocess.run(["bash", "-c", limits.FETCH], capture_output=True, text=True, env=env, timeout=60).stdout
    lim = limits.parse(out)
    assert lim.default_partition == "shared" and lim.default_qos == "normal" and lim.default_account == "ab12"
    assert lim.qos_jobs == {"normal": {"running": 32, "submitted": 64}}
    assert lim.account_jobs == {"ab12": {"running": 4, "submitted": 50}} and lim.billing_max == "all"
    assert lim.rules["shared"] == {"MaxNodes": "1"} and lim.gres
    assert not [p for p in tmp_path.iterdir() if p.name not in ("bin", "here")]  # its folder of answers is gone


def test_the_answers_never_go_in_a_folder_of_a_known_name(tmp_path):
    """With a TMPDIR that isn't there mktemp fails, and the answers went in /tmp/hpchub-limits-<pid>, made with
    mkdir -p: another user of the login node could make that folder first, with links in it to your files, which the
    answers would then write over. Now the folder is always a new one of mktemp's (in your home folder then)."""
    import os
    import shutil
    import subprocess
    import sys
    if not shutil.which("bash") or sys.platform == "win32":
        import pytest
        pytest.skip("needs a Unix bash")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    made = tmp_path / "mkdir.log"
    stubs = {  # mkdir only notes what it was asked: nothing is made in the real /tmp
        "mkdir": f'printf "%s\\n" "$*" >> {made}',
        "sinfo": 'case "$*" in *%G*) echo "gpu|gpu:a100:4";; *) echo "shared*|2-00:00:00|128|249325";; esac',
        "sacctmgr": 'case "$*" in *defaultqos*) echo "ab12|normal|normal";; *defaultaccount*) echo ab12;; esac',
    }
    for name, body in stubs.items():
        (bin_ / name).write_text(f"#!/bin/bash\n{body}\n")
        (bin_ / name).chmod(0o755)
    home = tmp_path / "home" / "jdoe"
    home.mkdir(parents=True)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "USER": "jdoe", "HOME": str(home),
           "TMPDIR": str(tmp_path / "not-there")}
    out = subprocess.run(["bash", "-c", limits.FETCH], capture_output=True, text=True, env=env, timeout=30).stdout
    assert "hpchub-limits-" not in (made.read_text() if made.exists() else "")
    assert limits.parse(out).default_partition == "shared"  # answered all the same
    assert not list(home.iterdir())  # and its folder is gone


def test_a_queue_of_mixed_nodes_is_read_one_kind_at_a_time():
    """sinfo without -e sums a queue of 48-, 64-, 128- and 192-core nodes up as "48+": HPC Hub took that for 48 cores
    and refused 128-core jobs a queue could take (2026-12-14, a cluster's day queue)."""
    assert dict(limits.QUESTIONS)[""].startswith("sinfo -h -e ")
    L = limits.parse("day*|1-00:00:00|64|1014783\nday*|1-00:00:00|192|1523413\nday*|1-00:00:00|128|2305024\n"
                     "day*|1-00:00:00|48|376832\nweek|7-00:00:00|128|2305024\n")
    assert L.cores["day"] == 192 and L.memory_gb["day"] == 2251 and L.default_partition == "day"
