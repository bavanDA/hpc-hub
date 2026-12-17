"""A run's id comes from run.json on GitHub, which the agent on a cluster can write: it goes into the shell lines HPC
Hub runs on every cluster of the run (hpchub status, the Jobs page, the visits), so one that isn't a run id must never
reach a shell there, nor be listed."""

import subprocess
from types import SimpleNamespace

import pytest

from hpc_hub.multirun import ops, run_files

BAD = "r1$(touch PWNED)"


class Bash:
    """A cluster: the local bash with its own home folder."""

    def __init__(self, home):
        self.home = home

    def run(self, command, timeout=60):
        return subprocess.run(["bash", "-c", command], cwd=self.home, capture_output=True, text=True,
                              env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"}, timeout=timeout)


def _session(tmp_path):
    return SimpleNamespace(ssh=Bash(tmp_path), cfg=SimpleNamespace(id="wulver", name="Wulver"))


@pytest.mark.parametrize("act", [
    lambda s: ops.status({"wulver": s}, BAD, {"wulver": "~/proj"}),
    lambda s: ops.tidy(s, BAD, "wulver"),
    lambda s: ops.stop({"wulver": s}, {"id": BAD, "clusters": [{"id": "wulver"}]}, lambda line: None),
    lambda s: ops.set_cap(s, {"id": BAD, "clusters": [{"id": "wulver"}]}, "wulver", 5),
], ids=["status", "tidy", "stop", "set_cap"])
def test_a_forged_run_id_never_runs_on_a_cluster(tmp_path, act):
    s = _session(tmp_path)
    try:
        act(s)
    except (ValueError, RuntimeError):
        pass
    assert not (tmp_path / "PWNED").exists()


def test_a_run_whose_id_is_not_one_is_not_listed():
    out = ('@@RUN\n{"id": "r1; touch PWNED", "clusters": [], "jobs": []}\n'
           '@@RUN\n{"id": "r3fa91c", "created": 1, "clusters": [], "jobs": []}\n')
    ssh = SimpleNamespace(run=lambda cmd, timeout=60: subprocess.CompletedProcess([], 0, out, ""))
    assert [r["id"] for r in ops.runs(ssh, "~/proj")] == ["r3fa91c"]


@pytest.mark.parametrize("rid", ["r3fa91c", "tr1", "r000001"])
def test_real_run_ids_still_work(rid):
    assert rid in run_files.base(rid) and rid in run_files.sync_bin(rid) and run_files.folder(rid).endswith(rid)


@pytest.mark.parametrize("rid", [BAD, "", "-x", "../x", "a b", "r1'", "r1\n"])
def test_other_ids_are_refused(rid):
    for f in (run_files.base, run_files.sync_bin, run_files.folder):
        with pytest.raises(ValueError):
            f(rid)
