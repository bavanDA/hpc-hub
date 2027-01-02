"""The Chat view of a ChatGPT (Codex) tab: the same running Codex as the terminal, shown as a conversation.

Codex writes each chat to ~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl, but only from your first message
on. Which file is the tab's is found as Continue finds it (codex_where.find: the tab's tmux name, hpchub-codex-<job>-
<tag>, and its job's times); then the file is read from where the last read stopped, a bounded piece at a time, as
Claude's is (chat_view.py). The script on the cluster keeps only the lines the view shows (no instructions, token
counts or encrypted reasoning), and events() turns them into the items Claude's chat has (chat_view.events).

Codex has written two shapes of file:
- since 0.15x, event_msg item_completed: UserMessage, AgentMessage, Reasoning, CommandExecution, FileChange,
  Extension (web search), ImageView. Its tool calls are JavaScript cells (custom_tool_call "exec") that run those,
  so the cells themselves are left out.
- before, event_msg user_message / agent_message / agent_reasoning, and response_item function_call (shell,
  exec_command, apply_patch, update_plan, ...) with function_call_output.
Both are read; each shape's messages come from its event_msg lines only (the response_item copies are left out).

What waits on you (Codex asking to run a command or make edits, a menu) is read from the pane (parse_screen) and
answered with the arrow keys and Enter (key_command). Whether Codex is working comes from its file too: a turn it
started (task_started) and hasn't ended (task_complete, turn_aborted). Codex 0.172 stopped printing "esc to
interrupt", the pane's only sign of it, so the view showed nothing while ChatGPT worked (2026-11-29 report)."""

import base64
import json
import posixpath
import re
import shlex
import time
import unicodedata
from typing import NamedTuple

from ..core.ssh import SshMaster
from ..core.text import t
from . import chat_ask, chat_forms, chat_view, codex_moved, codex_where

NAME = "ChatGPT"
MODES = False  # Codex has no Shift+Tab permission modes for chat.mode to switch
READ_MAX = 800_000  # bytes read at once; the first read shows this much of a long chat's end
LINE_MAX = 16 * READ_MAX  # the longest line read whole; a longer one is left out, so the chat goes on past it
STRING_MAX = 12_000  # characters kept of any one string
WORDS_MAX = 400_000  # of what you and the agent say, a plan, a command: read and copied whole (chat_view.py)
LOOK_EVERY = 5  # seconds between looks for a tab's file while Codex has written none (a look runs sacct)
TURN_TAIL = 256_000  # bytes at the file's end looked through for the last turn's start or end
TURN_STALE = 30 * 60  # seconds without a write after which a turn that never ended is taken as over (Codex quit)
TURN_FRESH = 15  # seconds a read's answer on working counts for the screen's
SKIP = ("exec", "wait", "write_stdin", "request_user_input", "request_user_input_async")  # not steps of their own

# Both scripts below begin with it: Codex's files. A chat is rollout-<time>-<its id>.jsonl. Taking a message back
# (Esc Esc) begins another file with the same id, rollout-<time>-<id>_<its own>.jsonl, and a fork one with another id;
# either says in its first line where in which file it goes on from: history_base {thread_id: that file's last id,
# end_byte_offset}.
FILES = r'''
import base64, glob, json, os, re, sys, time
root = os.path.realpath(os.path.expanduser("~/.codex/sessions"))
NAME = re.compile(r"rollout-.{19}-([0-9a-fA-F-]{36})(_[0-9a-fA-F-]{36})?\.jsonl$")
def chat(p):
    m = NAME.match(os.path.basename(p))
    return m.group(1) if m else ""
def head(p):
    try:
        with open(p, "rb") as f:
            got = json.loads(f.readline(8 << 20).decode("utf-8", "replace"))["payload"]
            return got if isinstance(got, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):  # quiet: not a Codex session file: it says nothing
        return {}
def base(meta):
    """(the file a chat goes on from, up to which byte): None when it began by itself, "" when that file is gone."""
    b = meta.get("history_base")
    if not isinstance(b, dict):
        return ("", 0) if meta.get("history_base") else None
    tid, end = str(b.get("thread_id")), b.get("end_byte_offset")
    if not re.match(r"[0-9a-fA-F-]{36}$", tid) or not isinstance(end, int):
        return "", 0
    hit = [p for p in glob.glob(os.path.join(root, "*", "*", "*", "rollout-*" + tid + ".jsonl")) if p.endswith(
        (("_" if "_" in os.path.basename(p) else "-") + tid + ".jsonl"))]
    return (hit[0], end) if hit else ("", 0)
def tilde(p):
    """As ~/.codex/sessions/..., also when home is a link."""
    for home in (os.path.expanduser("~"), os.path.realpath(os.path.expanduser("~"))):
        if p.startswith(home + os.sep):
            return "~" + p[len(home):]
    return p
'''

