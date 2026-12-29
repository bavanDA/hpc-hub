"""The Chat view of a Claude or ChatGPT tab: the conversation read from the agent's own file, what waits on you read
from the screen, and answers sent as keys. Messages go in as one paste, like typing them. Which agent a tab has, and
the module that reads it, comes from its tmux name (agents/chat_agents.py says how to add one)."""

import functools
import inspect
import time

from ...agents import (
    agent_usage,
    chat_agents,
    chat_agy,
    chat_ask,
    chat_codex,
    chat_cursor,
    chat_live,
    chat_lock,
    chat_mode,
    chat_view,
    codex_where,
)
from ...core.text import t
from ...terminals import tmux
from ..hub import hub
from ..server import method

MODE_TRIES = 8  # times Shift+Tab is pressed at most when switching the permission mode, back to the first included
CYCLE = ("ask", "edits", "plan", "auto")  # Shift+Tab's order; auto only when Claude offers it
MODE_WAIT = 16  # reads of the footer after a press: a busy Claude, or a node over ssh, draws later
MODE_HELD = 120  # seconds a press that moved nothing yet may still land: until then there is no other


@method("chat.read")
def read(cluster: str, session: str, file: str = "", offset: int = -1, since: float = 0, node: str = "") -> dict:
    """The conversation from offset on (-1: the end of it). since: when you sent /clear, by this computer's clock (0:
    you didn't); the cluster's own may differ, so it is told how long ago. node: where the tab runs, for an agent
    read there (Antigravity's). apart: it isn't, or may not be, the chat the tab shows. {waiting: true} until the agent
    has written its file, with the folder it works in as cwd: Claude writes from your first message on, and a file
    pasted into that message goes to the folder too."""
    a = chat_agents.agent(session)
    ssh = hub().connected(cluster).ssh
    ago = max(0.1, time.time() - since) if since else 0
    if a.on_node:
        got = a.module.read(ssh, session, file, offset, ago, node=node)
    else:
        got = a.module.read(ssh, session, file, offset, ago)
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


@method("chat.elsewhere")
def elsewhere(cluster: str, session: str, file: str = "") -> dict:
    """{ago}: seconds since another chat was last written in the folder of this one (file), null when there is none:
    the tab may have been in that one. An agent whose module can't say answers 0."""
    fn = getattr(chat_agents.agent(session).module, "elsewhere", None)
    return {"ago": fn(hub().connected(cluster).ssh, file) if fn else 0}


@method("chat.where")
def where(cluster: str, session: str, title: str = "") -> dict:
    """The chat of an agent tab, also once its session (or its job) ended: {chat_id, folder}, so
    Continue resumes it there (tools.agent_start). title: the tab's, which names a ChatGPT tab's folder."""
    ssh = hub().connected(cluster).ssh
    if session.startswith("hpchub-codex-"):
        if chat_codex.unsure(session):
            raise RuntimeError(t("backend.chat.unsureContinue", agent="ChatGPT"))
        return chat_codex.moved(session) or codex_where.where(ssh, session, title)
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
    """What waits on you: {busy, mode, ask: {id, question, detail, options: [{key, label}], permission, cut}}. id
    goes back with your answer (chat.key); cut: lines of it that the pane doesn't show (-1: some)."""
    now = chat_agents.agent(session).module.screen(hub().connected(cluster).ssh, session, node)
    _seen(session, now)
    if now.get("mode") and not _is_held(session, now["mode"]):
        forget(session)  # it moved on, or you switched it in the terminal
    return chat_ask.for_view(now)


SCREEN_TRIES = 3  # looks at a screen that changes between the look and the keys, before giving up


class ProgramEnded(RuntimeError):
    """The agent has ended in its tab, so nothing was typed."""
    kind = "agent-ended"  # the window doesn't offer a bug report for it


