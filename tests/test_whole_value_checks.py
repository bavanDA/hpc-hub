"""The checks on names and ids that go into paths, job names and commands look at the whole value: re.match with a
pattern ending in $ also takes the value with a newline after it."""

import pytest

from hpc_hub.api.methods import vscode
from hpc_hub.backup import agent as backup_agent
from hpc_hub.backup import scan
from hpc_hub.code.asks import model as asks
from hpc_hub.latex import git_shell
from hpc_hub.latex.assist import run as assist
from hpc_hub.multirun import mailbox, plan

GOOD = {
    "backup id": (scan.check_id, "20261219-101010-ab12"),
    "ask id": (asks.check_id, "20261219-101010-ab12"),
    "assist job": (assist.check_id, "ab12cd34"),
    "git version": (git_shell.rev, "main"),
    "request id": (mailbox.waiting_command, "r_42"),
    "answer id": (lambda rid: mailbox.answer_command(rid, {}), "r_42"),
    "tunnel": (lambda name: vscode.vscode_open(name, target="browser"), "jdoe-laptop"),
}


@pytest.mark.parametrize("what", GOOD)
def test_a_value_with_a_newline_after_it_is_refused(what):
    check, value = GOOD[what]
    check(value)
    with pytest.raises(Exception):  # noqa: B017 - each check says it its own way (ValueError, GitError)
        check(value + "\n")


def test_a_backup_glob_with_a_newline_after_it_is_dropped():
    assert backup_agent._safe_glob("*.h5") == "*.h5"
    assert backup_agent._safe_glob("*.h5\n") == ""


def test_a_multirun_job_named_with_a_newline_after_it_is_refused():
    checks = []
    assert plan._valid_jobs([{"name": "train\n", "mem": "4G", "cpus": 1}], checks) == [] and not checks[0]["ok"]
