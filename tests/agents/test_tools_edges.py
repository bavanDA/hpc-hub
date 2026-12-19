"""Agent tools on odd clusters: Claude's settings.json in shapes Claude doesn't write (the Permissions page reads
them, so it must save them too), the permission rules as properties, and skills whose folders have odd names or
Windows line ends. Seeded random cases; the skills' shell lines run in bash on a made-up home."""

import json
import os
import random
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.agents import permissions as perms
from hpc_hub.agents import skills
from tests.helpers import CASES

posix = pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash runs the skills' lines")


@pytest.mark.parametrize("settings", [
    pytest.param('{"permissions": ["Bash(ls:*)"]}', id="permissions-a-list"),
    pytest.param('{"permissions": {"allow": [1, "Bash(ls:*)"]}}', id="allow-a-number"),
    pytest.param('{"hooks": []}', id="hooks-a-list"),
    pytest.param('{"hooks": {"PreToolUse": {}}}', id="pretooluse-an-object"),
    pytest.param('{"permissions": {"deny": null}}', id="deny-null"),
    pytest.param('{"permissions": {"allow": "Bash(ls:*)"}}', id="allow-a-string"),
    pytest.param('{"env": {"ANTHROPIC_API_KEY": "sk-test"}, "permissions": {}}', id="other-keys"),
])
def test_settings_the_permissions_page_reads_can_be_saved(settings):
    """test_agents_failures pins that these settings don't fail the page (2026-12-06); Save then writes our rules and
    keeps the rest of the file (apply: "rules and keys we don't manage are kept")."""
    p = perms.parse(settings, "")
    out = perms.apply(p)
    assert "Bash(ls:*)" in out["permissions"]["allow"] and "Bash(rm:*)" in out["permissions"]["deny"]
    assert sum("guard.py" in json.dumps(h) for h in out["hooks"]["PreToolUse"]) == 1
    assert out.get("env", {}) == json.loads(settings).get("env", {})


FOREIGN = ["Read(~/notes/**)", "WebFetch(domain:example.org)", "Bash(npm run test)", "Bash(git push --force:*)",
           "mcp__files__read", "Edit(./src/**)"]


def random_settings(rng: random.Random) -> dict:
    ours = [f"Bash({c}:*)" for c in rng.sample(sorted(perms.KNOWN) + ["my-tool", "hpchub"], rng.randint(0, 12))]
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/guard.py"}]}
    other_hook = {"matcher": "Edit", "hooks": [{"type": "command", "command": "~/bin/lint"}]}
    pre = rng.sample([hook, other_hook], rng.randint(0, 2))
    return {
        "env": {"ANTHROPIC_API_KEY": "sk-test"}, "model": rng.choice(["opus", "sonnet"]),
        "permissions": {"allow": rng.sample(ours + FOREIGN, len(ours) + rng.randint(0, 3)),
                        "deny": rng.sample(["Bash(rm:*)", "Read(~/.ssh/**)"], rng.randint(0, 2)),
                        "ask": rng.sample(["Bash(scancel:*)", "Bash(git push -f:*)", "Bash(curl:*)"],
                                          rng.randint(0, 3)),
                        **({"defaultMode": rng.choice(["acceptEdits", "plan"])} if rng.random() < 0.5 else {})},
        "hooks": {"PreToolUse": pre, "Stop": [other_hook]},
    }


def test_saving_permissions_keeps_what_isnt_ours_and_reads_back_the_same():
    """apply keeps the rules and keys HPC Hub doesn't manage, in their order; what is saved reads back as chosen
    (save_command writes guard.json from the same choices); saving twice changes nothing."""
    rng = random.Random(41)
    for case in range(CASES):
        settings = random_settings(rng)
        p = perms.parse(json.dumps(settings), "")
        p.allowed = set(rng.sample(sorted(p.allowed | perms.KNOWN), rng.randint(0, 10)))
        p.trash, p.accept_edits = rng.random() < 0.5, rng.random() < 0.5
        p.ask = set(rng.sample(perms.ASKS, rng.randint(0, 3)))
        out = perms.apply(p)
        allow, deny, ask = (out["permissions"][k] for k in ("allow", "deny", "ask"))
        foreign = [r for r in settings["permissions"]["allow"] if not perms.RULE.match(r)]
        assert [r for r in allow if not perms.RULE.match(r)] == foreign, case
        assert {r for r in allow if perms.RULE.match(r)} == {f"Bash({c}:*)" for c in p.allowed | ({"trash"} if p.trash
                                                                                                    else set())}, case
        assert deny.count("Bash(rm:*)") == int(p.trash), case
        assert [r for r in deny if r != "Bash(rm:*)"] == [r for r in settings["permissions"]["deny"]
                                                          if r != "Bash(rm:*)"], case
        assert ("Bash(scancel:*)" in ask) == ("scancel" in p.ask) and ("Bash(curl:*)" in ask) == \
            ("Bash(curl:*)" in settings["permissions"]["ask"]), case
        assert sum("guard.py" in json.dumps(h) for h in out["hooks"]["PreToolUse"]) == 1, case
        assert out["env"] == settings["env"] and out["model"] == settings["model"] and out["hooks"]["Stop"], case
        back = perms.parse(json.dumps(out), json.dumps({"trash": p.trash, "ask": sorted(p.ask)}))
        assert (back.allowed - {"trash"}, back.trash, back.ask, back.accept_edits) == \
            (p.allowed - {"trash"}, p.trash, p.ask, p.accept_edits), case
        assert perms.apply(back) == out, case


# --- skills --------------------------------------------------------------------------------------------------------