def _press(ssh, a, line: str) -> bool:
    try:
        return chat_ask.press(ssh, line)
    except chat_ask.Ended:
        raise ProgramEnded(t("backend.chat.programEnded", agent=a.name)) from None
    except chat_ask.Unmoved:
        raise RuntimeError(t("backend.chat.noMove", agent=a.name)) from None
    except chat_ask.OldTmux:
        raise RuntimeError(t("backend.chat.oldTmux")) from None
    except chat_ask.CursorShown:
        raise RuntimeError(t("backend.chat.cursorShown", agent=a.name)) from None
    except chat_ask.Unsigned:
        raise RuntimeError(t("backend.chat.noSign", agent=a.name)) from None


def _answered(ssh, a, session: str, node: str, ask: dict, line: str, does: tuple[int, int] | str | None = None) -> bool:
    """Run keys that answer ask, while it still shows. Where Claude's process can't be seen, only after its choices
    took an arrow. does: what the keys do, as _keys holds it until that is seen."""
    line = chat_ask.answers(session, ask, line, node, choice=a.module is chat_view, first=_marked(ask) == 0)
    before = _keys.get(session)
    _keys[session] = chat_ask.asked(ask), time.monotonic(), ""  # if this is cut off, nobody knows how far it came
    try:
        pressed = _press(ssh, a, line)
    except ProgramEnded:
        _keys.pop(session, None)
        raise
    if pressed and does is not None:
        _keys[session] = chat_ask.asked(ask), time.monotonic(), does
    elif before and not pressed:
        _keys[session] = before
    else:
        _keys.pop(session, None)
    return pressed


def _there(now: dict, a) -> None:
    """Raises when nobody is there to take a key: the session is gone, or the agent left only its shell."""
    if now.get("gone") or now.get("ended"):
        raise ProgramEnded(t("backend.chat.programEnded", agent=a.name))


def _typed(ssh, a, session: str, node: str, line: str, now: dict, part: str = "box",
           sign: bool = False, at_once: tuple[str, str, str] | None = None) -> bool:
    """Run keys for the agent's input box only while that box shows, in a form its reader knows. sign: words, so Claude
    shows first that it is there where its process can't be seen."""
    at = now.get("at") or {}
    rows = now.get("box") and not now.get("ask") and (at.get(part) or at.get("box"))
    return bool(rows) and _press(ssh, a, chat_ask.guarded(session, rows, line, node, below=a.module is not chat_view,
                                                          sign=sign and a.module is chat_view, at_once=at_once))


def _alone(fn):
    """A method that types into a tab: one at a time there (agents/chat_lock.py)."""
    takes = inspect.signature(fn)

    @functools.wraps(fn)
    def run(*args, **kwargs):
        got = takes.bind(*args, **kwargs).arguments
        with chat_lock.typing(got["cluster"], got.get("node", ""), got["session"]):
            return fn(*args, **kwargs)
    return run


def _took_back(ssh, session: str, node: str) -> bool:
    """Was a "," in Claude's box ours, left by a command that was cut off? Then it is gone now."""
    try:
        tmux.run(ssh, tmux.on(node, chat_live.take_back(session)))
    except RuntimeError:  # quiet: it isn't, or it can't be told: it stays
        return False
    return True


CLEARS = 2  # times a draft is cleared at most before a message, until the box is seen empty


def _high(now: dict) -> int:
    """How many rows the agent's input box has on this screen."""
    return (now.get("at") or {}).get("high") or 0


def _emptied(ssh, a, session: str, node: str) -> None:
    """Wait a moment until the agent has drawn its box empty; whether it did, the next look says."""
    for _ in range(8):
        now = a.module.screen(ssh, session, node)
        if not now.get("box") or not now.get("draft"):
            return
        time.sleep(0.1)


@method("chat.send")
def send(cluster: str, session: str, text: str, node: str = "", over: str = "") -> dict:
    """Your message to the agent, as one paste and Enter. over: what is in its input box (chat.screen's draft), when
    the view gave it to you to edit (a message Claude gave back when you stopped it) and your message takes its place.
    Refused, never lost, when anything else is in that box, or it isn't there: a question or a menu is open."""
    return say(cluster, session, text, node, over)


