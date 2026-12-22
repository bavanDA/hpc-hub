"""The Chat view of a Claude or ChatGPT tab: the conversation read from the agent's own file, what waits on you read
from the screen, and answers sent as keys. Messages go in as one paste, like typing them. Which agent a tab has, and
the module that reads it, comes from its tmux name (agents/chat_agents.py says how to add one)."""

import time

from ...agents import agent_usage, chat_agents, chat_agy, chat_codex, chat_cursor, chat_view, codex_where
from ...core.text import t
from ...terminals import tmux
from ..hub import hub
from ..server import method

MODE_TRIES = 6  # Shift+Tab presses at most when switching the permission mode
CYCLE = ("ask", "edits", "plan", "auto")  # Shift+Tab's order; auto (or bypass) only when Claude offers it
MODE_WAIT = 4  # reads of the footer after a press before the next one (a node over ssh draws later)


@method("chat.read")
def read(cluster: str, session: str, file: str = "", offset: int = -1, since: float = 0, node: str = "") -> dict:
    """The conversation from offset on (-1: the end of it). since: after /clear or /resume, follow a newer file
    in the same folder. node: where the tab runs, for an agent read there (Antigravity's). {waiting: true} until
    the agent has written its file, with the folder it works in as cwd: Claude writes from your first message on, and
    a file pasted into that message goes to the folder too."""
    a = chat_agents.agent(session)
    ssh = hub().connected(cluster).ssh
    if a.on_node:
        got = a.module.read(ssh, session, file, offset, since, node=node)
    else:
        got = a.module.read(ssh, session, file, offset, since)
    if got.get("waiting") and not got.get("unknown") and not file:
        got["cwd"] = tmux.folder_of(ssh, session, node)
    return got


@method("chat.read_before")
def read_before(cluster: str, session: str, file: str, before: int) -> dict:
    """The piece of the conversation before the earliest line the view holds, when you scroll to its top:
    {start, trimmed, events, links}. Only an agent whose module reads back (Claude's) has more; the others answer
    start 0, and the view asks no further."""
    a = chat_agents.agent(session)
    fn = getattr(a.module, "read_before", None)
    if fn is None:
        return {"start": 0, "trimmed": False, "events": [], "links": []}
    return fn(hub().connected(cluster).ssh, session, file, before)


@method("chat.where")
def where(cluster: str, session: str, title: str = "") -> dict:
    """The chat of an agent tab, also once its session (or its job) ended: {chat_id, folder}, so
    Continue resumes it there (tools.agent_start). title: the tab's, which names a ChatGPT tab's folder."""
    ssh = hub().connected(cluster).ssh
    if session.startswith("hpchub-codex-"):
        return codex_where.where(ssh, session, title)
    if session.startswith("hpchub-agy-"):
        return chat_agy.where(ssh, session)
    if session.startswith("hpchub-cursor-"):
        return chat_cursor.where(ssh, session)
    return chat_view.where(ssh, session)


@method("chat.codex_models")
def codex_models(cluster: str) -> list[dict]:
    """ChatGPT's models and their reasoning levels, from Codex's own list on the cluster, for the Model menu."""
    return chat_codex.models(hub().connected(cluster).ssh)


@method("chat.agy_models")
def agy_models(cluster: str) -> list[dict]:
    """Antigravity's models and effort levels, from `agy models` on the cluster, for the Model and Effort menus."""
    return chat_agy.models(hub().connected(cluster).ssh)


@method("chat.cursor_models")
def cursor_models(cluster: str) -> list[dict]:
    """Cursor's models and effort levels, from `cursor-agent --list-models` on the cluster."""
    return chat_cursor.models(hub().connected(cluster).ssh)


@method("chat.agent_usage", slow=True)
def agent_usage_read(cluster: str, fresh: bool = False, agent: str = "") -> dict:
    """{agents, failed}: usage left for the AI agents on the cluster, from their own records; uses none of their limits.
    agent: only that one (the app asks for each by itself). fresh (a click on Usage): the numbers are asked of the
    agents' own programs now (`claude -p /usage`, `codex app-server`, `agy usage`, each in its own process)."""
    return agent_usage.read(hub().connected(cluster).ssh, fresh=bool(fresh), agent=agent)


@method("chat.screen")
def screen(cluster: str, session: str, node: str = "") -> dict:
    """What waits on you: {busy, mode, ask: {question, detail, options: [{key, label}], permission}}."""
    return chat_agents.agent(session).module.screen(hub().connected(cluster).ssh, session, node)