def scan(home: Path) -> list[skills.Skill]:
    out = subprocess.run(["bash", "-c", f"bash -c {shlex.quote(skills.SCAN)} _ \"$HOME\"/.claude/skills"],
                         capture_output=True, text=True, env={**os.environ, "HOME": str(home)}, timeout=60)
    return skills.parse(out.stdout, "claude")


def skill(home: Path, folder: str, text: str = "---\nname: {}\ndescription: Does a thing.\n---\nbody\n") -> Path:
    where = home / ".claude" / "skills" / folder
    where.mkdir(parents=True)
    (where / "SKILL.md").write_bytes(text.format(folder).encode())
    return where


ODD = ["two words", "it's", 'say "hi"', "$HOME", "a;b", "-rf", "caf\u00e9", "\u4e2d\u6587", "*", "x&y"]


@posix
@pytest.mark.parametrize("folder", ODD)
def test_a_skill_with_an_odd_folder_name_lists_as_itself_and_remove_takes_only_it(tmp_path, folder):
    """feature-test-plan A9: "skill names with .." and odd names; Remove (skills.remove_command) takes exactly the
    skill you picked, never a neighbour or the skills folder."""
    skill(tmp_path, folder)
    keep = skill(tmp_path, "tdd")
    [found] = [s for s in scan(tmp_path) if s.folder == folder]
    assert found.path == str(tmp_path / ".claude" / "skills" / folder) and found.name == folder
    res = subprocess.run(["bash", "-c", skills.remove_command(found)], env={**os.environ, "HOME": str(tmp_path)})
    assert res.returncode == 0
    assert not (tmp_path / ".claude" / "skills" / folder).exists() and (keep / "SKILL.md").exists()


@posix
@pytest.mark.parametrize("folder", ODD)
def test_installing_a_skill_with_an_odd_folder_name_copies_it_there(tmp_path, folder):
    """skills.install_command: "Copy each skill folder into each agent's skills folder (replacing an older copy)"."""
    src = tmp_path / "repo" / folder
    src.mkdir(parents=True)
    (src / "SKILL.md").write_text("---\nname: x\n---\n")
    (tmp_path / ".codex" / "skills" / folder).mkdir(parents=True)
    (tmp_path / ".codex" / "skills" / folder / "old.md").write_text("an older copy")
    line = skills.install_command([skills.Skill(str(src), "x")], ["claude", "codex"])
    assert subprocess.run(["bash", "-c", line], env={**os.environ, "HOME": str(tmp_path)}).returncode == 0
    for target in (".claude", ".codex"):
        there = tmp_path / target / "skills" / folder
        assert sorted(p.name for p in there.iterdir()) == ["SKILL.md"], target


@posix
@pytest.mark.parametrize("neighbour, folder", [("notes", "notes|old"), ("backslash", "back\\slash")])
@pytest.mark.xfail(strict=True, reason="skills.SCAN hands the folder to awk -v, which reads backslash escapes "
                   "('back\\slash' becomes 'backslash'), and prints path|name|description, which parse splits on the "
                   "first | ('notes|old' becomes 'notes'): the folder is listed as its neighbour, so Remove on it "
                   "deletes the neighbour, and the real folder is never listed")
def test_a_skill_folder_with_a_bar_or_backslash_lists_as_itself(tmp_path, neighbour, folder):
    skill(tmp_path, neighbour)
    skill(tmp_path, folder)
    assert sorted(s.path for s in scan(tmp_path)) == sorted(str(tmp_path / ".claude" / "skills" / f)
                                                            for f in (neighbour, folder))


@posix
@pytest.mark.xfail(strict=True, reason="skills.SCAN's awk takes a first line that isn't exactly '---' as no front "
                   "matter, so a SKILL.md with Windows line ends ('---\\r') is never listed: the catalog's own files "
                   "on a Windows checkout (no eol attribute for them in .gitattributes, core.autocrlf), sent by "
                   "skills.install_local, never show as added")
def test_a_skill_file_with_windows_line_ends_lists_as_added(tmp_path):
    skill(tmp_path, "tdd", "---\r\nname: tdd\r\ndescription: Test first.\r\n---\r\nbody\r\n")
    [found] = scan(tmp_path)
    assert (found.folder, found.name, found.description) == ("tdd", "tdd", "Test first.")


@posix
def test_a_skill_whose_name_or_description_holds_a_bar_lists_as_written(tmp_path):
    """Sibling of H27: parse split path|name|description on the first two bars, so a name with a bar cut the
    description and shifted it into the name."""
    skill(tmp_path, "pipes", "---\nname: a|b\ndescription: grep x | wc -l\n---\nbody\n")
    [found] = scan(tmp_path)
    assert (found.folder, found.name, found.description) == ("pipes", "a|b", "grep x | wc -l")


@posix
def test_a_skill_folder_with_a_line_break_never_lists_as_another(tmp_path):
    """Sibling of H27: a folder name holding a line break split into two lines; it can't be named safely, so it
    is left out, and its neighbour lists as itself."""
    skill(tmp_path, "notes")
    skill(tmp_path, "notes\n/etc|x|y")
    assert [s.path for s in scan(tmp_path)] == [str(tmp_path / ".claude" / "skills" / "notes")]


def test_the_apps_skill_catalog_reads_the_same_with_windows_line_ends(tmp_path):
    """skills.front_matter (the catalog on this computer) takes CRLF, as Claude's own SKILL.md reader does."""
    for f in sorted(skills.CATALOG.glob("*/SKILL.md")):
        (tmp_path / f.parent.name).mkdir()
        (tmp_path / f.parent.name / "SKILL.md").write_bytes(f.read_bytes().replace(b"\n", b"\r\n"))
    crlf = [(s.name, s.description) for s in skills.catalog(tmp_path)]
    assert crlf == [(s.name, s.description) for s in skills.catalog()] and all(d for _, d in crlf)
