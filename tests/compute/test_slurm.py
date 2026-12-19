import re
from pathlib import Path

from hpc_hub.compute import job_log, salloc, sbatch, slurm, slurm_args
from hpc_hub.core.config import ComputeProfile


def test_salloc_command():
    p = ComputeProfile(cpus=4, mem_gb=16, time="04:00:00", partition="general",
                       account="pi_x", qos="standard", gpus=1, extra_args="--constraint='a b'")
    cmd = salloc.salloc_command(p)
    assert cmd.startswith("salloc --no-shell --job-name=hpc-hub --nodes=1 --ntasks=1 --cpus-per-task=4 --mem=16G")
    assert "--partition=general --account=pi_x --qos=standard --gres=gpu:1" in cmd
    assert cmd.endswith("'--constraint=a b'")


def test_validate():
    assert slurm_args.validate(ComputeProfile()) == []
    bad = ComputeProfile(cpus=0, time="soon", partition="x; rm -rf ~", extra_args="'")
    assert len(slurm_args.validate(bad)) == 4


def test_job_regex():
    m = salloc.JOB_RE.search("salloc: Granted job allocation 123456")
    assert m.group(1) == "Granted" and m.group(2) == "123456"
    assert salloc.JOB_RE.search("salloc: Pending job allocation 9").group(2) == "9"


def test_pick_reusable():
    J = slurm.Job
    jobs = [J("10", "hpc-hub", "n1", "devel"), J("12", "bash", "n2", "devel"), J("11", "claude", "n3", "devel")]
    assert slurm.pick_reusable(jobs, "devel").job_id == "11"
    assert slurm.pick_reusable(jobs[:2], "devel").job_id == "10"
    assert slurm.pick_reusable([], "devel") is None


def test_batch_script():
    p = ComputeProfile(cpus=16, mem_gb=64, time="12:00:00", partition="general", qos="standard", gpus=1)
    s = sbatch.batch_script(p, "hpc-hub-vscode", "code tunnel")
    lines = s.splitlines()
    assert lines[0] == "#!/bin/bash -l"
    for want in ("#SBATCH --job-name=hpc-hub-vscode", "#SBATCH --output=hpc-hub-vscode-%j.out",
                 "#SBATCH --cpus-per-task=16", "#SBATCH --mem=64G", "#SBATCH --time=12:00:00",
                 "#SBATCH --partition=general", "#SBATCH --qos=standard", "#SBATCH --gres=gpu:1"):
        assert want in lines
    assert lines[-1] == "code tunnel"


def test_follow_log_is_valid_shell():
    import subprocess
    assert subprocess.run(["bash", "-n", "-c", job_log.follow_log("123")]).returncode == 0


def test_tunnel_link(tmp_path):
    import subprocess
    log = tmp_path / "vs.out"
    log.write_text("x\n  Open:  https://vscode.dev/tunnel/n0042/mmfs1/home/jdoe\nmore\n")

    class Ssh:
        def run(self, cmd, timeout=60):
            cmd = cmd.replace(job_log.log_path("7"), f"echo {log}")
            return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        on_login = run
    assert job_log.tunnel_link(Ssh(), "7") == "https://vscode.dev/tunnel/n0042/mmfs1/home/jdoe"