@_alone
def say(cluster: str, session: str, text: str, node: str = "", over: str = "") -> dict:
    """The one way words and Enter go to an agent. What you wrote in its input box stays as it is, and nothing is
    sent, unless it is over. The box is always empty, and seen so, when the message goes in."""
    if not text.strip():
        raise ValueError(t("backend.terminals.nothingToSend"))
    s = hub().connected(cluster)
    ssh = s.ssh
    a = chat_agents.agent(session)
    at_once, cleared, waited = getattr(a.module, "send_at_once", None), 0, False
    for tries in range(SCREEN_TRIES + CLEARS + 1):
        now = a.module.screen(ssh, session, node)
        _there(now, a)
        if a.module is chat_codex and chat_codex.unsure(session):
            raise RuntimeError(t("backend.chat.unsureChat", agent=a.name))
        if a.module is chat_codex and chat_codex.shows_another(ssh, session):
            raise RuntimeError(t("backend.chat.otherChat", agent=a.name))
        if not now.get("box"):
            if (now.get("ask") or {}).get("menu"):
                raise RuntimeError(t("backend.chat.menuOpenSend", agent=a.name, menu=now["ask"]["question"]))
            if now.get("ask"):
                raise RuntimeError(t("backend.chat.askingSomething", agent=a.name))
            hub().log(s, f"Chat: no input box on {a.name}'s screen ({now.get('shape', '')})")
            why = "backend.chat.boxLost" if now.get("lost") else "backend.chat.stillStarting"
            raise RuntimeError(t(why, agent=a.name))
        if draft := now.get("draft", ""):
            if not tries and a.module is chat_view and "," in draft and _took_back(ssh, session, node):
                continue
            if draft.split() != over.split():
                if not waited:  # it can be the message before this one, that the agent is just taking
                    waited = True
                    _emptied(ssh, a, session, node)
                    continue
                raise RuntimeError(t("backend.chat.draftThere", agent=a.name))
            line = getattr(a.module, "clear_whole", a.module.clear_command)(session, draft, high=_high(now))
            if not line or cleared == CLEARS:
                raise RuntimeError(t("backend.chat.draftStays", agent=a.name))
            if _typed(ssh, a, session, node, line, now, sign=True):
                cleared += 1
                _emptied(ssh, a, session, node)
            continue
        text = chat_ask.typed(text)
        if at_once:
            gone = _typed(ssh, a, session, node, "", now, sign=True, at_once=at_once(session, text))
        else:  # Cursor reads keys that come together as one: with pauses between them
            gone = _typed(ssh, a, session, node, a.module.send_command(session, text), now)
        if gone:
            return {"replaced": bool(cleared)}
    raise RuntimeError(t("backend.chat.screenBusy", agent=a.name))


@method("chat.clear")
@_alone
def clear(cluster: str, session: str, node: str = "") -> dict:
    """Empty the agent's input box, sending nothing: what was typed there in the terminal (a stray key, a Persian
    digit) or a message it gave back that you don't want. Nothing when the box is empty or not showing."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    now = a.module.screen(ssh, session, node)
    if not now.get("box") or not now.get("draft"):
        return {"cleared": False}
    return {"cleared": _typed(ssh, a, session, node, a.module.clear_command(session, now["draft"],
                                                                                    high=_high(now)), now)}


@method("chat.close_menu")
@_alone
def close_menu(cluster: str, session: str, node: str = "") -> dict:
    """Esc on a menu of the agent's own the view can't answer (/auto-mode-setup, /config...), only while it shows:
    on an idle Claude a second Esc opens its rewind menu."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    ask = a.module.screen(ssh, session, node).get("ask") or {}
    if not ask.get("menu"):
        return {"closed": False}
    return {"closed": _press(ssh, a, chat_ask.answers(session, ask, a.module.key_command(session, "escape"), node))}


