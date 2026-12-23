"""The newest asks and where each one stands."""

import json
import posixpath
from dataclasses import dataclass

from ...core.text import t
from .model import ROOT, UNKEPT, check_id

STATES = ("starting", "waiting_for_node", "running", "done", "failed", "cancelled")
LIST_SEP = "\x1e"
STOPPING = "stopping"  # said of one that still ran after Stop asked for seconds (then.json: how its files stood)


def list_command(limit: int = 30, ask_id: str = "") -> str:
    """meta.json and state of the newest asks (or only ask_id), separated by LIST_SEP."""
    pick = f"echo {check_id(ask_id)}/" if ask_id else f"ls -1d */ 2>/dev/null | sort -r | head -n {int(limit)}"
    # plain files only
    return (f'cd "$HOME"/{ROOT} 2>/dev/null && {pick} | '
            f"while read -r d; do d=${{d%/}}; s=; is() {{ [ -f \"$d/$1\" ] && [ ! -L \"$d/$1\" ]; }}; "
            f"is meta.json || continue; cat \"$d/meta.json\"; "
            f"printf '\\n{LIST_SEP}'; ! is state || s=$(cat \"$d/state\"); [ \"$s\" != running ] || "
            f"! is then.json || s={STOPPING}; echo \"$s\"; "
            f"! is log || tail -n 1 \"$d/log\" | cut -c1-200; "
            f"printf '\\n{LIST_SEP}\\n'; done")


@dataclass
class Status:
    id: str
    state: str
    kind: str
    agent: str
    path: str
    started: float
    detail: str


def detail(state: str, agent_name: str, path: str, last_line: str = "") -> str:
    name = posixpath.basename(path.rstrip("/")) or path
    return {
        "starting": t("backend.code.ask.starting"),
        "waiting_for_node": t("backend.code.ask.waitingForNode"),
        "running": t("backend.code.ask.reading", agent=agent_name, file=name),
        STOPPING: t("backend.code.ask.stopping", agent=agent_name),
        "done": t("backend.code.ask.ready"),
        "failed": t("backend.code.ask.failedWhy", why=last_line) if last_line.strip() else t("backend.code.ask.failed"),
        "cancelled": t("backend.code.ask.stopped"),
    }.get(state, state)


def status_of(meta: dict, state: str, last_line: str = "") -> Status:
    said = state.strip() if state.strip() in (*STATES, STOPPING) else "failed"
    state = "running" if said == STOPPING else said
    return Status(meta.get("id", ""), state, meta.get("kind", "free"), meta.get("agent", ""), meta.get("path", ""),
                  float(meta.get("started", 0)), detail(said, meta.get("agent_name") or t("backend.code.ask.theAgent"),
                                                        meta.get("path", ""), last_line.strip()))


def parse_list(text: str) -> list[Status]:
    out, parts = [], text.split(LIST_SEP)
    for i in range(0, len(parts) - 1, 2):
        try:
            meta = json.loads(parts[i].strip())
        except ValueError:  # quiet: a run still being set up: listed next time
            continue
        state, _, last = parts[i + 1].lstrip("\n").partition("\n")
        if state.strip() == UNKEPT:  # the log may be on the full disk too
            state, last = "failed", t("backend.code.ask.unkept")
        out.append(status_of(meta, state, last if state.strip() == "failed" else ""))
    return out