@method("chat.send")
def send(cluster: str, session: str, text: str, node: str = "") -> dict:
    """Your message to the agent, as one paste and Enter. What it has in its input box (a message Claude gave back
    when you stopped it, or one you went back to) is cleared first: the view showed it to you to edit, and your
    text replaces it. Refused, never lost, when the box isn't there: a question or a menu is open."""
    if not text.strip():
        raise ValueError(t("backend.terminals.nothingToSend"))
    s = hub().connected(cluster)
    ssh = s.ssh
    a = chat_agents.agent(session)
    now = a.module.screen(ssh, session, node)
    if now.get("gone"):
        raise RuntimeError(t("backend.chat.ended", agent=a.name))
    if not now.get("box"):
        if (now.get("ask") or {}).get("menu"):
            raise RuntimeError(t("backend.chat.menuOpenSend", agent=a.name, menu=now["ask"]["question"]))
        if now.get("ask"):
            raise RuntimeError(t("backend.chat.askingSomething", agent=a.name))
        if not now.get("ready"):
            hub().log(s, f"Chat: no input box on {a.name}'s screen ({now.get('shape', '')})")
            raise RuntimeError(t("backend.chat.stillStarting", agent=a.name))
    tmux.run(ssh, a.module.send_command(session, text, now.get("draft", ""), node))
    return {"replaced": bool(now.get("draft"))}