STOP_TRIES = 3  # Escs at most, while a panel of the agent's own takes them
STOP_LOOKS = 5  # looks at the screen after each, STOP_WAIT seconds apart
STOP_WAIT = 0.35


@method("chat.stop", slow=True)
@_alone
def stop(cluster: str, session: str, node: str = "") -> dict:
    """Stop the agent (Esc) while it works. Nothing when it has already stopped: a second Esc on an idle Claude
    opens its rewind menu (Codex's goes back to an earlier message), which the view can't show. A side panel open over
    a working Codex may take the Esc for itself: still working after that, it gets another. stopped: the screen
    shows it."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    look, went = getattr(a.module, "look", a.module.screen), False
    now = look(ssh, session, node)
    for _ in range(STOP_TRIES):
        if not now.get("busy"):
            return {"stopped": False}
        panel, line = _menu(now), a.module.key_command(session, "escape")
        if not (_press(ssh, a, chat_ask.answers(session, now["ask"], line, node)) if panel
                else _typed(ssh, a, session, node, line, now, "busy")):
            now = look(ssh, session, node)  # it shows something else by now
            continue
        went = True
        for _look in range(STOP_LOOKS):
            time.sleep(STOP_WAIT)
            now = look(ssh, session, node)
            if not now.get("busy") and not now.get("lost"):  # lost: its screen doesn't tell just now
                return {"stopped": not now.get("ask") or _menu(now)}  # a question that came up waits: not stopped
        if not panel:  # the agent itself got the Esc
            break
    if not went:
        raise RuntimeError(t("backend.chat.notStopped", agent=a.name))
    return {"stopped": False}


def _menu(now: dict) -> bool:
    return bool((now.get("ask") or {}).get("menu"))


@method("chat.background")
@_alone
def background(cluster: str, session: str, node: str = "") -> dict:
    """The shell command Claude runs now goes on in the background (Ctrl+B), so Claude can go on. Only while Claude
    offers it: at other times Ctrl+B means something else to Claude. Other agents' screens never offer it."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    now = a.module.screen(ssh, session, node)
    if not now.get("background"):
        return {"moved": False}
    return {"moved": _typed(ssh, a, session, node, a.module.key_command(session, "background"), now, "busy")}


def _asked(ssh, a, session: str, node: str, key: str, ask: str, looked: bool) -> dict | None:
    """The question on the agent's screen, when it is the one this answer was given to; None when it isn't (any
    more). Raises for a Yes to something the view couldn't show whole, until you looked at it in the terminal."""
    chat_ask.forget(session)
    shows = a.module.screen(ssh, session, node)
    _seen(session, shows)
    now = shows.get("ask")
    if now and not ask:  # a page from before answers named their question: its No still counts
        if chat_ask.approves(now, key):
            raise RuntimeError(t("backend.chat.oldPage"))
    elif not now or not chat_ask.same(now, ask, key):
        if now and "-" not in ask and chat_ask.same({**now, "call": None}, ask, key):
            raise RuntimeError(t("backend.chat.nowWhole"))  # the same question, with more of its text found since
        return None
    if now.get("cut") and not looked and chat_ask.approves(now, key):
        raise RuntimeError(chat_ask.missing(now))
    return now