# Runs on the cluster (python3 3.6+). argv[1]: base64 JSON {file, offset, first}. Prints one JSON object.
SCRIPT = FILES + r'''
a = json.loads(base64.b64decode(sys.argv[1]).decode())
READ_MAX, STRING_MAX = int(sys.argv[2]), int(sys.argv[3])
TURN_TAIL, TURN_STALE, LINE_MAX, WORDS_MAX = [int(x) for x in sys.argv[5:9]]
SKIP = set(sys.argv[4].split(","))
def ours(p):
    r = os.path.realpath(p)
    return r.startswith(root + os.sep) and os.path.basename(r).startswith("rollout-") and r.endswith(".jsonl")
WHOLE = ("text", "message", "command", "arguments")
def shrink(v, key="", out=False):  # out: inside what a tool gave back
    if isinstance(v, str):
        most = WORDS_MAX if key in WHOLE and not out else STRING_MAX
        return v if len(v) <= most else v[:most] + "\n[%d more characters]" % (len(v) - most)
    if isinstance(v, list):
        return [shrink(x, key, out) for x in v]
    if isinstance(v, dict):
        out = out or str(v.get("type")).endswith("_output")
        return dict((k, shrink(x, k, out)) for k, x in v.items())
    return v
EVENTS = ("item_completed", "user_message", "agent_message", "agent_reasoning", "turn_aborted", "error", "warning")
ITEMS = ("function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output", "local_shell_call",
         "web_search_call")
skipped = set()
def kept(d):
    """The line as the view needs it, or None for one it doesn't show."""
    if not isinstance(d, dict):
        return None
    kind, p = d.get("type"), d.get("payload")
    p = p if isinstance(p, dict) else {}
    if kind in ("session_meta", "turn_context"):
        return {"type": kind, "payload": {"cwd": p.get("cwd") if isinstance(p.get("cwd"), str) else "",
                                          **dict((k, p[k]) for k in ("model", "effort") if isinstance(p.get(k), str))}}
    if kind == "compacted":
        return {"type": kind}
    if kind == "event_msg" and p.get("type") in EVENTS:
        it = p.get("item")
        if isinstance(it, dict) and it.get("type") == "CommandExecution":  # its output once, not three times
            for k in ("formatted_output", "parsed_cmd") + (("stdout", "stderr") if "aggregated_output" in it else ()):
                it.pop(k, None)
        if isinstance(it, dict) and isinstance(it.get("results"), list):  # a web search: what it found, not the text
            it["results"] = [dict((k, r.get(k)) for k in ("title", "url"))
                             for r in it["results"] if isinstance(r, dict)]
        return d
    if kind == "response_item" and p.get("type") in ITEMS:
        if p.get("name") in SKIP:
            skipped.add(p.get("call_id"))
            return None
        if p.get("type", "").endswith("_output") and p.get("call_id") in skipped:
            return None
        return d
    return None
path = os.path.expanduser(a.get("file") or "")
if not path or not ours(path):
    print(json.dumps({"waiting": True}))
    sys.exit(0)
offset = int(a.get("offset", -1))
days = ["*/*/*"] if offset < 0 else [time.strftime("%Y/%m/%d", time.localtime(time.time() - n)) for n in (0, 86400)]
later = [p for d in days for p in glob.glob(os.path.join(root, d, "rollout-*-" + (chat(path) or "none") + "_*.jsonl"))
         if ours(p) and os.path.basename(p) > os.path.basename(path)]
moved = bool(later) and offset >= 0
if later:  # a message was taken back: the chat goes on in this one
    path, offset = max(later, key=os.path.basename), -1
try:
    size = os.path.getsize(path)
except OSError:  # quiet: not written yet: the app shows "waiting"
    print(json.dumps({"waiting": True}))
    sys.exit(0)
start, trimmed, reset = offset, False, moved
want = READ_MAX
if offset < 0:  # the first read: only the end of a long chat (first: how much of it, read() says)
    want = int(a.get("first") or READ_MAX)
    start = max(0, size - want)
    trimmed = start > 0
elif offset > size:  # a different file now: from its start
    start, reset = 0, True
with open(path, "rb") as f:
    f.seek(start)
    data = f.read(min(want, size - start))
    # a line longer than one read (a picture, a very large output) ended in no read, so no read got past it and the
    # chat stood still: read on to its end, as far as LINE_MAX, and leave out one longer still (as chat_view does)
    more = b"."
    while not trimmed and more and b"\n" not in data and start + len(data) < size and len(data) < LINE_MAX:
        more = f.read(min(READ_MAX, size - start - len(data)))
        data += more
    if not trimmed and more and b"\n" not in data and start + len(data) < size:
        pos, data = start + len(data), b""
        while pos < size:
            piece = f.read(READ_MAX)
            if not piece:
                break
            cut = piece.find(b"\n")
            if cut >= 0:
                start = pos + cut + 1
                break
            pos += len(piece)
skip = 0
if trimmed:  # begin at a whole line
    cut = data.find(b"\n")
    skip = cut + 1 if cut >= 0 else len(data)
end = data.rfind(b"\n")  # and stop after one: a line still being written comes next time
done = end + 1 if end >= skip else skip
def parsed(data, at):
    lines = []
    for raw in data.split(b"\n"):
        here_at, at = at, at + len(raw) + 1
        if not raw.strip():
            continue
        try:
            d = kept(json.loads(raw.decode("utf-8", "replace")))
        except ValueError:  # quiet: a line Codex is still writing: read next time
            continue
        if d is not None:
            d = shrink(d)
            d["at"] = here_at  # where the line starts in the file: the items' ids
            lines.append(d)
    return lines
lines = parsed(data[skip:done], start + skip)
before, left, meta = [], want - size, head(path) if start == 0 else {}
come = base(meta) if start == 0 else None
while come and offset < 0:  # what was said before it went on in this file
    if not come[0] or left <= 0 or len(before) == 50:
        trimmed = True
        break
    try:
        with open(come[0], "rb") as f:
            at = max(0, come[1] - left)
            f.seek(at)
            data = f.read(come[1] - at)
    except OSError:  # quiet: gone since it was listed: the view says that earlier messages are in the terminal
        trimmed = True
        break
    cut = data.find(b"\n") + 1 if at else 0
    before.insert(0, {"file": tilde(come[0]), "lines": parsed(data[cut:], at + cut)})
    left -= len(data)
    if at:
        trimmed = True
        break
    come = base(head(come[0]))
whole = start == 0 and not trimmed and (offset < 0 or not come) and not (come is None and meta.get("forked_from_id"))
def working():
    """True while a turn Codex started hasn't ended, False when it has, None when the end of the file doesn't say."""
    try:
        if time.time() - os.path.getmtime(path) > TURN_STALE:
            return False
        with open(path, "rb") as f:
            f.seek(max(0, size - TURN_TAIL))
            tail = f.read()
    except OSError:  # quiet: None is "the file doesn't say"
        return None
    for raw in reversed(tail.split(b"\n")):
        if b"event_msg" not in raw or not any(t in raw for t in (b"task_started", b"task_complete", b"turn_aborted")):
            continue
        try:
            t = json.loads(raw.decode("utf-8", "replace")).get("payload", {}).get("type")
        except (ValueError, AttributeError):  # quiet: a line cut off or not an event
            continue
        if t == "task_started":
            return True
        if t in ("task_complete", "turn_aborted"):
            return False
    return None
print(json.dumps({"file": tilde(path), "whole": whole, "before": before, "offset": start + done,
                  "size": size, "trimmed": trimmed, "reset": reset,
                  "lines": lines, "working": working()}))
'''


def read_command(file: str, offset: int = -1, first: int = 0) -> str:
    a = {"file": file, "offset": offset, "first": first}
    args = base64.b64encode(json.dumps(a).encode()).decode()
    return (f"python3 -I -c {shlex.quote(SCRIPT)} {args} {READ_MAX} {STRING_MAX} {','.join(SKIP)} {TURN_TAIL} "
            f"{TURN_STALE} {LINE_MAX} {WORDS_MAX}")


# Runs on the cluster. argv: a rollout. Prints a JSON list: the other chats of its folder, the latest written first,
# each {file, lines: those with your last messages, whole: with its first one, later: written after the rollout,
# ago: seconds since it was written, base: it goes on from another file}.
OTHERS = FILES + r'''
trees = os.path.realpath(os.path.expanduser("~/.codex/worktrees")) + os.sep
path = os.path.realpath(os.path.expanduser(sys.argv[1]))
def aged(p):
    try:
        return os.path.getmtime(p)
    except OSError:  # quiet: gone since it was listed
        return 0
def beside(cwd):
    """The chat's own folder, or the same folder in a worktree Codex made for it (worktrees/<4 letters>/<repo>)."""
    if not here or not isinstance(cwd, str):
        return False
    real = os.path.realpath(cwd)
    return cwd == here or real.startswith(trees) and ("/" + here.strip("/")).endswith(
        "/" + "/".join(real[len(trees):].split("/")[1:]))
def yours(p, meta):
    """(the lines of the last 30 of your messages, whether the first is among them)"""
    global left
    lines, end = [], None
    for _ in range(50):
        try:
            with open(p, "rb") as f:
                end = os.path.getsize(p) if end is None else end
                start = max(0, end - 1000000)
                f.seek(start)
                rows = f.read(end - start).split(b"\n")
        except OSError:  # quiet: gone since it was listed
            return lines, False
        for raw in reversed(rows):
            if b'"user_message"' not in raw and b'"UserMessage"' not in raw:
                continue
            if len(lines) == 30 or len(raw) > left:
                return lines, False
            try:
                lines.insert(0, json.loads(raw.decode("utf-8", "replace")))
                left -= len(raw)
            except ValueError:  # quiet: a line cut off
                continue
        come = base(meta)
        if start or come is None:
            return lines, not start and not (come is None and meta.get("forked_from_id"))
        p, end = come
        meta = head(p)
    return lines, False
newest = {}
for p in map(os.path.realpath, glob.glob(os.path.join(root, "*", "*", "*", "rollout-*.jsonl"))):
    if p.startswith(root + os.sep) and chat(p) != chat(path):
        newest[chat(p) or p] = max(p, newest.get(chat(p) or p, ""), key=os.path.basename)
here, out, left = head(path).get("cwd"), [], 12 << 20
for p in sorted(newest.values(), key=aged, reverse=True)[:60]:
    meta = head(p)
    if beside(meta.get("cwd")):
        lines, whole = yours(p, meta)
        if lines:
            out.append({"file": tilde(p), "lines": lines, "whole": whole, "later": aged(p) >= aged(path),
                        "ago": time.time() - aged(p), "base": bool(meta.get("history_base"))})
print(json.dumps(out))
'''
CHAT = re.compile(r"rollout-.{19}-([0-9a-fA-F-]{36})")
ODD_FOR = 3  # seconds the screen must show other messages than the chat's before the others are looked at
ODD_AGAIN = 10  # and from then on every so many
HEADER = re.compile(r"^[│ ]*>_ OpenAI Codex \(v")
# the row under the box: model, folder, and the chat's name (its first message, cut, or what /rename gave it) once
# something is said in it
CHAT_ROW = re.compile(r"^\S.*? · [~/][^·]*?(?: · (?P<name>.+))?$")
SCROLLED = "↓ Back to bottom"
PICTURE = re.compile(r"[\s\u2800-\u28ff]+")  # a row of the picture Codex draws under its name in a tall window


