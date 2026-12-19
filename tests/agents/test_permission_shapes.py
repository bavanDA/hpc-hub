"""Claude's settings.json and HPC Hub's guard.json in shapes neither writes (a hand edit, another tool): the
Permissions page opens on them, reads them as the file means, and the guard hook on the cluster still guards.
VA-pm1, VA-pm2 (variant analysis of H26), and the guard hook's own reading of guard.json (a sibling)."""

import json
import subprocess
import sys

import pytest

from hpc_hub.agents import permissions as perms

HOOKED = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                  "command": f"python3 ~/{perms.GUARD}"}]}]}}


@pytest.mark.parametrize("allow", [5, True, "Bash(ls:*)", {"Bash(ls:*)": 1}, None])
def test_an_allow_list_of_another_shape_still_opens_the_page(allow):
    """VA-pm1: "allow": 5 raised TypeError ('int' object is not iterable) and the page didn't open."""
    p = perms.parse(json.dumps({"permissions": {"allow": allow}, **HOOKED}), "")
    assert p.allowed <= {"ls"}
    if allow == "Bash(ls:*)":  # one rule written as a string: the rule it names
        assert p.allowed == {"ls"}


@pytest.mark.parametrize("ask, means", [(5, set()), ("scancel", {"scancel"}), (None, set()),
                                        ({"scancel": True}, set()), (["scancel", 3, "nope"], {"scancel"})])
def test_a_guard_ask_that_is_not_a_list_reads_as_the_file_means(ask, means):
    """VA-pm2: "ask": "scancel" became {'s','c','a','n','e','l'} (Ask before scancel showed off); "ask": 5 failed."""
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
    """Sibling of VA-pm2 in guard_files/guard.py: it walked the string's letters, so scancel ran without asking."""
    assert _guard(tmp_path, '{"trash": true, "ask": "scancel"}', "scancel 12") == "ask"


@pytest.mark.parametrize("conf", ["[]", "5", '"scancel"', "null"])
def test_a_guard_json_that_isnt_an_object_keeps_the_safe_defaults(tmp_path, conf):
    """guard.json that is valid JSON but no object: .get failed, the hook crashed, and Claude went on unguarded."""
    assert _guard(tmp_path, conf, "rm -rf build") == "deny"
    assert _guard(tmp_path, conf, "scancel 12") == "ask"