@method("chat.key", slow=True)
@_alone
def key(cluster: str, session: str, key: str, node: str = "", ask: str = "", looked: bool = False) -> dict:
    """Press an answer's key (a number, pick:N, a letter) in the session, or escape or mode (Shift+Tab). ask: the id
    of the question it answers (chat.screen); {pressed: false, changed: true} when another shows by now, or none:
    a second press on a slow connection answered the next question, and once none showed its number was typed into
    the agent's box (2026-12-01: "111" there). looked: you saw all of a question that chat.screen gave as cut."""
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    if key in ("escape", "mode"):  # Esc: while it works, or no to what it asks; at rest a second Esc goes back in time
        now = a.module.screen(ssh, session, node)
        line = a.module.key_command(session, key)
        if key == "escape" and now.get("ask"):
            pressed = _press(ssh, a, chat_ask.answers(session, now["ask"], line, node))
            if pressed and session not in _keys:
                _keys[session] = chat_ask.asked(now["ask"]), time.monotonic(), "answer"
            return {"pressed": pressed}
        if key == "escape" and not now.get("busy"):
            return {"pressed": False}
        return {"pressed": _typed(ssh, a, session, node, line, now, "foot" if key == "mode" else "busy")}
    for _ in range(SCREEN_TRIES):
        now = _asked(ssh, a, session, node, key, ask, looked)
        if now is None:
            return {"pressed": False, "changed": True}
        at = chat_ask.choice(now, key)
        if at < 0:
            return {"pressed": False, "changed": True}
        if key.startswith("move:"):  # a page from before choices had their place: the mark may have moved since
            raise RuntimeError(t("backend.chat.oldPage"))
        now = _settled(ssh, a, session, node, now)
        marked = _marked(now) if now else None
        if now and now["options"][at]["key"].startswith("move:"):
            taken = _choose(ssh, a, session, node, now, at)
            if taken:
                return {"pressed": True}
            if taken is False:
                raise RuntimeError(t("backend.chat.answerNotTaken", agent=a.name))
            now = None
        elif now and marked is not None and marked != at \
                and any(now["options"][marked].get(k) for k in ("type", "done")):
            # on your own words Claude writes a number there, as text, and on Submit it takes none
            now = _to(ssh, a, session, node, now, at)
        if not now:
            return {"pressed": False, "changed": True}
        # a number goes once, like Enter; one that ticks a box may go again
        once = "checked" not in now["options"][at]
        line = a.module.key_command(session, key)
        _ready(session, now)
        if _answered(ssh, a, session, node, now, line, "answer" if once else None):
            if once:
                _went(ssh, a, session, node, now)
            return {"pressed": True}
    return {"pressed": False, "changed": True}


@method("chat.answer", slow=True)
@_alone
def answer(cluster: str, session: str, key: str, text: str, node: str = "", ask: str = "") -> dict:
    """An answer in your own words, for a choice that takes them ("Type something else", "Tell Claude what to
    change"): the mark goes to it, your words are pasted there, and Enter sends them. Where several may be picked
    they only fill that choice in: Submit sends it with the rest."""
    said = " ".join(chat_ask.typed(text).split())  # one line: Enter sends
    if not said:
        raise ValueError(t("backend.terminals.nothingToSend"))
    ssh = hub().connected(cluster).ssh
    a = chat_agents.agent(session)
    now = _asked(ssh, a, session, node, key, ask, True)
    at = chat_ask.choice(now, key) if now else -1
    if now is None or at < 0 or not now["options"][at].get("type"):
        return {"pressed": False, "changed": True}
    now = _settled(ssh, a, session, node, now)
    if not now or not _write(ssh, a, session, node, now, at, said):
        raise RuntimeError(t("backend.chat.answerNotTaken", agent=a.name))
    return {"pressed": True, "sent": "checked" not in now["options"][at]}


KEY_LOOKS = (0.05, 0.1, 0.15) + (0.25,) * 30  # waits between looks at the screen for what a key did, about 8 s in all
KEY_HELD = 120  # seconds a key that did nothing yet may still land: until then no other follows it
SHOWN = 1.0  # seconds a question shows before its first key: an agent that just drew its menu drops keys

_keys: dict[str, tuple[str, float, tuple[int, int] | str]] = {}  # tab -> the question that got a key which did
# nothing yet, when, and what it does once it lands: (from choice, to choice), "answer", or "" when that can't be told
_first: dict[str, tuple[str, float]] = {}  # tab -> the question that shows, and since when


