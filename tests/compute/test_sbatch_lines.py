"""Every batch script HPC Hub writes gives sbatch each option whole, the way salloc gets it: an extra option with
a space was split by sbatch ("Invalid directive found in batch script")."""

import pytest

from hpc_hub.agents import catalog, schedules
from hpc_hub.backup import copy, remind, scan
from hpc_hub.backup.model import Purge
from hpc_hub.compute import sbatch
from hpc_hub.core.config import AgentSettings, ComputeProfile

PURGE = Purge(days=30, basis="mtime")
ID = scan.new_id()
SCHEDULE = remind.schedule("/scratch/jdoe", PURGE, "wulver")
WRITERS = {
    "sbatch": lambda p: sbatch.batch_script(p, "hpc-hub-x", "true"),
    "backup scan": lambda p: scan.script(ID, "/scratch/jdoe", PURGE, 14, p),
    "backup copy": lambda p: copy.script("dry", ID, "/scratch/jdoe", "/project/jdoe", "", "h", p),
    "weekly check": lambda p: remind.scheduled_script(SCHEDULE, p),
    "agent schedule": lambda p: schedules.script(SCHEDULE, catalog.CLAUDE, AgentSettings(), p),
}


@pytest.mark.parametrize("writer", WRITERS)
def test_an_option_with_a_space_is_one_sbatch_option(writer):
    text = str(WRITERS[writer](ComputeProfile(extra_args="--comment='my run' --exclusive")))
    assert '#SBATCH "--comment=my run"\n' in text and "#SBATCH --exclusive\n" in text


NEWLINE = pytest.mark.xfail(strict=True, reason="L10: directive() quotes spaces, quotes, # and \\ but leaves a newline "
                            "inside the quotes, and checked() looks at extra_args for balanced quotes only, so a "
                            "newline in an extra option (clusters.toml written by hand, or a settings backup restored) "
                            "puts a line of its own between the #SBATCH lines: bash runs it and sbatch stops reading "
                            "options there")


def header(text: str) -> list[str]:
    """The script's lines up to its first blank one: the shebang and the #SBATCH lines."""
    return text.split("\n\n")[0].splitlines()


@NEWLINE
@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("extra", ["--comment='a\nhostname'", "--comment=\"a\nsleep 9\""])
def test_an_extra_option_with_a_line_break_never_leaves_its_sbatch_line(writer, extra):
    try:
        text = str(WRITERS[writer](ComputeProfile(extra_args=extra)))
    except ValueError:  # SlurmError is one: refusing it is right too
        return
    assert all(ln.startswith(("#!", "#SBATCH")) for ln in header(text)), header(text)


@NEWLINE
def test_a_hand_written_extra_option_with_a_newline_is_refused_before_sbatch(tmp_path):
    """The variant analysis' case (V-c1): clusters.toml as a hand edit or a restored backup can hold it."""
    from hpc_hub.compute import slurm_args
    from hpc_hub.compute.slurm import SlurmError
    from hpc_hub.core import config
    cid = config.default_clusters()[0].id
    f = tmp_path / "clusters.toml"
    f.write_text(f'[clusters.{cid}.profile]\nextra_args = "--comment=\'a\\nhostname\'"\n')
    p = next(c for c in config.load(f) if c.id == cid).profile
    with pytest.raises(SlurmError, match="one line"):
        slurm_args.checked(p)


@NEWLINE
@pytest.mark.parametrize("name", ["hpc-hub-x\nhostname", "hpc-hub-x\r"])
def test_a_job_name_with_a_line_break_never_leaves_its_sbatch_line(name):
    """Sibling: sbatch.batch_script wrote --job-name and --output without directive()."""
    try:
        text = sbatch.batch_script(ComputeProfile(), name, "true")
    except ValueError:
        return
    assert all(ln.startswith(("#!", "#SBATCH")) for ln in header(text)), header(text)