def test_submit_a_script_from_its_folder(tmp_path, monkeypatch):
    import pytest

    from tests.helpers import LocalShell

    bin_dir, jobs = tmp_path / "bin", tmp_path / "home" / "proj"
    bin_dir.mkdir()
    jobs.mkdir(parents=True)
    (jobs / "run.sbatch").write_text("#!/bin/bash\n#SBATCH -t 1:00\n")
    fake = bin_dir / "sbatch"
    fake.write_text('#!/bin/bash\n[ -f "$2" ] || { echo "sbatch: no $2" >&2; exit 1; }\n'
                      'pwd > "$HOME/where"; echo "Submitted batch job 4242"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert sbatch.submit_file(LocalShell(), "~/proj/run.sbatch") == "4242"
    assert (tmp_path / "home" / "where").read_text().strip() == str(jobs)
    with pytest.raises(slurm.SlurmError, match="no run2"):
        sbatch.submit_file(LocalShell(), "~/proj/run2.sbatch")
    with pytest.raises(slurm.SlurmError, match="Open a job script"):
        sbatch.submit_file(LocalShell(), " ")


def test_only_hpc_hubs_own_jobs_are_ours():
    for name in ("hpc-hub", "hpc-hub-claude", "hpc-hub-codex", "hpc-hub-vscode"):
        assert slurm.is_ours(name), name
    for name in ("bash", "claude", "bench_b", "hpc-hubby", "my-hpc-hub", "HPC-HUB", ""):
        assert not slurm.is_ours(name), name


def _fake_squeue(tmp_path, monkeypatch, script):
    """A stand-in squeue on PATH, run for real in bash as the cluster's shell would."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "squeue"
    fake.write_text("#!/bin/bash\n" + script)
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")


def test_a_squeue_with_no_answer_is_never_read_as_an_empty_queue(tmp_path, monkeypatch):
    """The estimated start look adds `date` after squeue: squeue's failure must still raise. Read as "no job", a
    busy Slurm would end the wait as "left the queue" and put a second node request in the queue."""
    import subprocess

    import pytest

    from tests.helpers import LocalShell

    _fake_squeue(tmp_path, monkeypatch, 'echo "squeue: error: Socket timed out on send/recv" >&2; exit 1\n')
    with pytest.raises(subprocess.CalledProcessError):
        slurm.job_status(LocalShell(), "812345")
    with pytest.raises(subprocess.CalledProcessError):
        slurm.waiting_job(LocalShell())


def test_job_status_reads_the_estimated_start_and_a_job_that_left(tmp_path, monkeypatch):
    from tests.helpers import LocalShell

    _fake_squeue(tmp_path, monkeypatch, 'echo "PENDING|Priority|2026-12-16T21:15:00"\n')
    state, reason, start = slurm.job_status(LocalShell(), "812345")
    assert (state, reason) == ("PENDING", "Priority")
    assert start.startswith("2026-12-16T21:15:00") and start[-6] in "+-" and start[-3] == ":"
    (tmp_path / "bin" / "squeue").write_text('#!/bin/bash\necho "PENDING|None|N/A"\n')
    assert slurm.job_status(LocalShell(), "812345") == ("PENDING", "", "")
    (tmp_path / "bin" / "squeue").write_text(
        '#!/bin/bash\necho "slurm_load_jobs error: Invalid job id specified" >&2; exit 1\n')
    assert slurm.job_status(LocalShell(), "812345") == ("", "", "")


def test_normalize_start_takes_only_a_real_time():
    for empty in ("", "N/A", "Unknown", "None", "(null)", "  ", "Tomorr 10:00", "12:30:00"):
        assert slurm.normalize_start(empty, "-0500") == ""
    assert slurm.normalize_start("2026-12-16T21:15:00", "-0500") == "2026-12-16T21:15:00-05:00"
    assert slurm.normalize_start("2026-12-16T21:15:00", "") == "2026-12-16T21:15:00"
    assert slurm.normalize_start("2026-12-16T21:15:00", "EST") == "2026-12-16T21:15:00"


def test_the_app_and_the_backend_agree_on_which_jobs_are_still_on():
    ts = (Path(__file__).parents[2] / "app/src/components/jobs/states.ts").read_text()
    sets = {m[0]: set(re.findall(r"'([A-Z_]+)'", m[1])) for m in re.findall(r"export const (\w+) = new Set\(\[(.*?)\]",
                                                                             ts, re.S)}
    assert sets["WAITING"] | sets["ON_NODES"] == set(slurm.STILL_ON)