def _seen(session: str, now: dict) -> None:
    """Note what a tab shows. With another question or the input box there, the Enter or number that answered the one
    before has landed. An arrow may still be on its way, and would move the mark of the next question."""
    ask = now.get("ask") or {}
    which = chat_ask.asked(ask) if ask.get("options") else ""
    if not which and not now.get("box"):
        return
    if session in _keys and _keys[session][0] != which:
        was, since, does = _keys[session]
        if does == "answer":
            _keys.pop(session, None)
        else:
            _keys[session] = was, since, ""  # where it lands can't be told any more
    if _first.get(session, ("",))[0] != which:
        _first[session] = which, time.monotonic()


def no_key(session: str) -> None:
    """No key is on its way any more: the agent was started again."""
    _keys.pop(session, None)
    _first.pop(session, None)


def _marked(ask: dict) -> int | None:
    return next((i for i, o in enumerate(ask["options"]) if o["key"] == "move:+0"), ask.get("marked"))


def _ready(session: str, ask: dict) -> None:
    """Waits until this question has shown for a moment."""
    which, since = _first.get(session, ("", 0.0))
    if which == chat_ask.asked(ask):
        time.sleep(max(0.0, SHOWN - (time.monotonic() - since)))


def _not_yet(a) -> RuntimeError:
    return RuntimeError(t("backend.chat.keyNotYet", agent=a.name))


def _until(ssh, a, session: str, node: str, ask: dict, ok) -> dict | None:
    """The question once ok(it); None when another one shows, or none. Raises when neither is seen for long: a key is
    still on its way, or was dropped, and which can't be told."""
    gone = 0
    for wait in KEY_LOOKS:
        time.sleep(wait)
        now = a.module.screen(ssh, session, node)
        seen = now.get("ask")
        if seen and seen.get("options"):
            if not chat_ask.alike(seen, ask):
                _seen(session, now)
                return None
            if ok(seen):
                return seen
            gone = 0
        elif now.get("box") or gone:
            return None
        else:
            gone += 1  # one look can come as the agent draws
    raise _not_yet(a)


def _to(ssh, a, session: str, node: str, ask: dict, at: int) -> dict | None:
    """The question with its mark on choice at: one arrow at a time, each seen before the next, so that none is on its
    way when Enter goes. The first key waits until the question has shown for a moment. None when
    another question shows."""
    _ready(session, ask)
    now: dict | None = ask
    for _ in range(len(ask["options"]) + SCREEN_TRIES):
        mark = _marked(now)
        if mark is None or mark == at:
            return now if mark == at else None
        step = 1 if at > mark else -1
        line = a.module.key_command(session, f"go:{step:+d}")
        if _answered(ssh, a, session, node, now, line, (mark, mark + step)):
            now = _until(ssh, a, session, node, now, lambda q, to=mark + step: _marked(q) == to)
            if now:
                _keys.pop(session, None)
        else:
            now = _until(ssh, a, session, node, now, lambda q: True)  # it changed right before the arrow
        if not now:
            return None
    raise RuntimeError(t("backend.chat.answerNotTaken", agent=a.name))


def _went(ssh, a, session: str, node: str, ask: dict) -> None:
    """A few looks for a question to go after its number. When it is slower than that, _keys still holds the number."""
    for wait in KEY_LOOKS[:6]:
        time.sleep(wait)
        now = a.module.screen(ssh, session, node)
        _seen(session, now)
        if session not in _keys or not now.get("ask") and not now.get("box"):
            return


def _enter(ssh, a, session: str, node: str, ask: dict) -> bool:
    """Enter, once, and the question seen to go. False when the screen changed right before it: nothing pressed."""
    if not _answered(ssh, a, session, node, ask, a.module.key_command(session, "enter"), "answer"):
        return False
    _until(ssh, a, session, node, ask, lambda q: False)
    _keys.pop(session, None)
    return True


