"""The cluster's side of Run on several clusters: the hpchub command in ~/.local/bin, which agents use to reach the
other clusters through HPC Hub (mailbox.py), and the skill that tells Claude and Codex how to use it."""

from pathlib import Path

from ..agents import shipped
from ..agents.skills import TARGETS
from ..core.text import t

HERE = Path(__file__).parent
COMMAND = HERE / "hpchub"
SKILL = HERE / "skill" / "SKILL.md"
BIN = ".local/bin/hpchub"
SKILL_FOR = ("claude", "codex")  # the agents a run's chat and its watchers use
BUTTON = "{clusters_button}"  # in SKILL.md: the chat's Clusters button, by the words the app shows on it


def command_line() -> str:
    """Puts hpchub (or a newer copy) in ~/.local/bin."""
    return shipped.put("hpchub", COMMAND.read_text(encoding="utf-8"), "+x")


def skill_text() -> str:
    """SKILL.md as the agents get it: the button named as the app names it (en.json), so the two never differ."""
    return SKILL.read_text(encoding="utf-8").replace(BUTTON, str(t("terminals.chat.runClusters.button")))


def skill_line() -> str:
    """Puts the hpchub skill in the agents' skills folders (agents/skills.py TARGETS): always Claude's and Codex's,
    which a run's chat and watchers use; the others' only where that agent is set up (its folder in ~ is there)."""
    text = skill_text()
    steps = []
    for agent in TARGETS:
        put = shipped.put("skill", text, path=f"{TARGETS[agent][1]}/hpchub/SKILL.md")
        if agent not in SKILL_FOR:
            put = f'if [ -d "$HOME"/{TARGETS[agent][1].split("/")[0]} ]; then {put}; fi'
        steps.append(put)
    return " && ".join(steps)


def install_line() -> str:
    return f"{command_line()} && {skill_line()}"
