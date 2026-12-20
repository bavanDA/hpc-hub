"""The cluster's side of Run on several clusters: the hpchub command in ~/.local/bin, which agents use to reach the
other clusters through HPC Hub (mailbox.py), and the skill that tells Claude and Codex how to use it."""

import base64
from pathlib import Path

from ..agents.skills import TARGETS
from ..core import bundled
from ..core.text import t

HERE = Path(__file__).parent
COMMAND = HERE / "hpchub"
SKILL = HERE / "skill" / "SKILL.md"
BIN = ".local/bin/hpchub"
SKILL_FOR = ("claude", "codex")  # the agents a run's chat and its watchers use
BUTTON = "{clusters_button}"  # in SKILL.md: the chat's Clusters button, by the words the app shows on it


def _put(path: str, text: str, mode: str = "") -> str:
    """Write the file only when it differs, so a second start changes nothing (as job_size does)."""
    data = base64.b64encode(text.encode()).decode()
    f = f'"$HOME"/{path}'
    keep = f"chmod {mode} {f}.new && " if mode else ""
    return (f"echo {data} | base64 -d > {f}.new && "
            f"{{ cmp -s {f}.new {f} && rm -f {f}.new || {{ {keep}mv {f}.new {f}; }}; }}")


def command_line() -> str:
    """Puts hpchub (or a newer copy) in ~/.local/bin."""
    return " && ".join(['mkdir -p "$HOME/.local/bin"', _put(BIN, bundled.read_text(COMMAND), "+x")])


def skill_text() -> str:
    """SKILL.md as the agents get it: the button named as the app names it (en.json), so the two never differ."""
    return bundled.read_text(SKILL).replace(BUTTON, str(t("terminals.chat.runClusters.button")))


def skill_line() -> str:
    """Puts the hpchub skill in the agents' skills folders (agents/skills.py TARGETS): always Claude's and Codex's,
    which a run's chat and watchers use; the others' only where that agent is set up (its folder in ~ is there)."""
    text = skill_text()
    steps = []
    for agent in TARGETS:
        folder = f"{TARGETS[agent][1]}/hpchub"
        put = f'mkdir -p "$HOME"/{folder} && {_put(f"{folder}/SKILL.md", text)}'
        if agent not in SKILL_FOR:
            put = f'if [ -d "$HOME"/{TARGETS[agent][1].split("/")[0]} ]; then {put}; fi'
        steps.append(put)
    return " && ".join(steps)


def install_line() -> str:
    return f"{command_line()} && {skill_line()}"
