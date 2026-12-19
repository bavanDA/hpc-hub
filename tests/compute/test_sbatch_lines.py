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