class _Pane(NamedTuple):
    """What a tab's screen says of its chat: your messages on it, each as _words has it, and the chat's name under the
    box ("": none, as in a new chat; None: no such row). bare: only Codex's own name (and its picture) and an empty box,
    as after /new and after Ctrl+L. scrolled: its last messages are further down. top: over a long answer Codex keeps
    your question in the first row, all of it on that one row or cut with "…" (cut), and the answer's rows follow at
    once: that row."""
    said: list[str]
    name: str | None
    bare: bool
    scrolled: bool
    at: float
    top: str = ""
    cut: bool = False


class _Said(NamedTuple):
    """Your messages in a tab's chat, the same way. whole: from its first one on. to: the byte read up to."""
    file: str
    said: list[str]
    whole: bool
    to: int


_pane: dict[str, _Pane] = {}  # tab -> its screen, at the last look
_said: dict[str, _Said] = {}  # tab -> the chat it shows, as far as read
_named: set[str] = set()  # the tabs whose Codex shows a chat's name under the box
_odd: dict[str, float] = {}  # tab -> when to look for the chat that its screen shows
_apart: dict[str, str] = {}  # tab -> "new": it began a chat and nothing is said in it yet; "unsure": can't be told
# tab -> the chat its view showed when Codex began a new one: (file, the byte read up to, when that was seen)
_left: dict[str, tuple[str, int, float]] = {}
_names: dict[str, str] = {}  # a chat's file -> the name Codex shows for it, where that isn't its first message
# tab -> {file, chat_id, folder, base} of the chat it went on with (/new, /resume, /fork), also on disk (codex_moved)
_moved: dict[str, dict] = {}
_recalled: set[str] = set()  # the tabs looked up there
_looked: dict[str, float] = {}  # tab -> when its file was last looked for and not there
_turn: dict[str, tuple[bool, float]] = {}  # tab -> (Codex working, when read), from the last read of its file
_file: dict[str, tuple[str, int]] = {}  # tab -> (its file, how far it was read), for look()


def _words(text: str) -> str:
    """A message to compare: its letters and digits, for the screen shows "**now**" as "now" and "- a" as "• a". ""
    fits any: one with a picture, which screen and file name differently."""
    if re.search(r"\[Image #\d+\]|\(picture\)", text):
        return ""
    return re.sub(r"[\W_]+", "", text) or re.sub(r"\s+", "", text)


def _yours(items: list[dict]) -> list[str]:
    return [_words(e["text"]) for e in items if e["kind"] == "user"]


