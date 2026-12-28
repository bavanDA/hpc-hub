import subprocess

import pytest

from hpc_hub.agents import skills


def test_scan_and_parse(tmp_path):
    a = tmp_path / ".claude/skills/tdd"
    a.mkdir(parents=True)
    (a / "SKILL.md").write_text('---\nname: tdd\ndescription: "Test first."\n---\nbody\n')
    b = tmp_path / ".claude/skills/synced/x/docs"
    b.mkdir(parents=True)
    (b / "SKILL.md").write_text("---\nname: docs\ndescription: Docs.\n---\n")
    (tmp_path / ".claude/skills/notes").mkdir()
    (tmp_path / ".claude/skills/notes/SKILL.md").write_text("no front matter\n")
    out = subprocess.run(["bash", "-c", skills.SCAN, "_", str(tmp_path / ".claude/skills")],
                         capture_output=True, text=True).stdout
    got = {s.name: s for s in skills.parse(out, "claude")}
    assert set(got) == {"tdd", "docs"}
    assert got["tdd"].description == "Test first." and not got["tdd"].managed and got["tdd"].folder == "tdd"
    assert got["docs"].managed


@pytest.mark.parametrize("field", ["name", "description"])
@pytest.mark.parametrize("said", [b"useful\0/\0paper", b"useful\0/etc\0paper\0", b"\0", b"a\0b"])
def test_what_a_skill_says_makes_no_other_entry(tmp_path, field, said):
    base = tmp_path / "skills"
    for folder in ("a", "b", "c"):
        (base / folder).mkdir(parents=True)
        (base / folder / "SKILL.md").write_bytes(b"---\nname: %s\ndescription: Does it.\n---\n" % folder.encode())
    text = {"name": b"b", "description": b"Does it.", field: said}
    (base / "b/SKILL.md").write_bytes(b"---\nname: %s\ndescription: %s\n---\n" % (text["name"], text["description"]))
    out = subprocess.run(["bash", "-c", skills.SCAN, "_", str(base)], capture_output=True, text=True).stdout
    assert [s.path for s in skills.parse(out, "claude")] == [str(base / x) for x in "abc"]


@pytest.mark.parametrize("path", ["/", "", "/r/..", "/r/.", ".."])
def test_the_skills_folder_itself_is_never_a_skill(path):
    sk = skills.Skill(path, "x", target="claude")
    with pytest.raises(ValueError, match="no skill"):
        skills.install_command([sk], ["claude"])
    with pytest.raises(ValueError, match="no skill"):
        skills.remove_command(sk)


def test_commands():
    sk = skills.Skill("/r/skills/engineering/tdd", "tdd", target="claude")
    cmd = skills.install_command([sk], ["claude", "codex"])
    assert 'cp -r /r/skills/engineering/tdd "$HOME"/.claude/skills/tdd' in cmd and ".codex/skills/tdd" in cmd
    assert skills.remove_command(sk) == 'rm -rf "$HOME"/.claude/skills/tdd'
    with pytest.raises(ValueError):
        skills.remove_command(skills.Skill("/h/.claude/skills/synced/x", "x", target="claude", managed=True))
    assert skills.repo_folder("https://github.com/mattpocock/skills.git").endswith("github.com-mattpocock-skills")


def test_catalog_ships_with_the_app():
    got = {sk.name: sk for sk in skills.catalog()}
    assert {"tdd", "diagnosing-bugs", "code-review"} <= set(got)
    assert all(sk.description for sk in got.values())
    assert skills.front_matter('---\nname: x\ndescription: "Do y."\n---\nbody') == {"name": "x", "description": "Do y."}
    assert skills.front_matter("no header") == {}