def _settled(ssh, a, session: str, node: str, ask: dict) -> dict | None:
    """The question with no key on its way to it: a key that hadn't landed is waited for. No other goes while it may
    still land, not even an arrow to find out: that one could land on the next question."""
    which, since, does = _keys.get(session, ("", 0.0, ""))
    if session not in _keys or time.monotonic() - since > KEY_HELD:
        _keys.pop(session, None)
        return ask
    if which != chat_ask.asked(ask) or not does:
        raise _not_yet(a)
    if does == "answer":
        return _until(ssh, a, session, node, ask, lambda q: False)
    now = ask if _marked(ask) == does[1] else _until(ssh, a, session, node, ask, lambda q: _marked(q) == does[1])
    if now:
        _keys.pop(session, None)
    return now


def _choose(ssh, a, session: str, node: str, ask: dict, at: int) -> bool | None:
    """Answer a menu worked with the arrows: the mark to the choice, seen there, then Enter, and the question seen to
    go. None: another question took its place before Enter, so nothing was answered."""
    now: dict | None = ask
    for _ in range(SCREEN_TRIES):
        now = _to(ssh, a, session, node, now, at)
        if not now:
            return None
        if _enter(ssh, a, session, node, now):
            return True
        now = _until(ssh, a, session, node, now, lambda q: True)
        if not now:
            return None
    return False


def _write(ssh, a, session: str, node: str, ask: dict, at: int, words: str) -> bool:
    """Your own words into choice at: the mark to it, what was written there cleared, the words pasted, and Enter
    once they show (not where several may be picked). False when a step doesn't show on the screen."""
    def seen(ok) -> dict | None:
        for wait in KEY_LOOKS:
            time.sleep(wait)
            now = a.module.screen(ssh, session, node).get("ask")
            if not now or len(now.get("options") or []) != len(ask["options"]) or now["question"] != ask["question"]:
                return None
            if ok(now):
                _keys.pop(session, None)
                return now
        raise _not_yet(a)

    now = _to(ssh, a, session, node, ask, at)
    if now and not chat_ask.unwritten(now["options"][at]["label"]):
        if not _answered(ssh, a, session, node, now, a.module.key_command(session, "empty"), ""):
            return False
        now = seen(lambda q: chat_ask.unwritten(q["options"][at]["label"]))
    if not now or not _answered(ssh, a, session, node, now, tmux.send_text(session, words, "", False), ""):
        return False
    before = now["options"][at]["label"]
    now = seen(lambda q: q["options"][at]["label"] != before)
    if not now:
        return False
    return "checked" in now["options"][at] or _enter(ssh, a, session, node, now)


_held: dict[str, tuple[str, float]] = {}  # tab -> the mode it showed at a press that moved nothing yet, and when


def _is_held(session: str, shows: str) -> bool:
    """Is a press on its way that this tab's mode hasn't moved from? Presses wait while Claude is held up, and then
    land all at once: a second one could go past the mode."""
    mode, at = _held.get(session, ("", 0.0))
    return bool(mode) and mode == shows and time.monotonic() - at < MODE_HELD


def forget(session: str) -> None:
    """No press is on its way any more: the mode moved, or the agent was started again."""
    _held.pop(session, None)


def _shift_tab(ssh, a, session: str, node: str, now: dict) -> bool:
    """Press Shift+Tab once, noted before it goes, so that a switch from another page presses none meanwhile."""
    if _is_held(session, now["mode"]):
        raise RuntimeError(t("backend.chat.modeSlow", agent=a.name))
    _held[session] = now["mode"], time.monotonic()
    pressed = _typed(ssh, a, session, node, a.module.key_command(session, "mode"), now, "foot")
    if not pressed:
        forget(session)
    return pressed