def _on_pane(text: str) -> _Pane:
    """Codex's screen. The first row of each of your messages begins with "› " and its others are indented; the last
    such row is the input box."""
    lines = [TERMINAL_CODES.sub("", ln).rstrip() for ln in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    lines = _left_pane(lines, lines)[0]  # a panel at the right says nothing of the chat
    at = [i for i, ln in enumerate(lines) if ln.startswith("› ") or ln == "›"]
    said = []
    for top, end in zip(at, at[1:]):
        rows = [lines[top][1:]]
        for ln in lines[top + 1:end]:
            if ln.strip() and not ln.startswith("  "):
                break
            rows.append(ln)
        said.append(_words("\n".join(rows)))
    name = None
    if at:
        under = [ln.strip() for ln in lines[at[-1] + 1:]]
        first = next((i for i, ln in enumerate(under) if " · " in ln), len(under))
        row = []
        for ln in under[first:]:  # wrapped in a narrow terminal, up to the row of keys
            if not ln or re.match(r"[?←]|enter/esc|esc ", ln):
                break
            row.append(ln)
        m = CHAT_ROW.match(" ".join(row))
        name = _words((m["name"] or "").rstrip("…")) if m else None
    over = [ln for ln in lines[:at[0]] if ln.strip() and not PICTURE.fullmatch(ln)] if at else []
    top = lines[0][1:].strip() if len(at) > 1 and at[0] == 0 else ""
    return _Pane(said, name, len(at) == 1 and len(over) < 5 and any(HEADER.match(ln) for ln in over),
                 any(SCROLLED in ln for ln in lines), time.monotonic(), _words(top.rstrip("…")), top.endswith("…"))


def _fits(pane: _Pane, said: list[str], whole: bool) -> bool:
    """Are the messages on the screen the last ones of this chat? whole: said has its first one too."""
    known = 0
    for i, shown in enumerate(reversed(pane.said)):
        if i == len(said):
            return bool(known) and not whole  # more on the screen than the whole chat has
        one = said[-1 - i]
        if i == len(pane.said) - 1 and pane.top and (pane.top == one or pane.cut and one.startswith(pane.top)):
            return True
        if shown and one and shown != one and not (len(shown) > 11 and one.startswith(shown)):  # cut on the screen
            return False
        known += bool(shown and one)
    return bool(known)


def _named_so(pane: _Pane, said: list[str], whole: bool) -> bool:
    """Is the name under the box this chat's first message?"""
    return bool(pane.name and whole and said and said[0].startswith(pane.name))


def moved(session: str) -> dict | None:
    """The chat this tab went on with, as read() found it: {chat_id, folder}. None: still the one it started with."""
    _recall(session)
    got = _moved.get(session)
    return {k: got[k] for k in ("chat_id", "folder")} if got else None


def unsure(session: str) -> bool:
    """Does the tab's screen show a chat that can't be told from the others?"""
    _recall(session)
    return _apart.get(session) == "unsure"


def _recall(session: str) -> None:
    """What was kept of this tab when the app last ran, once."""
    if session in _recalled:
        return
    _recalled.add(session)
    got = codex_moved.recall(session)
    if got.get("chat_id"):
        _moved.setdefault(session, {k: got[k] for k in ("file", "chat_id", "folder", "base")})
    if got.get("unsure"):
        _apart.setdefault(session, "unsure")


def _say(session: str, what: str) -> None:
    """_apart, and whether it can't be told is kept too: an ended tab has no screen to find it out by again."""
    was = _apart.get(session, "")
    if what:
        _apart[session] = what
    else:
        _apart.pop(session, None)
    if (was == "unsure") != (what == "unsure"):
        _remember(session)


def _remember(session: str) -> None:
    got = _moved.get(session) or {"file": "", "chat_id": "", "folder": "", "base": False}
    codex_moved.remember(session, {**got, "unsure": _apart.get(session) == "unsure"})


def _agrees(session: str, pane: _Pane, held: _Said) -> bool | None:
    """Is the chat on the screen the one held? None: nothing on it says so. A name that isn't the chat's own speaks
    against it also when a long answer has moved your messages off the screen."""
    name = _names.get(held.file)
    named = not pane.name or _named_so(pane, held.said, held.whole) or (name == pane.name if name else not held.whole)
    if not pane.scrolled and any(pane.said):
        return _fits(pane, held.said, held.whole) and named
    if not named:
        return False
    return True if pane.name and held.whole and _apart.get(session) == "new" else None


def _shown_elsewhere(session: str) -> set[str]:
    """The files of the chats that other open tabs show now."""
    now = time.monotonic()
    return {x.file for tab, x in list(_said.items()) if tab != session and not _apart.get(tab)
            and (p := _pane.get(tab)) and now - p.at < TURN_FRESH and _fits(p, x.said, x.whole)}


def _others(ssh: SshMaster, file: str) -> list[dict]:
    """The other chats of the folder (OTHERS), each with what you said in it."""
    try:
        got = json.loads(ssh.run(f"python3 -I -c {shlex.quote(OTHERS)} {shlex.quote(file)}",
                                 timeout=60).stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):  # quiet: said as not to be told, and the next look asks again
        return []
    return [{**o, "said": _yours(events(o["lines"]))} for o in got]


def _goes_on_in(ssh: SshMaster, session: str, file: str) -> tuple[str, bool] | None:
    """(file, whether it goes on from another file) of the chat the tab's screen shows, when it isn't file: after
    /new, /resume and /fork Codex writes to another file, and nothing in its files says which tab writes to which (one
    server of Codex's writes them all). Your messages on the screen and the chat's name do: exactly one other chat must
    have them. _apart says when none or several do."""
    pane, held = _pane.get(session), _said.get(session)
    now = time.monotonic()
    if not pane or now - pane.at > TURN_FRESH or not held or held.file != file or not held.said:
        return None
    if pane.bare and not pane.name:
        _left.setdefault(session, (held.file, held.to, now))
        if now >= _odd.setdefault(session, now + ODD_FOR):  # one that names no chats: /new or only Ctrl+L
            _say(session, "new" if pane.name == "" and session in _named else "unsure")
        return None
    fits = _agrees(session, pane, held)
    left = _left.get(session)
    if left and left[:2] != (held.file, held.to):  # something was said in it since: it goes on itself
        _left.pop(session)
        left = None
    doubt = bool(left) or held.file in _shown_elsewhere(session)  # another chat may have the very same words
    if fits and not doubt:
        _odd.pop(session, None)
        _say(session, "")
        if pane.name and not held.whole:
            _names[held.file] = pane.name
        return None
    if fits is None:
        return None  # nothing to go by: a menu fills the screen
    if now < _odd.setdefault(session, now + ODD_FOR):  # a message is on the screen before it is in the file
        return None
    _odd[session] = now + ODD_AGAIN
    if not fits:  # is it all held, as the file has it?
        _hold(ssh, session, file)
        held = _said[session]
        if _agrees(session, pane, held):
            _say(session, "")
            return None
    others = _others(ssh, file)
    if not pane.scrolled and any(pane.said):
        fit = [o for o in others if _fits(pane, o["said"], o["whole"])]
    else:
        fit = others if pane.name else []
    so = [o for o in fit if _named_so(pane, o["said"], o["whole"])]
    if not so and _fits(pane, held.said, held.whole) and not fits:  # no other chat has the name: /rename gave it
        _names[held.file] = pane.name or ""
        _say(session, "")
        return None
    fit = so or ([] if not any(pane.said) or pane.scrolled else fit)
    taken = _shown_elsewhere(session)
    if fits:
        # the one held has the words too: only a chat written to since the tab left it can be meant
        since = now - left[2] + 1 if left else 0
        fit = [o for o in fit if o["file"] not in taken and (not left or o["ago"] <= since)]
        if left and len(fit) == 1:
            return str(fit[0]["file"]), bool(fit[0]["base"])
        _left.pop(session, None)
        _say(session, "unsure" if fit else "")
        return None
    fit = [o for o in fit if o["later"]] or fit
    free = [o for o in fit if o["file"] not in taken]
    if len(free) == 1:
        return str(free[0]["file"]), bool(free[0]["base"])
    _say(session, "unsure")
    return None


def shows_another(ssh: SshMaster, session: str) -> bool:
    """Right before a message goes, after a look at the screen: does the tab show another chat than the one read? The
    file is read once more first, for the message before this one may be on the screen and not yet held."""
    for wait in (0, 0.7, 0.7):
        time.sleep(wait)
        pane, held = _pane.get(session), _said.get(session)
        if not pane or not held or not held.said:
            return False
        if pane.bare and not pane.name:
            return _apart.get(session) != "new"
        if _agrees(session, pane, held) is not False:
            return False
        _hold(ssh, session, held.file)
        if _agrees(session, pane, _said[session]) is not False:
            return False
    return True


def _first(data: dict) -> _Said:
    """Your messages in a read that began at the chat's start, or at its end."""
    before = [e for b in data.get("before") or [] for e in events(b["lines"])]
    said = _yours(before) + _yours(events(data.get("lines") or []))
    return _Said(data["file"], said[-200:], bool(data.get("whole")) and len(said) <= 200, data["offset"])


def _hold(ssh: SshMaster, session: str, file: str) -> None:
    """Your messages in the tab's chat, read anew from the file."""
    try:
        data = json.loads(ssh.run(read_command(file, -1, READ_MAX), timeout=60).stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):  # quiet: what is held stays, and the view's own read says what is wrong
        return
    if not data.get("waiting"):
        _said[session] = _first(data)


def _keep(ssh: SshMaster, session: str, data: dict, offset: int) -> None:
    """Remember your messages in the tab's chat, for _goes_on_in. Each once: a view that left before its answer came
    asks from the same place again, and two views of one tab ask for the same lines."""
    was = _said.get(session)
    if offset <= 0 or data.get("reset"):
        _said[session] = _first(data)
    elif not was or was.file != data["file"] or offset > was.to:  # what came before isn't held
        _hold(ssh, session, data["file"])
    else:
        new = [d for d in data.get("lines") or [] if d["at"] >= was.to]
        said = was.said + _yours(events(new))
        _said[session] = _Said(was.file, said[-200:], was.whole and len(said) <= 200, max(was.to, data["offset"]))


def read(ssh: SshMaster, session: str, file: str = "", offset: int = -1, ago: float = 0) -> dict:
    """The tab's chat from offset on (-1: its end), as chat_view.read gives Claude's. {waiting: true} until Codex has
    written it (your first message), {waiting, unknown} for a tab HPC Hub can't follow. apart: "new" when the tab began
    another chat in which nothing is said yet, "unsure" when it can't be told which chat it shows. ago: not needed
    here, the tab's screen says when another chat goes on in it (_goes_on_in)."""
    _recall(session)
    kept, new = _moved.get(session), None
    if kept and not file:  # the app was opened again
        file = kept["file"]
    elif kept and (m := CHAT.match(posixpath.basename(file))) and m[1] != kept["chat_id"]:
        new = kept["file"], kept["base"]  # the tab went on and this view hasn't heard: a lost answer, or a second view
    if not file:
        try:
            codex_where.parse_tab(session)
        except ValueError:  # quiet: not a tab HPC Hub can follow: the app says so
            return {"waiting": True, "unknown": True}
        if time.monotonic() - _looked.get(session, -LOOK_EVERY) < LOOK_EVERY:
            return {"waiting": True}
        _looked[session] = time.monotonic()  # before it: a look that fails waits for the next one too
        found = codex_where.find(ssh, session)
        if not found or not found.path:
            return {"waiting": True}
        _looked.pop(session, None)
        file = found.path
    reset, new = False, new or _goes_on_in(ssh, session, file)
    if new:  # one begun after it comes after what the view holds; a fork or one taken up again takes its place
        reset = new[1] or posixpath.basename(new[0]) < posixpath.basename(file)
        file, offset = new[0], -1 if reset else 0
    first = READ_MAX
    while True:
        res = ssh.run(read_command(file, offset, first), timeout=60)
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))
        if data.get("waiting"):
            return {"waiting": True}
        if offset >= 0 or not data["trimmed"] or first >= LINE_MAX or events(data.get("lines") or []):
            break
        first = min(first * 2, LINE_MAX)  # its end is one very long line: back further, or the chat opens empty
    if isinstance(data.get("working"), bool):
        _turn[session] = (data["working"], time.monotonic())
    _file[session] = (data["file"], data["offset"])
    lines = data.get("lines") or []
    cwd = next((d["payload"]["cwd"] for d in reversed(lines) if d.get("type") in ("session_meta", "turn_context")
                and d["payload"].get("cwd")), "")
    items = events(lines)
    before = [e for b in data.get("before") or [] for e in chat_view.own_ids(events(b["lines"]), b["file"])]
    if new:
        _moved[session] = {"file": data["file"], "chat_id": CHAT.match(posixpath.basename(data["file"]))[1],
                           "folder": cwd or (kept or {}).get("folder", ""), "base": new[1]}
        _odd.pop(session, None)
        _left.pop(session, None)
        _apart.pop(session, None)
        _remember(session)
    _keep(ssh, session, data, offset)
    return {**({"apart": _apart[session]} if session in _apart else {}),
            "file": data["file"], "offset": data["offset"], "size": data["size"], "trimmed": data["trimmed"],
            "reset": reset or data.get("reset", False), "cwd": cwd,
            "events": before + chat_view.own_ids(items, data["file"]), "links": [], "now": used(lines)}