@method("chat.clear")
def clear(cluster: str, session: str, node: str = "") -> dict:
    """Empty the agent's input box, sending nothing: what was typed there in the terminal (a stray key, a Persian
    digit) or a message it gave back that you don't want. Nothing when the box is empty or not showing."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    now = a.module.screen(ssh, session, node)
    if not now.get("box") or not now.get("draft"):
        return {"cleared": False}
    tmux.run(ssh, a.module.clear_command(session, now["draft"], node))
    return {"cleared": True}


@method("chat.close_menu")
def close_menu(cluster: str, session: str, node: str = "") -> dict:
    """Esc on a menu of the agent's own the view can't answer (/auto-mode-setup, /config...), only while it shows:
    on an idle Claude a second Esc opens its rewind menu."""
    ssh = hub().connected(cluster).ssh
    m = chat_agents.agent(session).module
    if not ((m.screen(ssh, session, node).get("ask") or {}).get("menu")):
        return {"closed": False}
    tmux.run(ssh, m.key_command(session, "escape", node))
    return {"closed": True}


STOP_TRIES = 3  # Escs at most, while a panel of the agent's own takes them
STOP_LOOKS = 5  # looks at the screen after each, STOP_WAIT seconds apart
STOP_WAIT = 0.35


@method("chat.stop", slow=True)
def stop(cluster: str, session: str, node: str = "") -> dict:
    """Stop the agent (Esc) while it works. Nothing when it has already stopped: a second Esc on an idle Claude
    opens its rewind menu (Codex's goes back to an earlier message), which the view can't show. A side panel open over
    a working Codex may take the Esc for itself: still working after that, it gets another. stopped: the screen
    shows it."""
    ssh = hub().connected(cluster).ssh
    m = chat_agents.agent(session).module
    look = getattr(m, "look", m.screen)
    now = look(ssh, session, node)
    for _ in range(STOP_TRIES):
        if not now.get("busy"):
            break
        panel = _menu(now)
        tmux.run(ssh, m.key_command(session, "escape", node))
        for _look in range(STOP_LOOKS):
            time.sleep(STOP_WAIT)
            now = look(ssh, session, node)
            if not now.get("busy"):
                return {"stopped": not now.get("ask") or _menu(now)}  # a question that came up waits: not stopped
        if not panel:  # the agent itself got the Esc
            break
    return {"stopped": False}


def _menu(now: dict) -> bool:
    return bool((now.get("ask") or {}).get("menu"))


@method("chat.background")
def background(cluster: str, session: str, node: str = "") -> dict:
    """The shell command Claude runs now goes on in the background (Ctrl+B), so Claude can go on. Only while Claude
    offers it: at other times Ctrl+B means something else to Claude. Other agents' screens never offer it."""
    ssh = hub().connected(cluster).ssh
    m = chat_agents.agent(session).module
    now = m.screen(ssh, session, node)
    if now.get("background"):
        tmux.run(ssh, m.key_command(session, "background", node))
        return {"moved": True}
    return {"moved": False}


@method("chat.key", slow=True)
def key(cluster: str, session: str, key: str, node: str = "") -> dict:
    """Press an answer's key (a number, move:+N), escape, enter, or mode (Shift+Tab) in the session. An answer only
    while a question still shows: once it has gone, its number would be typed into the agent's box (2026-12-01:
    "111" there, from an answer pressed again while the Chat view was slow to show it)."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    m = a.module
    ask = m.screen(ssh, session, node).get("ask") if key.isdigit() or key.startswith("move:") else None
    if ask is None and (key.isdigit() or key.startswith("move:")):
        return {"pressed": False}
    if ask and key.startswith("move:") and any(o["key"] == key for o in ask.get("options") or []):
        if not _choose(ssh, a, session, node, ask, key):
            raise RuntimeError(t("backend.chat.answerNotTaken", agent=a.name))
        return {"pressed": True}
    tmux.run(ssh, m.key_command(session, key, node))
    return {"pressed": True}


CHOOSE_TRIES = 5  # times the arrows or Enter are pressed at most, until the question goes
CHOOSE_LOOKS = 6  # looks at the screen after each, CHOOSE_WAIT seconds apart, before pressing again
CHOOSE_WAIT = 0.25


def _choose(ssh, a, session: str, node: str, ask: dict, key: str) -> bool:
    """Answer a menu worked with the arrows: move the mark to the choice, see it there, then Enter, and see the
    question go. An agent that just drew its menu drops the first keys (2026-12-11 report: a new chat stuck on "Is
    this a project you trust?"), and with the arrow lost, Enter alone would take the marked "No, exit"."""
    at = next(i for i, o in enumerate(ask["options"]) if o["key"] == key)
    label, labels = ask["options"][at]["label"], [o["label"] for o in ask["options"]]
    now = ask
    for _ in range(CHOOSE_TRIES):
        options = now["options"]
        mine = next((o for o in options if labels.count(label) == 1 and o["label"] == label), None) \
            or (options[at] if len(options) == len(labels) else None)
        if not mine or not mine["key"].startswith("move:"):
            return False  # its choices are others now: pressing on could take the wrong one
        press = "enter" if mine["key"] == "move:+0" else "go:" + mine["key"][len("move:"):]
        tmux.run(ssh, a.module.key_command(session, press, node))
        for _look in range(CHOOSE_LOOKS):
            time.sleep(CHOOSE_WAIT)
            seen = a.module.screen(ssh, session, node).get("ask")
            if not seen or seen["question"] != ask["question"] or not seen.get("options"):
                return True
            if press == "enter" and seen.get("detail") != now.get("detail"):
                return True  # the same question about the next thing (Codex asks for each command)
            if [o["key"] for o in seen["options"]] != [o["key"] for o in options]:
                now = seen  # the mark moved
                break
    return False


@method("chat.mode", slow=True)
def mode(cluster: str, session: str, mode: str, node: str = "") -> dict:
    """Switch Claude's permission mode (ask, edits, plan, auto) as Shift+Tab does, checking the footer after each
    press. Some modes exist only when Claude was started with them; then it says so. Only Claude has these."""
    if mode not in ("ask", "edits", "plan", "auto"):
        raise ValueError(t("backend.chat.unknownMode", mode=mode))
    a = chat_agents.agent(session)
    if not a.modes:
        raise ValueError(t("backend.chat.noModes", agent=a.name))
    m = a.module  # Claude's, or an agent whose Shift+Tab goes through the same modes (Antigravity's)
    ssh = hub().connected(cluster).ssh
    now = m.screen(ssh, session, node)
    if not now.get("ready", True) and not now.get("ask") and not now.get("gone"):
        raise RuntimeError(t("backend.chat.startingSwitch", agent=a.name))
    ahead = forward(now.get("mode", ""), mode)
    if ahead > 1 and not now.get("ask") and not now.get("gone"):  # one trip over ssh for every press needed
        before = now.get("mode")
        tmux.run(ssh, m.key_command(session, f"mode:{ahead}", node))
        now = _changed(ssh, session, node, before, m)
    for _ in range(MODE_TRIES):
        if now.get("mode") == mode:
            return now
        if now.get("ask") or now.get("gone"):
            raise RuntimeError(t("backend.chat.answerFirst", agent=a.name))
        before = now.get("mode")
        tmux.run(ssh, m.key_command(session, "mode", node))
        now = _changed(ssh, session, node, before, m)
    if now.get("mode") == mode:
        return now
    raise RuntimeError(t("backend.chat.modeNotOffered", agent=a.name))


def forward(now: str, want: str) -> int:
    """Presses from now to want that never wrap past the end of the cycle (auto may not be there): 0 when it
    would wrap, or either mode is unknown. Those go one press at a time."""
    if now not in CYCLE or want not in CYCLE:
        return 0
    ahead = CYCLE.index(want) - CYCLE.index(now)
    return ahead if ahead > 0 else 0


def _changed(ssh, session: str, node: str, before, m=chat_view) -> dict:
    """The screen once the footer moved on from before (or a question came up), read a few times: pressing again
    too soon would skip a mode."""
    now = {}
    for _ in range(MODE_WAIT):
        time.sleep(0.35)
        now = m.screen(ssh, session, node)
        if now.get("mode") != before or now.get("ask") or now.get("gone"):
            break
    return now
