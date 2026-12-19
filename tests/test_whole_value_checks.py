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


# L12: checks the earlier fullmatch sweep missed took a value with a newline after it (re.match with a pattern
# ending in $, which matches before a last newline)


class _Read:
    def __init__(self):
        self.ran = []

    def read(self, cmd, timeout=None):
        self.ran.append(cmd)
        return type("Res", (), {"stdout": ""})()


def test_a_terminal_tab_job_id_with_a_newline_after_it_runs_no_command():
    """workspace._JOB: the tabs file on the cluster (any device writes it) names the job sacct is asked about."""
    from hpc_hub.terminals import workspace
    ssh = _Read()
    workspace.job_info(ssh, "123\n")
    assert not ssh.ran
    data = workspace.normal({"tabs": [{"session": "hpchub-term-1", "job": "123\n"}], "jobs": {"456\n": {}}})
    assert data["tabs"][0]["job"] != "123\n" and "456\n" not in data["jobs"]


@pytest.mark.parametrize("module", ["chat_codex", "chat_view", "chat_cursor"])
def test_a_chat_answer_key_with_a_newline_after_it_is_refused(module):
    import importlib
    mod = importlib.import_module(f"hpc_hub.agents.{module}")
    mod.key_command("hpchub-claude-1-abcdef12", "move:+1")
    with pytest.raises(ValueError):
        mod.key_command("hpchub-claude-1-abcdef12", "move:+1\n")


def test_a_restart_of_a_tab_whose_name_has_a_newline_after_it_is_refused(monkeypatch):
    """tools.AGENT_TAB: the tab's tmux name goes into the restart's tmux lines."""
    from hpc_hub.api.methods import tools

    def no_hub():
        raise LookupError("got past the check")
    monkeypatch.setattr(tools, "hub", no_hub)
    with pytest.raises(LookupError):
        tools.agent_restart("wulver", "hpchub-claude-1-abcdef12")
    with pytest.raises(ValueError):
        tools.agent_restart("wulver", "hpchub-claude-1-abcdef12\n")


def test_a_chat_id_with_a_newline_after_it_is_not_kept():
    """code/asks/result.chat_id_from_log: the id goes into the resume option of the next ask."""
    from hpc_hub.code.asks import result
    assert result.chat_id_from_log('{"session_id": "ab-12", "result": "ok"}') == ("ab-12", "ok")
    assert result.chat_id_from_log('{"session_id": "ab-12\\n", "result": "ok"}')[0] == ""


def test_the_cluster_side_agy_reader_checks_the_whole_tag():
    """chat_agy.SCRIPT runs on the cluster: its tag goes into a path it globs and opens."""
    import re

    from hpc_hub.agents import chat_agy
    line = next(ln for ln in chat_agy.SCRIPT.splitlines() if ln.startswith("tag = tag if "))
    for tag, kept in (("abcdef12", True), ("abcdef12\n", False), ("abcdef1", False)):
        got = {"tag": tag, "re": re}
        exec(line, got)  # the script's own check: \Z, as it may run on a Python 2 without fullmatch
        assert (got["tag"] == tag) is kept, repr(tag)


def test_a_schedule_time_with_a_newline_after_it_reads_as_the_time_without_it():
    """api/methods/schedules.clean strips the time before TIME_RE sees it, so '07:30\\n' is '07:30' there and no
    newline reaches the schedule: not a way in (L12 row's third check); it uses fullmatch now all the same."""
    from hpc_hub.api.methods import schedules
    s = schedules.clean({"name": "nightly", "task": "x", "time": "07:30\n", "days": [1]})
    assert s.time == "07:30"
    with pytest.raises(ValueError):
        schedules.clean({"name": "nightly", "task": "x", "time": "07:30\nx", "days": [1]})