def used(lines: list[dict]) -> dict:
    """The model and level of the latest turn in these lines. The line under Codex's box says them too (_using), but it
    isn't there while Codex works, asks, or has ended (2027-01-01 report: "why doesn't it show what model")."""
    for d in reversed(lines):
        if d.get("type") == "turn_context" and d["payload"].get("model"):
            return {"model": d["payload"]["model"], "effort": d["payload"].get("effort") or ""}
    return {}


# -- the conversation, as the Chat view shows it --------------------------------------------------------

ANSI = chat_view.ANSI
CONTEXT = ("<environment_context>", "<user_instructions>", "# AGENTS.md instructions", "<turn_aborted>")


def _texts(content) -> str:
    """The text parts of a message's content ([{type: text | Text | input_text | output_text, text}]) or a string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


def _args(v) -> dict:
    """A tool call's arguments: JSON text, or already parsed."""
    if isinstance(v, dict):
        return v
    try:
        d = json.loads(v) if isinstance(v, str) else {}
    except ValueError:  # quiet: arguments that aren't JSON: the card shows none
        return {}
    return d if isinstance(d, dict) else {}


def command_line(cmd) -> str:
    """["/usr/bin/bash", "-lc", "make test"] reads as make test; a plain list as the line it would be typed as."""
    if isinstance(cmd, str):
        return cmd
    if not isinstance(cmd, list) or not all(isinstance(c, str) for c in cmd):
        return ""
    if len(cmd) >= 3 and cmd[-2] in ("-lc", "-c") and cmd[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh"):
        return cmd[-1]
    return " ".join(shlex.quote(c) for c in cmd)


def _path(p) -> str:
    return p[len("file://"):] if isinstance(p, str) and p.startswith("file://") else p if isinstance(p, str) else ""


PATCH_FILE = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+)$")


def patch_files(patch: str) -> list[dict]:
    """apply_patch's text (*** Begin Patch, *** Update File: x, hunks, *** End Patch) as one change per file:
    {path, change: add | update | delete, diff: the hunk lines}."""
    out: list[dict] = []
    for ln in patch.splitlines():
        m = PATCH_FILE.match(ln)
        if m:
            out.append({"path": m.group(2).strip(), "change": m.group(1).lower(), "diff": []})
        elif out and ln.startswith("*** Move to: "):
            out[-1]["move"] = ln[len("*** Move to: "):].strip()
        elif out and not ln.startswith("*** "):
            out[-1]["diff"].append(ln)
    for f in out:
        f["diff"] = "\n".join(f["diff"])
    return out


def _patch_event(uid: str, path: str, change: str, diff: str = "", content: str = "", move: str = "") -> dict:
    """One file's change as the view's Patch card (model.ts describe)."""
    inp = {"file_path": path, "change": change}
    if content:
        inp["content"] = content
    if diff:
        inp["diff"] = diff
    if move:
        inp["move_path"] = move
    return {"kind": "tool", "id": uid, "name": "Patch", "input": inp}


def _done(out: list[dict], tool: str, text: str = "", error: bool = False) -> None:
    out.append({"kind": "result", "id": f"{tool}-r", "tool": tool, "text": ANSI.sub("", text), "error": error})


def _item(it: dict, uid: str, out: list[dict]) -> None:
    """One item_completed (Codex 0.15x on)."""
    kind = it.get("type")
    if kind == "UserMessage":
        text = _texts(it.get("content")).strip()
        if text and not text.startswith(CONTEXT):
            out.append({"kind": "user", "id": uid, "text": text})
    elif kind == "AgentMessage":
        text = _texts(it.get("content")).strip()
        if text:
            out.append({"kind": "text", "id": uid, "text": text})
    elif kind == "Reasoning":
        parts = it.get("summary_text") or it.get("summary") or []
        text = "\n\n".join(p if isinstance(p, str) else p.get("text") or "" for p in parts
                           if isinstance(p, (str, dict))).strip() if isinstance(parts, list) else ""
        if text:
            out.append({"kind": "tool", "id": uid, "name": "Thinking", "input": {"text": text}})
            _done(out, uid)
    elif kind == "CommandExecution":
        out.append({"kind": "tool", "id": uid, "name": "Bash", "input": {"command": command_line(it.get("command"))}})
        text = it.get("aggregated_output")
        if not isinstance(text, str):
            text = "\n".join(x for x in (it.get("stdout"), it.get("stderr")) if isinstance(x, str) and x)
        code = it.get("exit_code")
        _done(out, uid, text, it.get("status") in ("failed", "declined") or (isinstance(code, int) and code != 0))
    elif kind == "FileChange":
        changes = it.get("changes") if isinstance(it.get("changes"), dict) else {}
        failed = it.get("status") in ("failed", "declined")
        for n, (path, c) in enumerate(changes.items()):
            c = c if isinstance(c, dict) else {}
            tid = f"{uid}-{n}"
            out.append(_patch_event(tid, _path(path), str(c.get("type") or "update"), str(c.get("unified_diff") or ""),
                                    str(c.get("content") or ""), _path(c.get("move_path") or "")))
            _done(out, tid, str(it.get("stderr") or "") if failed else "", failed)
    elif kind == "Extension" and str(it.get("kind", "")).startswith("web"):
        action = it.get("action") if isinstance(it.get("action"), dict) else {}
        found = [r for r in it.get("results") or [] if isinstance(r, dict)]
        listed = "\n".join(" · ".join(str(r[k]) for k in ("title", "url") if r.get(k)) for r in found)
        if action.get("type") == "openPage" and action.get("url"):
            out.append({"kind": "tool", "id": uid, "name": "WebFetch", "input": {"url": action["url"]}})
        else:
            queries = [q for q in action.get("queries") or [] if isinstance(q, str)]
            query = action.get("query") or it.get("query") or " · ".join(queries)
            out.append({"kind": "tool", "id": uid, "name": "WebSearch", "input": {"query": query or ""}})
        _done(out, uid, listed)
    elif kind == "ImageView":
        out.append({"kind": "tool", "id": uid, "name": "Read", "input": {"file_path": _path(it.get("path"))}})
        _done(out, uid)


def _output(p: dict) -> tuple[str, bool]:
    """A tool call's output (Codex before 0.15x): its text, and whether it failed."""
    raw = p.get("output")
    text = _texts(raw) if isinstance(raw, list) else raw if isinstance(raw, str) else ""
    error = False
    try:
        d = json.loads(text) if text.startswith("{") else None
    except ValueError:  # quiet: plain text output, shown as it is
        d = None
    if isinstance(d, dict) and "output" in d:  # shell: {"output": "...", "metadata": {"exit_code": 1}}
        meta = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
        error = isinstance(meta.get("exit_code"), int) and meta["exit_code"] != 0
        text = str(d.get("output") or "")
    m = re.search(r"^Process exited with code (\d+)$", text, re.M)  # exec_command
    if m and m.group(1) != "0":
        error = True
    return text, error