@method("chat.mode", slow=True)
@_alone
def mode(cluster: str, session: str, mode: str, node: str = "") -> dict:
    """Switch Claude's permission mode (ask, edits, plan, auto) as Shift+Tab does, checking the footer after each
    press. Some modes exist only when Claude was started with them; then it says so, in the mode it was in. Never
    through Bypass (agents/chat_mode.py). Only Claude has these."""
    if mode not in ("ask", "edits", "plan", "auto"):
        raise ValueError(t("backend.chat.unknownMode", mode=mode))
    a = chat_agents.agent(session)
    if not a.modes:
        raise ValueError(t("backend.chat.noModes", agent=a.name))
    m = a.module  # Claude's, or an agent whose Shift+Tab goes through the same modes (Antigravity's)
    ssh = hub().connected(cluster).ssh
    now = m.screen(ssh, session, node)
    _there(now, a)
    if not now.get("ready", True) and not now.get("ask") and not now.get("gone"):
        raise RuntimeError(t("backend.chat.startingSwitch", agent=a.name))
    first = now.get("mode", "")
    if _is_held(session, first):
        raise RuntimeError(t("backend.chat.modeSlow", agent=a.name))

    def shows() -> str:
        _there(now, a)
        if last == "bypass" != first and (now.get("ask") or not now.get("mode")):
            raise RuntimeError(t("backend.chat.bypassNow", agent=a.name))
        if now.get("ask"):
            raise RuntimeError(t("backend.chat.answerFirst", agent=a.name))
        if not now.get("mode"):  # pressing on without seeing it could end in any mode
            raise RuntimeError(t("backend.chat.modeHidden", agent=a.name))
        return now["mode"]
    last = first
    if first == mode and not now.get("ask"):
        return chat_ask.for_view(now)
    shows()
    risky = False  # can a press after Edits land in Bypass?
    if m is chat_view:
        there = "yes" if first == "bypass" else chat_mode.bypass_there(ssh, session, node) \
            if chat_mode.past_edits(first, mode) else ""
        risky = there != "no"
        if risky and chat_mode.past_edits(first, mode):
            raise RuntimeError(t("backend.chat.pastBypass" if there == "yes" else "backend.chat.maybeBypass",
                                 agent=a.name))
    missing = False
    for _ in range(MODE_TRIES):
        if not _shift_tab(ssh, a, session, node, now):
            now = m.screen(ssh, session, node)  # it changed as the key was on its way: nothing was pressed
            if shows() != last or not _shift_tab(ssh, a, session, node, now):
                raise RuntimeError(t("backend.chat.modeMoved", agent=a.name))
        now = _changed(ssh, session, node, last, m)
        if now.get("mode") == last and not now.get("ask"):
            raise RuntimeError(t("backend.chat.modeSlow", agent=a.name))
        if now.get("mode") or now.get("ask"):  # a notice in the mode's place doesn't tell whether it landed
            forget(session)
        before, last = last, now.get("mode") or last
        if shows() == mode and not missing:
            return chat_ask.for_view(now)
        if last == "bypass":
            risky = True
            continue  # never to stay there
        missing = missing or chat_mode.skipped(before, last, mode)
        if missing and last == first:
            break  # once round, back in the mode it was in
        if missing and (risky or first not in CYCLE):
            raise RuntimeError(t("backend.chat.modeLeft", agent=a.name))
        if risky and chat_mode.past_edits(last, mode):
            raise RuntimeError(t("backend.chat.pastBypass", agent=a.name))
    if last == "bypass":
        raise RuntimeError(t("backend.chat.bypassNow", agent=a.name))
    raise RuntimeError(t("backend.chat.modeNotOffered" if last == first else "backend.chat.modeLeft", agent=a.name))


def _changed(ssh, session: str, node: str, before, m=chat_view) -> dict:
    """The screen once the footer moved on from before, or a question came up; the last look when neither did."""
    now = {}
    for _ in range(MODE_WAIT):
        time.sleep(0.35)
        now = m.screen(ssh, session, node)
        if now.get("mode") != before or now.get("ask") or now.get("gone"):
            break
    return now
