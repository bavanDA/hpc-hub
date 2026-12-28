"""hpchub and its skill on the cluster: in ~/.local/bin and the agents' skills folders of a made-up home, by the same
shell line HPC Hub runs there, written only when they changed."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from hpc_hub.agents import notes, shipped, skills
from hpc_hub.multirun import install

pytestmark = pytest.mark.skipif(os.name != "posix", reason="a make-believe Linux cluster in bash")


def _sh(command, home):
    res = subprocess.run(["bash", "-c", command], env={**os.environ, "HOME": str(home)}, capture_output=True,
                         text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return res


def test_the_command_and_both_skills_go_into_the_home_folder(tmp_path):
    _sh(install.install_line(), tmp_path)
    tool = tmp_path / ".local/bin/hpchub"
    assert os.access(tool, os.X_OK) and tool.read_text() == install.COMMAND.read_text()
    for folder in (".claude/skills/hpchub", ".codex/skills/hpchub"):
        assert (tmp_path / folder / "SKILL.md").read_text() == install.skill_text()
    assert not list(tmp_path.rglob("*.new"))


def test_other_agents_get_the_skill_only_where_they_are_set_up(tmp_path):
    _sh(install.install_line(), tmp_path)
    assert not (tmp_path / ".cursor").exists() and not (tmp_path / ".gemini").exists()
    (tmp_path / ".cursor").mkdir()
    _sh(install.install_line(), tmp_path)
    assert (tmp_path / ".cursor/skills/hpchub/SKILL.md").read_text() == install.skill_text()
    assert not (tmp_path / ".gemini").exists()


def test_a_second_install_changes_nothing(tmp_path, monkeypatch):
    _sh(install.install_line(), tmp_path)
    tool = tmp_path / ".local/bin/hpchub"
    os.utime(tool, (1_000_000, 1_000_000))
    _sh(install.install_line(), tmp_path)
    assert tool.stat().st_mtime == 1_000_000
    tool.write_text("old")
    monkeypatch.setitem(shipped.SUMS, "hpchub", (*shipped.SUMS["hpchub"], hashlib.sha256(b"old").hexdigest()))
    _sh(install.install_line(), tmp_path)
    assert tool.read_text() == install.COMMAND.read_text() and os.access(tool, os.X_OK)


def test_the_skills_page_reads_the_skill(tmp_path):
    _sh(install.skill_line(), tmp_path)
    found = skills.parse(_sh(f"bash -c {skills.shlex.quote(skills.SCAN)} _ \"$HOME\"/.claude/skills", tmp_path).stdout)
    assert [s.name for s in found] == ["hpchub"] and "several" in found[0].description


def test_the_skill_says_ask_before_spending():
    text = install.skill_text()
    for op in ("hpchub clusters", "hpchub plan", "hpchub setup", "hpchub submit", "hpchub status", "hpchub notes",
               "hpchub stop"):
        assert op in text
    assert "ASK the user to rank the clusters" in text and "never run one the user has not agreed to" in text
    assert "—" not in text and "–" not in text


def test_every_agent_start_puts_the_command_there():
    ran = []

    class Ssh:
        def run(self, command, timeout=60, fast=None):
            ran.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")
    notes.prepare(Ssh())
    assert ".local/bin/hpchub.new" in ran[0]
    # its skill too: asked whether it can reach another cluster, a chat tried ssh (2026-12-13)
    assert ".claude/skills/hpchub/SKILL.md.new" in ran[0] and ".codex/skills/hpchub/SKILL.md.new" in ran[0]


def test_every_chat_hears_how_to_reach_the_other_clusters():
    note = notes.hub_note()
    assert "ssh or scp from here to one of them fails" in note and "`hpchub clusters`" in note
    assert "Copy to" in note
    assert "Use when the user asks whether you can reach or use another of their clusters" in install.skill_text()
    assert "Never ssh or scp to another cluster." in install.skill_text()


def test_the_spec_ships_them():
    spec = (Path(install.__file__).parents[2] / "packaging" / "backend.spec").read_text()
    assert 'one(PKG / "multirun" / "hpchub")' in spec and '*files(PKG / "multirun" / "skill")' in spec


def test_the_skill_names_the_turbo_button_as_the_app_does_and_uses_the_picks():
    from hpc_hub.core.text import t
    label = str(t("terminals.chat.runClusters.button"))
    text = install.skill_text()
    assert install.BUTTON in install.SKILL.read_text() and install.BUTTON not in text
    assert f"press the **{label}** button" in text
    assert '"picked"' in text and "Never ask the user to type ranks" in text
    assert "Use these clusters, in this order:" in text  # the line the button sends (picks.message)
    assert str(t("backend.multirun.picks.message", clusters="")).startswith("Use these clusters, in this order:")
    assert "<rank>. <name> [<id>] (account <account>; queue <partition>; priority <qos>; folder <folder>)." in text
    assert "; agent <Claude|Codex>" in text