def _call(p: dict, uid: str, out: list[dict]) -> None:
    """A response_item tool call (Codex before 0.15x): one or more of the view's tool items."""
    kind, name = p.get("type"), str(p.get("name") or "")
    tid = str(p.get("call_id") or uid)
    if name in SKIP:
        return
    if kind == "local_shell_call":
        action = p.get("action") if isinstance(p.get("action"), dict) else {}
        command = command_line(action.get("command"))
        out.append({"kind": "tool", "id": tid, "name": "Bash", "input": {"command": command}})
        return
    if kind == "web_search_call":
        action = p.get("action") if isinstance(p.get("action"), dict) else {}
        out.append({"kind": "tool", "id": tid, "name": "WebSearch", "input": {"query": str(action.get("query") or "")}})
        _done(out, tid)  # its results go to the model only
        return
    args = _args(p.get("arguments") if kind == "function_call" else p.get("input"))
    if name == "apply_patch":
        patch = p.get("input") if kind == "custom_tool_call" and isinstance(p.get("input"), str) else \
            str(args.get("input") or args.get("patch") or "")
        files = patch_files(patch)
        for n, f in enumerate(files):  # each file its own card; the call's output goes on the first
            out.append(_patch_event(tid if n == 0 else f"{tid}-{n}", f["path"], f["change"],
                                    f["diff"] if f["change"] != "add" else "",
                                    "\n".join(x[1:] for x in f["diff"].splitlines()) if f["change"] == "add" else "",
                                    f.get("move", "")))
            if n:
                _done(out, f"{tid}-{n}")
        if not files:
            out.append({"kind": "tool", "id": tid, "name": "Patch", "input": {"file_path": "", "change": "update"}})
    elif name in ("shell", "container.exec", "shell_command", "exec_command"):
        cmd = args.get("command") if "command" in args else args.get("cmd")
        out.append({"kind": "tool", "id": tid, "name": "Bash", "input": {"command": command_line(cmd)}})
    elif name == "update_plan":
        plan = [s for s in args.get("plan") or [] if isinstance(s, dict)]
        out.append({"kind": "tool", "id": tid, "name": "TodoWrite", "input": {"todos": [
            {"content": str(s.get("step") or ""), "status": str(s.get("status") or "pending")} for s in plan]}})
    elif name == "view_image":
        out.append({"kind": "tool", "id": tid, "name": "Read", "input": {"file_path": str(args.get("path") or "")}})
    else:
        out.append({"kind": "tool", "id": tid, "name": name or "tool", "input": args})


def _event(d: dict, out: list[dict]) -> None:
    """One kept line's items, added to out."""
    kind = d.get("type")
    p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
    uid = f"c{d.get('at', len(out))}"
    if kind == "compacted":
        out.append({"kind": "note", "id": uid, "text": t("backend.chat.compacted")})
    elif kind == "event_msg":
        typ = p.get("type")
        if typ == "item_completed" and isinstance(p.get("item"), dict):
            _item(p["item"], str(p["item"].get("id") or uid), out)
        elif typ == "user_message":
            text = str(p.get("message") or "").strip()
            if text and not text.startswith(CONTEXT):
                out.append({"kind": "user", "id": uid, "text": text})
        elif typ == "agent_message" and str(p.get("message") or "").strip():
            out.append({"kind": "text", "id": uid, "text": str(p["message"]).strip()})
        elif typ == "agent_reasoning" and str(p.get("text") or "").strip():
            out.append({"kind": "tool", "id": uid, "name": "Thinking", "input": {"text": str(p["text"]).strip()}})
            _done(out, uid)
        elif typ == "turn_aborted":
            out.append({"kind": "note", "id": uid, "text": t("backend.chat.stopped")})
        elif typ == "error" and str(p.get("message") or "").strip():
            out.append({"kind": "note", "id": uid, "text": str(p["message"]).strip()})
        elif typ == "warning" and str(p.get("message") or "").strip():
            out.append({"kind": "note", "id": uid, "text": str(p["message"]).strip(), "warn": True})
    elif kind == "response_item":
        typ = p.get("type")
        if typ in ("function_call_output", "custom_tool_call_output"):
            text, error = _output(p)
            tool = str(p.get("call_id") or "")
            out.append({"kind": "result", "id": f"{uid}-r", "tool": tool, "text": ANSI.sub("", text), "error": error})
        else:
            _call(p, uid, out)


def events(lines: list[dict]) -> list[dict]:
    """Codex's chat lines (as the script keeps them) as the view's items: your messages and Codex's, its commands
    and edits with their output, reasoning summaries when Codex writes them, and notes. Ids come from Codex's own
    ids or where the line starts in the file, so a line read again gives the same item."""
    out: list[dict] = []
    for d in lines:
        if isinstance(d, dict):
            _event(d, out)
    return out


# -- what waits on you, from the screen -----------------------------------------------------------------
# Codex's pane, bottom up: a footer (the model and folder, "? for shortcuts"), its input box ("› " then what you
# typed, or a dim "Ask Codex to do anything"), and above it "• Working (12s • esc to interrupt)" while it works.
# A question (run this command? make these edits? trust this folder?) takes the box's place: a numbered list with
# › on the picked choice, and "Press enter to confirm or esc to cancel" under it.

TERMINAL_CODES = chat_view.TERMINAL_CODES
COMPOSER = re.compile(r"^› ?")
# Codex 0.172's own menus say "enter select · esc back" (/model) and "enter continue · esc skip" (its update offer)
MENU_HINTS = ("enter to confirm", "esc to cancel", "press enter", "enter to continue", "to select", "enter to submit",
              "enter select", "esc back", "enter default", "enter continue", "esc skip",
              "esc close", "esc to close", "esc to exit")
# the footer under the box: "GPT-6-Astra medium · ~/survey", the model and reasoning level in use
LEVELS = "minimal|low|medium|high|extra high|xhigh|max|ultra|persistent|default"
USING = re.compile(rf"^\s*([^\s∞][^∞]*?) ({LEVELS}) · ", re.I)  # not "∞ Persistent · ", a notice
OVERLAY_HINTS = ("esc close", "esc to close", "esc to exit", "esc back", "esc to cancel")
SPLIT_COL_MIN = 20
SPLIT_EDGES = "│╰└┴╭┌┬├"


def _width(c: str) -> int:
    """The columns a character takes: two for Chinese, Japanese, Korean and most emoji, none for a loose accent."""
    if unicodedata.category(c) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


def _columns(line: str) -> int:
    return sum(map(_width, line))


def _edge(line: str, col: int) -> int | None:
    """Where in line a panel's border stands at column col, or None."""
    at = 0
    for i, c in enumerate(line):
        if at >= col and _width(c):
            return i if at == col and c in SPLIT_EDGES else None
        at += _width(c)
    return None


def _cut_raw(raw_row: str, n: int) -> str:
    """The prefix of raw_row covering its first n visible characters (ANSI codes kept)."""
    seen = 0
    pos = 0
    for m in TERMINAL_CODES.finditer(raw_row):
        gap = m.start() - pos
        if seen + gap >= n:
            return raw_row[:pos + (n - seen)]
        seen += gap
        pos = m.end()
    return raw_row[:pos + max(0, n - seen)]


