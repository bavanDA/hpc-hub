"""Claude's settings.json and HPC Hub's guard.json in shapes neither writes (a hand edit, another tool): the
Permissions page opens on them, reads them as the file means, and the guard hook on the cluster reads them the
same way."""

import json
import subprocess
import sys

import pytest

from hpc_hub.agents import permissions as perms

HOOKED = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                  "command": f"python3 ~/{perms.GUARD}"}]}]}}


@pytest.mark.parametrize("allow", [5, True, "Bash(ls:*)", {"Bash(ls:*)": 1}, None])
def test_an_allow_list_of_another_shape_still_opens_the_page(allow):
    """A number, a string or a list holding other values: the page opens with the text rules it holds."""
    p = perms.parse(json.dumps({"permissions": {"allow": allow}, **HOOKED}), "")
    assert p.allowed <= {"ls"}
    if allow == "Bash(ls:*)":  # one rule written as a string: the rule it names
        assert p.allowed == {"ls"}


@pytest.mark.parametrize("ask, means", [(5, set()), ("scancel", {"scancel"}), (None, set()),
                                        ({"scancel": True}, set()), (["scancel", 3, "nope"], {"scancel"})])
def test_a_guard_ask_that_is_not_a_list_reads_as_the_file_means(ask, means):
    """A single name reads as a list of that one name; anything else as none."""
    p = perms.parse(json.dumps(HOOKED), json.dumps({"ask": ask}))
    assert p.ask == means


@pytest.mark.parametrize("trash", [1, "yes", None])
def test_a_guard_trash_of_another_shape_reads_as_on(trash):
    """Only false turns the trash off: anything else the file holds keeps rm blocked (the safe side)."""
    assert perms.parse(json.dumps(HOOKED), json.dumps({"trash": trash})).trash


def _guard(tmp_path, conf_text: str, cmd: str) -> str:
    (tmp_path / "guard.py").write_text((perms.FILES / "guard.py").read_text())
    (tmp_path / "guard.json").write_text(conf_text)
    res = subprocess.run([sys.executable, str(tmp_path / "guard.py")],
                         input=json.dumps({"tool_input": {"command": cmd}}), capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"] if res.stdout else "pass"


def test_the_guard_hook_reads_a_single_ask_as_that_ask(tmp_path):
    """The hook on the cluster reads a single ask name as that one name."""
    assert _guard(tmp_path, '{"trash": true, "ask": "scancel"}', "scancel 12") == "ask"


@pytest.mark.parametrize("conf", ["[]", "5", '"scancel"', "null"])
def test_a_guard_json_that_isnt_an_object_keeps_the_safe_defaults(tmp_path, conf):
    """guard.json that is valid JSON but no object: the hook uses its defaults."""
    assert _guard(tmp_path, conf, "rm -rf build") == "deny"
    assert _guard(tmp_path, conf, "scancel 12") == "ask"
