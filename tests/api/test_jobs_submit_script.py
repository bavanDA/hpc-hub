"""Tests for jobs.submit_script (writing a composed Slurm script and submitting it)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from hpc_hub.api.methods import jobs as jobs_api
from hpc_hub.compute.slurm import SlurmError


def _fake_hub(monkeypatch):
    ssh = MagicMock()
    session = SimpleNamespace(ssh=ssh)
    hub = SimpleNamespace(connected=lambda cluster: session)
    monkeypatch.setattr(jobs_api, "hub", lambda: hub)
    return ssh


def test_submit_script_writes_normalizes_and_submits(monkeypatch):
    ssh = _fake_hub(monkeypatch)
    written: list[tuple[str, bytes]] = []
    dirs: list[str] = []
    submitted: list[str] = []

    monkeypatch.setattr(jobs_api.remote_fs, "expand",
                        lambda _ssh, p: "/home/alice" + p[1:] if p.startswith("~") else p)
    monkeypatch.setattr(jobs_api.remote_fs, "mkdir", lambda _ssh, d: dirs.append(d))
    monkeypatch.setattr(jobs_api.remote_fs, "write_bytes", lambda _ssh, p, data: written.append((p, data)))
    monkeypatch.setattr(jobs_api.sbatch, "submit_file", lambda _ssh, p: (submitted.append(p), "987654")[1])

    res = jobs_api.submit_script("wulver", "~/runs/", "train.sh", "#!/bin/bash\r\n#SBATCH --cpus-per-task=4\r\necho hi")

    assert res == {"job_id": "987654", "path": "/home/alice/runs/train.sh"}
    assert dirs == ["/home/alice/runs"]
    assert written == [("/home/alice/runs/train.sh", b"#!/bin/bash\n#SBATCH --cpus-per-task=4\necho hi\n")]
    assert submitted == ["/home/alice/runs/train.sh"]
    assert ssh is not None


@pytest.mark.parametrize("bad_name", ["", "   ", "../evil.sh", "sub/job.sh", r"sub\job.sh", ".", "..", "a\x00b.sh"])
def test_submit_script_rejects_bad_names(monkeypatch, bad_name):
    _fake_hub(monkeypatch)
    with pytest.raises(ValueError):
        jobs_api.submit_script("wulver", "~", bad_name, "#!/bin/bash\necho ok\n")


def test_submit_script_rejects_empty_script(monkeypatch):
    _fake_hub(monkeypatch)
    with pytest.raises(ValueError):
        jobs_api.submit_script("wulver", "~", "job.sh", "   \r\n  ")


def test_submit_script_translates_slurm_error(monkeypatch):
    _fake_hub(monkeypatch)
    monkeypatch.setattr(jobs_api.remote_fs, "expand", lambda _ssh, p: "/home/alice")
    monkeypatch.setattr(jobs_api.remote_fs, "mkdir", lambda _ssh, _d: None)
    monkeypatch.setattr(jobs_api.remote_fs, "write_bytes", lambda _ssh, _p, _b: None)

    def fail(_ssh, _p):
        raise SlurmError("sbatch: error: Invalid account")

    monkeypatch.setattr(jobs_api.sbatch, "submit_file", fail)
    with pytest.raises(ValueError, match="Invalid account"):
        jobs_api.submit_script("wulver", "~", "job.sh", "#!/bin/bash\necho hi\n")