def _left_pane(lines: list[str], raw: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Strip a right-hand side/preview panel (vertical │ border at the bottom) so it never leaks into the box."""
    tail = lines[-6:]
    if len(tail) < 3:
        return lines, raw, []

    def bars(col: int) -> int:
        return sum(1 for ln in tail if (i := _edge(ln, col)) is not None and ln[i] == "│")
    bottom = tail[-1]
    borders = (_columns(bottom[:i]) for i, c in enumerate(bottom) if c in "│╰└┴")
    col = next((c for c in borders if c >= SPLIT_COL_MIN and bars(c) >= 3), None)
    if col is None:
        return lines, raw, []
    edges = [_edge(ln, col) for ln in lines]
    side_panel = [text for ln, i in list(zip(lines, edges))[-6:] if i is not None and (text := ln[i + 1:].strip())]
    out_lines = [ln if i is None else ln[:i].rstrip() for ln, i in zip(lines, edges)]
    out_raw = [rln if i is None else _cut_raw(rln, i) for rln, i in zip(raw, edges)]
    while out_lines and not out_lines[-1].strip():
        out_lines.pop()
        out_raw.pop()
    return out_lines, out_raw, side_panel


def _dim(raw_row: str) -> bool:
    """Does the text after › start dim (SGR 2) or grey: Codex's hint in an empty box, not something typed?"""
    after = raw_row[raw_row.find("›") + 1:] if "›" in raw_row else raw_row
    m = re.match(r"(?:\x1b\[[0-9;]*m| )*", after)
    styles = re.findall(r"\x1b\[([0-9;]*)m", m.group(0) if m else "")
    params = [p for s in styles for p in s.split(";")]
    return "2" in params or "90" in params


# the last row under the box: "? for shortcuts" while it is empty, "tab to queue message" with text in it at work, none
# with text otherwise. A notice may stand at its right
UNDER = re.compile(r"^  (?:← for agents · \? for shortcuts|← for agents|\? for shortcuts|tab to queue message)"
                   r"(?: {3,}(?:⚠ .*|∞ Persistent(?: · ⚠ .*)?))?$")
MODE_ROW = re.compile(r"^ {3,}\S+ mode \(shift\+tab to cycle\)$")  # at the right, under the others on a narrow pane
# the footer's rows, whole, where no empty row stands over them: words like "for agents" in a draft are the draft's
FOOTER_USING = re.compile(rf"  \S.* (?:{LEVELS}) · [~/].*", re.I)
FOOTER_HINTS = re.compile(
    r"  (?:(?:← for agents|\? for shortcuts|esc to interrupt|\d+% context left)(?:\s*·\s*|\s{2,}|$))+", re.I)
# the same, alone while there is text in the box
NOTICE_ROW = re.compile(r"^ {3,}(?:∞ Persistent$|(?:∞ Persistent · )?⚠ \d+ warnings? · f2 to view$)")
FOOT_REACH = 8  # rows the footer takes at most: on a narrow pane the folder and the chat's name go on over several


RULE = re.compile(r"^─{10,}$")


def _edge_under(lines: list[str]) -> int:
    """The rule right under the input box of Codex 0.180: the footer starts after it, or the pane ends with it, where a
    low pane has no room for a footer. -1 without one."""
    at = _foot(lines) - 1
    at = at if at >= 0 else len(lines) - 1
    return at if at >= 0 and RULE.match(lines[at]) else -1


def _ruled(lines: list[str]) -> tuple[int, int] | None:
    """The input box of Codex 0.180, which stands between two rules over the whole pane: its first row, and the rule
    under it. None without one, or with a text so long that its first rows are out of sight (an arrow at its right)."""
    end = _edge_under(lines)
    if end < 0:
        return None
    top = next((i for i in range(end - 1, -1, -1) if lines[i].strip() and not lines[i].startswith("  ")), -1)
    if top < 1 or lines[top - 1] != lines[end] or not COMPOSER.match(lines[top]) \
            or _choices(lines, top, end):
        return None
    return None if any(re.search(r" [↑↓]$", ln) and _columns(ln) == _columns(lines[end]) for ln in lines[top:end]) \
        else (top, end)


def _compact(lines: list[str]) -> int:
    """Where the footer starts right under the box, with no empty row between: its model's row, and one of hints at
    most. -1 when the pane ends in something else."""
    at = len(lines) - (1 if lines and FOOTER_HINTS.fullmatch(lines[-1]) else 0) - 1
    return at if at > 0 and FOOTER_USING.fullmatch(lines[at]) and lines[at - 1].strip() else -1


def _foot(lines: list[str]) -> int:
    """Where the rows under Codex's input box start: an empty row over them, its model, level, folder and the chat's
    name (as many rows as they need), and a row of hints, which stands alone while Codex starts. -1 when the pane ends
    in something else."""
    at = len(lines)
    while at and len(lines) - at < FOOT_REACH and (
            re.match(r"^  \S", lines[at - 1]) or MODE_ROW.match(lines[at - 1])
            or NOTICE_ROW.match(lines[at - 1])):
        at -= 1
    rows = lines[at:]
    over = lines[at - 1] if at else "?"  # an empty row, or the box itself
    if not rows or over.strip() and not COMPOSER.match(over) and not RULE.match(over) or any(_hint(ln) for ln in rows):
        return -1
    # a very narrow pane breaks it before the folder
    first = rows[0] + (rows[1][1:] if rows[1:] and rows[1].startswith("  · ") else "")
    if USING.match(first + " ") and not re.match(r"^  (?:\$|\d+\.) ", rows[0]):
        return at
    return at if len(rows) == 1 and UNDER.match(rows[0]) else -1


def _lost(lines: list[str]) -> bool:
    """Is the pane full of a text whose first row is above it, as a long one in the box is? Not Codex's first page."""
    if _edge_under(lines) >= 0:  # a box between rules that can't be read whole
        return True
    rows = [ln for ln in lines[-12:] if ln.strip()]
    return len(rows) > 7 and all(ln.startswith("  ") for ln in rows) and not any("OpenAI Codex" in ln for ln in rows)


def _hint(row: str) -> bool:
    """Is this the row of hints under a question or a menu ("Press enter to confirm or esc to cancel")?"""
    return bool(re.match(r"^  ?(?:press )?(?:enter|esc|space|tab|↑/↓|y/n)\b", row, re.I)) and not UNDER.match(row) \
        and any(h in row.lower() for h in MENU_HINTS)


def _asks(lines: list[str]) -> bool:
    """Does the pane end in a question or a menu of Codex's, in a form the view can't read? Its hints say so, or its
    choices, one of them marked. A pane that shows neither may be a long message in the box: that is not a question."""
    if any(_hint(ln) for ln in lines[-4:]):
        return True
    rows = [i for i in range(max(0, len(lines) - 30), len(lines)) if re.match(r"^[› ] ?\d+\. \S", lines[i])]
    marked = [i for i in rows if lines[i].startswith("›")]
    return bool(marked) and len(rows) > 1 and not any(ln.startswith("› ") for ln in lines[marked[-1] + 1:])


def _choices(lines: list[str], top: int, end: int) -> bool:
    """Is this › row the marked choice of a question of Codex's, and no list you typed? Its choices name their keys
    ("1. Yes, proceed (y)"), or what it asks stands over them."""
    if not re.match(r"^›\s*\d+\. ", lines[top]):
        return False
    asked = next((i for i in range(top - 1, -1, -1) if re.match(r"^[•›] ", lines[i])), -1)
    return any(re.search(r"\((?:[a-z]|esc)\)$", ln) for ln in lines[top:end]) or any(
        re.match(r"^  Would you like to ", ln) for ln in lines[asked + 1:top])


def _box(lines: list[str]) -> tuple[int, int] | None:
    """Codex's input box, its first row and the one after its last, or None: the › row over the rows that stand under
    the box, with only its own lines between them."""
    if _edge_under(lines) >= 0:
        return _ruled(lines)
    end = _compact(lines)
    end = _foot(lines) if end < 0 else end
    for i in range(end - 1, max(-1, end - 60), -1):
        if re.match(r"^  (?:Would you like to |Do you want to )", lines[i]):
            return None  # it may be a question that is still being drawn
        if COMPOSER.match(lines[i]):
            return None if _choices(lines, i, end) else (i, end)
        if lines[i].strip() and not lines[i].startswith("  "):
            return None
    return None


def _draft(lines: list[str], raw: list[str], where: tuple[int, int]) -> str:
    """What is in the box, not sent; "" when it shows only its hint."""
    top, end = where
    if _dim(raw[top]):
        return ""
    width = max(_columns(ln) for ln in lines)  # about the pane's: Codex wraps a long line short of it
    text = COMPOSER.sub("", lines[top], count=1)
    for k in range(top + 1, end):  # a line Codex wrapped goes on with a space, a new line of yours with a break
        text += (" " if _columns(lines[k - 1]) >= width - 12 else "\n") + lines[k][2:]
    return text.strip()


def _at_work(lines: list[str], top: int) -> bool:
    """Does the row over the box say "• Working (12s • esc to interrupt)"? A narrow pane cuts it short. Messages that
    wait may stand between."""
    for ln in reversed(lines[max(0, top - 12):top]):
        if ln.strip() and not RULE.match(ln) and not ln.startswith(("  ", "• Queued ")):
            return bool(re.match(r"^[•◦] [^(•]*\([^()]* • (?:esc to interrupt\)$|[esc to interup]*…$)", ln))
    return False


def parse_screen(text: str, working: bool = False) -> dict:
    """Codex's pane (with its colours, or as plain text) in the shape chat_view.parse_screen gives Claude's: busy,
    background (never: Codex has no Ctrl+B), mode (always ask: Codex has no modes to switch), ask (a question with
    its choices; with none when Codex shows something only the terminal can answer), ready, box and draft.
    working: Codex's file says a turn is going on (busy even when the pane doesn't say so)."""
    raw = text.splitlines()
    lines = [TERMINAL_CODES.sub("", ln).rstrip() for ln in raw]
    while lines and not lines[-1].strip():
        lines.pop()
        raw.pop()
    whole = lines  # with a panel at the right, as the pane has the rows: what the keys are checked against
    lines, raw, side_panel = _left_pane(lines, raw)
    panel_open = any(h in "\n".join(side_panel).lower() for h in OVERLAY_HINTS)
    where = _box(lines)
    ask = None
    if form := chat_forms.codex(whole):
        # "GPT-6.2-Sol            Fast, go-to model ..." (a name and its note in columns): "GPT-6.2-Sol · Fast, ..."
        options = [{**o, "label": re.sub(r"\s{2,}", " · ", o["label"])} for o in form.options(numbered=False)]
        ask = {"question": whole[form.asked].strip(), "detail": "", "options": options, "permission": False,
               "rows": chat_ask.rows_of(whole[form.asked:form.end]), "pane": chat_ask.rows_of(whole[form.asked:])}
    elif not where and _asks(lines):
        # a menu or a screen of Codex's this view can't read: say so, and the terminal answers it
        ask = chat_view.waiting("ChatGPT", whole)
    busy = not ask and (working or _at_work(lines, where[0] if where else len(lines)))
    if not ask and panel_open:  # Codex works on behind it: still busy, with Stop
        ask = {**chat_view.waiting("ChatGPT", whole), "question": t("backend.chat.menuOpen", agent="ChatGPT")}
        if where:  # from the box down: the working row over it moves all the time
            ask["pane"] = chat_ask.rows_of(whole[where[0]:])
    up = where is not None and not ask
    if not up and _signing_in(lines):
        ask = chat_view.sign_in("ChatGPT", whole, ask)
    out = {"busy": busy, "background": False, "mode": "ask", "ask": ask, "ready": up or bool(ask), "box": up,
           "draft": _draft(lines, raw, where) if up else "", "using": _using(lines)}
    if not up and not ask and _lost(lines):
        out["lost"] = True
    if up:  # what a message is typed into (chat_ask.guarded), with the rows under it
        # its last row is an empty one, or, where the footer stands right under it, your text's
        last = where[1] - (_compact(lines) != where[1] and not RULE.match(lines[where[1]]))
        out["at"] = {"box": chat_ask.rows_of(whole[where[0]:]), "rows": (where[0], last),
                     "high": where[1] - where[0]}
    if warn := chat_view.limit_warning(lines):
        out["warning"] = warn
    return out


SIGN_IN = (
    "sign in with chatgpt",
    "device code authorization",
    "enter this one-time code",
    "auth.openai.com/codex/device",
    "select login method",
)


def _signing_in(lines: list[str]) -> bool:
    bottom = "\n".join(lines[-30:]).lower()
    return any(words in bottom for words in SIGN_IN)


def _using(lines: list[str]) -> dict:
    """The model and reasoning level Codex shows under its box, for the Chat view's top ({} when it shows none)."""
    for ln, under in zip(reversed(lines[-8:]), ["", *reversed(lines[-8:])]):
        m = USING.match(ln + (under[1:] if under.startswith("  · ") else ""))
        if m and not _hint(ln):  # "enter default · s session" under a menu
            return {"model": m.group(1).strip(), "effort": m.group(2).lower()}
    return {}


def screen(ssh: SshMaster, session: str, node: str = "") -> dict:
    res = chat_view.read_screen(ssh, session, node)
    if nobody := chat_view.over(res, "ask"):
        return nobody
    _pane[session] = pane = _on_pane(res.stdout)
    if pane.name:
        _named.add(session)
    return chat_view.in_box(parse_screen(res.stdout, working(session)), res)


def look(ssh: SshMaster, session: str, node: str = "") -> dict:
    """screen(), with its file asked again whether it works: the last read can be seconds old, and an Esc on a Codex
    that has stopped goes back to an earlier message (chat.stop)."""
    if at := _file.get(session):
        read(ssh, session, *at)
    return screen(ssh, session, node)


def working(session: str) -> bool:
    """Is Codex working, as its file said at the last read (the view reads it every couple of seconds)?"""
    busy, at = _turn.get(session, (False, 0.0))
    return busy and time.monotonic() - at < TURN_FRESH


send_at_once = chat_view.send_at_once
clear_whole = chat_view.clear_whole


def send_command(session: str, text: str, draft: str = "", node: str = "") -> str:
    """Your message into Codex as one paste, then Enter; what sat in its input box is emptied first (the same keys
    as Claude's box takes: start or end of a line, cut, join)."""
    return chat_view.send_command(session, text, draft, node)


def clear_command(session: str, draft: str, node: str = "", high: int = 0) -> str:
    """Empty Codex's input box without sending (its box takes Claude's keys)."""
    return chat_view.clear_command(session, draft, node, high)


def key_command(session: str, key: str, node: str = "") -> str:
    """An answer's keys: move:+N (down N choices, then Enter), escape (stop Codex, or say no), enter."""
    if key not in ("escape", "enter") and not chat_view.MOVE.fullmatch(key):
        raise ValueError(t("backend.chat.notAKeyFor", agent="ChatGPT", pressed=key))
    return chat_view.key_command(session, key, node)


MODELS_FILE = '"${CODEX_HOME:-$HOME/.codex}/models_cache.json"'  # Codex's own list: names, notes, reasoning levels


def models_from(text: str) -> list[dict]:
    """The models Codex's /model menu lists (visibility "list"), in its order: {slug, name, note, default, efforts:
    [{value, note}]}. [] when the file is missing or not what Codex writes."""
    try:
        data = json.loads(text)
    except ValueError:  # quiet: no models file (Codex not run yet): the menu has its own list
        return []
    found = data.get("models") if isinstance(data, dict) else None
    out = []
    for m in found if isinstance(found, list) else []:
        if not isinstance(m, dict) or m.get("visibility", "list") != "list" or not m.get("slug"):
            continue
        efforts = [{"value": str(e.get("effort")), "note": str(e.get("description") or "")}
                   for e in m.get("supported_reasoning_levels") or [] if isinstance(e, dict) and e.get("effort")]
        out.append({"slug": str(m["slug"]), "name": str(m.get("display_name") or m["slug"]),
                    "note": str(m.get("description") or ""), "default": str(m.get("default_reasoning_level") or ""),
                    "efforts": efforts, "order": m.get("priority") if isinstance(m.get("priority"), int) else 999})
    out.sort(key=lambda m: m["order"])
    for m in out:
        del m["order"]
    return out


def models(ssh) -> list[dict]:
    """The models for the Model menu, from Codex's file on the cluster (the login node: home is shared)."""
    res = ssh.run(f"cat {MODELS_FILE} 2>/dev/null", timeout=30)
    return models_from(res.stdout or "")


def model_command(slug: str = "", effort: str = "") -> str:
    """/model with a name and a level changes them at once, no menu (Codex 0.172: "--reasoning=<level>")."""
    if slug and not re.fullmatch(r"[\w.:-]+", slug):
        raise ValueError(t("backend.chat.notAModel", name=slug))
    if effort and not re.fullmatch(r"[a-z]+", effort):
        raise ValueError(t("backend.chat.notALevel", level=effort))
    if not slug and not effort:
        raise ValueError(t("backend.chat.pickModel"))
    return " ".join(["/model"] + ([slug] if slug else []) + ([f"--reasoning={effort}"] if effort else []))
