"""The Chat view of a Claude tab: the same running Claude as the terminal, shown as a conversation.

Claude writes each conversation to ~/.claude/projects/<folder>/<session id>.jsonl as it goes. HPC Hub starts it with
--session-id (catalog.command), and the tab's tmux name ends in the id's first 8 characters
(hpchub-claude-<job>-<tag>), so the file is found from the tab alone. It is read from where the last read stopped, a
bounded piece at a time; the first read takes only the end of a long chat.

What waits on you (a permission question, a menu) isn't in the file: it is read from the pane's screen
(parse_screen), and answered with keys (KEYS)."""

import base64
import hashlib
import json
import re
import shlex
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass

from ..core.ssh import SshMaster
from ..core.text import t
from ..terminals import tmux
from . import chat_ask, chat_follow, chat_forms, chat_live, chat_mode

READ_MAX = 800_000  # bytes read at once; the first read shows this much of a long chat's end
STRING_MAX = 12_000  # characters kept of any one string (a file's whole text, a long command output)
WORDS_MAX = 400_000  # but of what you and Claude say, a plan or a command: read and copied whole
LINE_MAX = 16 * READ_MAX  # the longest line read whole; a longer one is left out, so the chat goes on past it
FIRST_LINES = 40  # a first read goes back until it holds this many lines and a message of yours (enough())
TAG = re.compile(r"^hpchub-claude-(?:host-|\d*-?)([0-9a-f]{8})$")  # host: a server without Slurm

# Runs on the cluster (python3 3.6+). argv[1]: base64 JSON {tag, session, file, offset, ago, first, before}. Prints one
# JSON object. before > 0: the piece of the file before that byte (the earliest line the view holds), for a scroll to
# the top; first says how big a piece.
SCRIPT = chat_follow.NOW_IN + r'''
import base64, sys
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)
a = json.loads(base64.b64decode(sys.argv[1]).decode())
READ_MAX, STRING_MAX, LINE_MAX, WORDS_MAX = [int(x) for x in sys.argv[2:6]]
root = os.path.realpath(os.path.expanduser("~/.claude/projects"))
def ours(p):
    r = os.path.realpath(p)
    return r.startswith(root + os.sep) and r.endswith(".jsonl")
WHOLE = ("text", "prompt", "plan", "command")
def shrink(v, key="", out=False):  # out: inside what a tool gave back
    if isinstance(v, str):
        most = WORDS_MAX if key in WHOLE and not out else STRING_MAX
        return v if len(v) <= most else v[:most] + "\n[%d more characters]" % (len(v) - most)
    if isinstance(v, list):
        return [shrink(x, key, out) for x in v]
    if isinstance(v, dict):
        out = out or v.get("type") == "tool_result" or key == "toolUseResult"
        return dict((k, shrink(x, "text" if k == "content" and "role" in v else k, out)) for k, x in v.items())
    return v
path = os.path.expanduser(a.get("file") or "")
if path and not ours(path):
    path = ""
if not path and a.get("tag"):
    found = [p for p in glob.glob(os.path.join(root, "*", a["tag"] + "*.jsonl")) if ours(p)]
    found = [p for _, p in aged(found)]
    path = found[-1] if found else ""
offset = int(a.get("offset", -1))
before = int(a.get("before") or 0)
other = False  # another chat goes on in the tab, one that is not the view's own begun anew
if before <= 0:
    was, path = path, now_in(a.get("session") or "", path, a.get("ago") or 0)
    if path != was and a.get("file"):
        at, left = f_begun(path)
        other = f_name(was) not in left and not (a.get("ago") and at >= time.time() - a["ago"] - 2)
        offset = -1 if other else 0  # a chat begun by /clear is read from its start, after what the view holds
if not path:
    print(json.dumps({"waiting": True}))
    sys.exit(0)
try:
    size = os.path.getsize(path)
except OSError:  # quiet: gone since it was found: the app asks again
    print(json.dumps({"waiting": True}))
    sys.exit(0)
start, trimmed, reset = offset, False, other
want = READ_MAX  # bytes this read takes
end_at = size  # where it stops
if before > 0:  # the piece before the earliest line the view holds (read_before)
    want = int(a.get("first") or READ_MAX)
    start, end_at = max(0, min(before, size) - want), min(before, size)
    trimmed = start > 0
elif offset < 0:  # the first read: only the end of a long chat (first: how much of it, read() says)
    want = int(a.get("first") or READ_MAX)
    start = max(0, size - want)
    trimmed = start > 0
elif offset > size:  # a different file now: from its start
    start, reset = 0, True
with open(path, "rb") as f:
    f.seek(start)
    data = f.read(min(want, end_at - start))
    skip = 0
    if trimmed:  # begin at a whole line
        cut = data.find(b"\n")
        skip = cut + 1 if cut >= 0 else len(data)
    # a line longer than one read (a picture Claude looked at) ended in no read, so no read got past it and the chat
    # stood still (2026-12-15: an hour at "Read motivation_7.png"): read on to its end, as far as LINE_MAX. Not for
    # a piece before the view's lines: it ends where they begin, and read_before asks for a bigger piece instead.
    # A read that comes back empty ends it: the file holds less than its size said (written anew meanwhile), and
    # waiting on more would spin on the login node
    more = b"."
    while not before and more and data.rfind(b"\n") < skip and start + len(data) < size and len(data) < LINE_MAX:
        more = f.read(min(READ_MAX, size - start - len(data)))
        data += more
    if not before and more and data.rfind(b"\n") < skip and start + len(data) < size:  # longer still: left out
        pos = start + len(data)
        while pos < size:
            piece = f.read(READ_MAX)
            cut = piece.find(b"\n")
            if cut >= 0:
                start, pos = pos + cut + 1, size
            elif not piece:
                break
            else:
                pos += len(piece)
        data, skip = b"", 0
end = data.rfind(b"\n")  # and stop after one: a line still being written comes next time
done = end + 1 if end >= skip else skip
body = data[skip:done]
lines = []
for raw in body.decode("utf-8", "replace").split("\n"):  # only there: a message may hold other line separators
    try:
        lines.append(shrink(json.loads(raw)))
    except ValueError:  # quiet: a line still being written: read next time
        pass
home = os.path.expanduser("~")
shown = path.replace(home, "~", 1) if path.startswith(home + os.sep) else path
print(json.dumps({"file": shown, "offset": start + done, "start": start + skip, "size": size, "trimmed": trimmed,
                  "windows": len(f_windows), "reset": reset, "lines": lines}))
'''


class NotSaved(RuntimeError):
    """A tab's agent has saved no chat yet (no message went to it): there is nothing to resume. where() raises it, so
    Restart (tools.agent_restart) and Continue (workspace.bring_back) start the agent as it first started instead."""
    kind = "chat-not-saved"


class NotSure(NotSaved):
    """No chat was found, but one may be there: the search couldn't cover the tab's whole time. Restart starts the agent
    as it first started; Continue says so instead of putting a new chat in the tab's place."""
    kind = "chat-not-sure"


def tag_of(session: str) -> str:
    """The session id's first 8 characters, from a Claude tab's tmux name; "" for other tabs."""
    m = TAG.match(session)
    return m.group(1) if m else ""


def read_command(tag: str, file: str = "", offset: int = -1, ago: float = 0, first: int = 0, before: int = 0,
                 session: str = "") -> str:
    a = {"tag": tag, "session": chat_follow.tab(session), "file": file, "offset": offset, "ago": ago,
         "first": first, "before": before}
    args = base64.b64encode(json.dumps(a).encode()).decode()
    return f"python3 -I -c {shlex.quote(SCRIPT)} {args} {READ_MAX} {STRING_MAX} {LINE_MAX} {WORDS_MAX}"


def own_ids(events: list[dict], file: str) -> list[dict]:
    """events with the chat's own mark on the ids that say where a line starts in its file: two chats of a tab (after
    /clear) have lines at the same places, and the view takes an id it holds as the same item read again."""
    chat = hashlib.sha256(file.encode()).hexdigest()[:8]
    for e in events:
        for k in ("id", "tool"):
            if re.match(r"c?\d+(-|$)", str(e.get(k, ""))):
                e[k] = f"{chat}-{e[k]}"
    return events


# -- the conversation, as the Chat view shows it --------------------------------------------------------

# what Claude writes to itself as if you had said it: its notes and reports, each in tags of its own. Newer Claudes say
# whose a line is (origin); for the others, any other tag is yours ("<div> is not centred, why?")
OWN = (r"<(?:command-|local-command-|bash-|task-notification|system-|agent-|teammate-|cross-session-|ide_|"
       r"user-prompt-submit-hook|session-start-hook|user-memory-|new-diagnostics|mcp-)")


def _yours(text: str, origin) -> bool:
    kind = origin.get("kind") if isinstance(origin, dict) else ""
    if kind:
        return kind == "human" or not text.startswith("<")
    return not re.match(OWN + r"|Caveat:", text)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _tagged(text: str, tag: str, cut: bool = False) -> str | None:
    """What the first <tag>…</tag> in text holds, or None. Not a pattern: that looks for the end again from every
    opening tag, minutes for a long text that repeats one without an end (_unpasted and _blocked likewise).
    cut: all of the rest when there is no end, which a very long text lost on the way (shrink())."""
    start = text.find(f"<{tag}>") + len(tag) + 2
    if start <= len(tag) + 1:
        return None
    end = text.find(f"</{tag}>", start)
    return text[start:end] if end >= 0 else text[start:] if cut else None


# what Claude writes as your message when you stop it (Esc, the view's Stop): a note, not something you said
INTERRUPTED = re.compile(r"^\[Request interrupted by user[^\]]*\]$")
SHELL = re.compile(r"^<bash-input>(.*?)(?:</bash-input>)?$", re.S)  # your "!ls"
SHELL_SAID = re.compile(r"<bash-std(?:out|err)>(.*?)(?:</bash-std(?:out|err)>|\Z)", re.S)
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# a long paste, as Claude Code 2.1.3xx writes it into your message:
# <pasted_content id="b253">…</pasted_content id="b253">
# The view's own sends are one paste, so a long message was all tags: it started with "<" (Claude's own notes do) and
# was left out, and its "Sending…" copy never went (2026-12-05: "when she sends long text, it gets stuck").
# The end has the same id, or none.
PASTE = re.compile(r'<pasted_content id="([^"]*)">')
PASTE_END = re.compile(r'</pasted_content(?=(?: id="([^"]*)")?>)')


def _unpasted(text: str) -> str:
    """Your message as you wrote it: a paste's tags taken off, its text kept where it was."""
    if "<pasted_content" not in text:
        return text.strip()
    ends: dict[str | None, list[int]] = {}  # by id, in order
    for m in PASTE_END.finditer(text):
        ends.setdefault(m[1], []).append(m.start())
    out, at = [], 0
    for m in PASTE.finditer(text):
        if m.start() < at:  # inside the paste before it
            continue
        after = [(e[i], key) for key in (m[1], None)
                 if (e := ends.get(key)) and (i := bisect_left(e, m.end())) < len(e)]
        if not after:
            continue
        end, key = min(after, key=lambda a: a[0])
        out += [text[at:m.start()], text[m.end():end].removeprefix("\n").removesuffix("\n")]
        at = text.index(">", end) + 1 if key is None else end + len(f'</pasted_content id="{key}">')
    return "".join([*out, text[at:]]).strip()


def events(lines: list[dict]) -> list[dict]:
    """Claude's conversation lines as the view's items: user and assistant text, tool calls and their results,
    slash commands and notes. Thinking, bookkeeping and Claude's own reminders are left out. Each item names the
    line it came from ("line"), so the view can leave out what a rewind went back on (links)."""
    out: list[dict] = []
    given: list[dict] = []  # messages given to Claude mid-turn, not written again so far
    for d in lines:
        start = len(out)
        _event(d, out)
        line = str(d.get("uuid") or "") if isinstance(d, dict) else ""
        for e in out[start:]:
            e["line"] = line
        # a message given to Claude mid-turn now and then is written again as a plain message: once is enough. Only
        # then: the same words sent twice ("continue") are two messages
        if len(out) == start + 1 and out[-1]["kind"] == "user":
            if d.get("type") == "attachment":
                given.append(out[-1])
            elif again := next((e for e in given if e["text"] == out[-1]["text"]), None):
                given.remove(again)
                out.pop()
        elif any(e["kind"] != "result" for e in out[start:]):  # Claude went on
            given = []
    return out


def links(lines: list[dict]) -> list[list[str]]:
    """[line, the line before it (its parentUuid)] for every line with an id, in file order. Two messages of yours
    one after the other, from the same line, mean the first was stopped before Claude answered and sent again
    (edited, or run into the next one): the view says so on the first (model.ts items). Only that: Claude also
    hangs lines off its own bookkeeping, so other branches say nothing about what you sent."""
    return [[str(d["uuid"]), str(d.get("parentUuid") or "")] for d in lines if isinstance(d, dict) and d.get("uuid")]


def _prompt(p) -> str:
    if isinstance(p, str):
        return p
    return _text(p) if isinstance(p, list) else ""


HOOK_BLOCK = re.compile(r"(\w+) operation blocked by hook:")
BLOCKED = "backend.chat.hookBlockedMessage"  # model.ts HOOK_NOTE says it in English


def _blocked(content: str) -> str:
    """A hook's refusal (Claude's "UserPromptSubmit operation blocked by hook: <why>") as a note, or "". Claude puts
    your message back in its box and writes this only as a system line, which the view left out (2026-11-30 report:
    an authenticator lock refused a message three times, and the chat showed only the text sitting in the box)."""
    content = content.strip()
    m = HOOK_BLOCK.match(content)
    if not m:
        return ""
    why = content[m.end():].strip()
    at = 0
    for part in why.split("Original prompt:")[:-1]:  # your message follows, on a line of its own
        at += len(part)
        if "\n" in part[len(part.rstrip()):]:
            why = why[:at].rstrip()
            break
        at += len("Original prompt:")
    head = t(BLOCKED) if m.group(1) == "UserPromptSubmit" else t("backend.chat.hookBlocked", what=m.group(1))
    return t("backend.chat.hookWhy", head=head, why=why) if why else head


def _said_back(content) -> str:
    """What a tool gave back. A picture or a list of tools is named: the card was empty."""
    said = [ANSI.sub("", _text(content))]
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "image":
            said.append(t("backend.chat.picture"))
        elif isinstance(b, dict) and b.get("type") == "tool_reference":
            said.append(str(b.get("tool_name") or ""))
    return "\n".join(x for x in said if x)


def _local(d: dict, text: str, uid: str, out: list[dict]) -> bool:
    """A / command, a ! shell line, or what one of them said, added to out; False for anything else."""
    if text.startswith("<command-") and (name := _tagged(text, "command-name")) is not None:
        said = " ".join(x for x in (name, _tagged(text, "command-args") or "") if x.strip())
        out.append({"kind": "command", "id": uid, "text": said.strip()})
    elif text.startswith("<local-command-stdout") and (
            printed := _tagged(text, "local-command-stdout", cut=True)) is not None:
        # its rows keep their places: /context draws in columns
        said = re.sub(r"\A(?:[ \t]*\n)+", "", ANSI.sub("", printed)).rstrip()
        if said:
            out.append({"kind": "note", "id": uid, "text": said if "\n" in said else said.strip()})
    elif m := SHELL.match(text):
        out.append({"kind": "tool", "id": uid, "name": "Bash", "input": {"command": m.group(1)}})
    elif text.startswith("<bash-std"):  # < > & come escaped, only those
        said = "\n".join(x.strip("\n") for x in SHELL_SAID.findall(text) if x.strip())
        said = ANSI.sub("", said).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        out.append({"kind": "result", "id": uid, "tool": str(d.get("parentUuid") or ""), "text": said, "error": False})
    else:
        return False
    return True


def _event(d, out: list[dict]) -> None:
    """One conversation line's items, added to out."""
    if not isinstance(d, dict):
        return
    kind, uid = d.get("type"), str(d.get("uuid") or len(out))
    msg = d.get("message") if isinstance(d.get("message"), dict) else {}
    att = d.get("attachment") if kind == "attachment" and isinstance(d.get("attachment"), dict) else {}
    if att.get("type") == "queued_command":
        # a message you sent while Claude was working, given to it between two steps: Claude writes it only as this
        # (2026-11-22 report: a message missing from the chat)
        text = _unpasted(_prompt(att.get("prompt")))
        if text and _yours(text, att.get("origin")):
            out.append({"kind": "user", "id": uid, "text": text})
        return
    if kind == "system" and d.get("subtype") == "compact_boundary":
        out.append({"kind": "note", "id": uid, "text": t("backend.chat.compacted")})
    if kind == "system" and d.get("subtype") == "local_command" and isinstance(d.get("content"), str):
        _local(d, d["content"].strip(), uid, out)  # a command Claude answers itself (/context)
        return
    if kind == "system" and isinstance(d.get("content"), str) and (said := _blocked(d["content"])):
        # hook: the app knows the note by it, in any language ("message": it was your message that was refused)
        out.append({"kind": "note", "id": uid, "text": said,
                    "hook": "message" if said.startswith(t(BLOCKED)) else "other"})
    if kind == "user":
        if d.get("isCompactSummary"):
            out.append({"kind": "note", "id": uid, "text": t("backend.chat.summarized")})
            return
        content = msg.get("content")
        if isinstance(content, list):
            for i, b in enumerate(content):
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append({"kind": "result", "id": f"{uid}-{i}", "tool": b.get("tool_use_id", ""),
                                "text": _said_back(b.get("content")), "error": bool(b.get("is_error"))})
        if d.get("isMeta"):
            return
        text = _unpasted(_text(content))
        if not text and isinstance(content, list) and any(b.get("type") == "image" for b in content
                                                          if isinstance(b, dict)):
            text = t("backend.chat.picture")  # a message that is only a picture
        if not text:
            return
        if INTERRUPTED.match(text):
            out.append({"kind": "note", "id": uid, "text": t("backend.chat.stopped")})
        elif not _local(d, text, uid, out) and _yours(text, d.get("origin")):
            out.append({"kind": "user", "id": uid, "text": text})
    elif kind == "assistant":
        content = msg.get("content")
        for i, b in enumerate(content if isinstance(content, list) else []):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and (b.get("text") or "").strip():
                # Claude Code marks its own errors: signIn is this one, never a reply that only has its words
                expired = d.get("isApiErrorMessage") is True and d.get("error") == "authentication_failed"
                out.append({"kind": "text", "id": f"{uid}-{i}", "text": b["text"].strip(),
                            **({"signIn": True} if expired else {})})
            elif b.get("type") == "tool_use":
                out.append({"kind": "tool", "id": b.get("id") or f"{uid}-{i}", "name": b.get("name", ""),
                            "input": b.get("input") if isinstance(b.get("input"), dict) else {}})


# Runs on the cluster: the chat that goes on in a tab (argv: its tag, its tmux name), and the folder Claude ran in,
# from the first lines that say. Prints {} when there is none.
WHERE = chat_follow.NOW_IN + r'''
import sys
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)
root = os.path.realpath(os.path.expanduser("~/.claude/projects"))
found = [p for _, p in aged(glob.glob(os.path.join(root, "*", sys.argv[1] + "*.jsonl")))
         if os.path.realpath(p).startswith(root + os.sep)]
path, cwd = now_in(sys.argv[2], found[-1] if found else ""), ""
if not path:
    try:
        os.listdir(root)
    except FileNotFoundError:  # quiet: no chat was ever saved here
        pass
    except OSError as e:  # it can't be read now, which doesn't say that there is no chat
        sys.exit("%s: %s" % (e.filename, e.strerror))
    print("{}")
    sys.exit(0)
try:
    with open(path, "rb") as f:
        for n, raw in enumerate(f):
            if n >= 400:
                break
            try:
                line = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:  # quiet: a line still being written, or not JSON
                continue
            if isinstance(line, dict) and isinstance(line.get("cwd"), str) and line["cwd"]:
                cwd = line["cwd"]
                break
except OSError:  # quiet: gone since it was found: its folder isn't known
    pass
print(json.dumps({"chat_id": os.path.basename(path)[:-len(".jsonl")], "folder": cwd}))
'''


def where(ssh: SshMaster, session: str) -> dict:
    """A Claude tab's conversation, also after its session ended: {chat_id, folder} for claude --resume in the same
    folder. The tab's tmux name ends in the first 8 characters of the chat it started with (catalog.command,
    tools.agent_start); chat_follow says which goes on there now."""
    tag = tag_of(session)
    if not tag:
        raise ValueError(t("backend.chat.notOurClaudeChat"))
    res = ssh.run(f"python3 -I -c {shlex.quote(WHERE)} {shlex.quote(tag)} {shlex.quote(chat_follow.tab(session))}",
                  timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.notFound"))
    if not data.get("chat_id"):
        raise NotSaved(t("backend.chat.neverSaved", agent="Claude"))
    return {"chat_id": data["chat_id"], "folder": data.get("folder") or ""}


# Runs on the cluster: seconds since another chat was last written in this one's folder, by its files' times (argv: the
# chat's file, "" when it has none: then a chat of any folder). Prints null when there is no other, and 0 when the
# file is gone, for then nothing is known of its folder.
ELSEWHERE = r"""
import glob, json, os, sys, time
root = os.path.realpath(os.path.expanduser("~/.claude/projects"))
path = os.path.realpath(os.path.expanduser(sys.argv[1])) if sys.argv[1] else ""
last = None
if path and not (path.startswith(root + os.sep) and os.path.isfile(path)):
    last = time.time()
for p in glob.glob(os.path.join(glob.escape(os.path.dirname(path)) if path else os.path.join(root, "*"), "*.jsonl")):
    if os.path.realpath(p) != path:
        try:
            last = max(last or 0, os.path.getmtime(p))
        except OSError:  # quiet: gone since it was listed: it may have been written just before
            last = time.time()
print(json.dumps(None if last is None else max(0, time.time() - last)))
"""


def elsewhere(ssh: SshMaster, file: str) -> float | None:
    """Seconds since a chat other than this one was last written in its folder; None: there is no other. Once a Claude
    ended, nothing says which chats its tab was in: /resume there and back leaves only this."""
    res = ssh.run(f"python3 -I -c {shlex.quote(ELSEWHERE)} {shlex.quote(file)}", timeout=60)
    try:
        return json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))


def enough(lines: list[dict]) -> bool:
    """Does a first read hold enough of the chat: FIRST_LINES lines and a message of yours, or many lines anyway?
    The end of a chat with screenshots in it is a few lines of a megabyte each, so READ_MAX of it was Claude's
    last answer alone, under "Earlier messages are in the terminal" (2026-12-15: "for what prompt?")."""
    if len(lines) >= 10 * FIRST_LINES:
        return True
    return len(lines) >= FIRST_LINES and any(e["kind"] == "user" for e in events(lines))


def read(ssh: SshMaster, session: str, file: str = "", offset: int = -1, ago: float = 0) -> dict:
    """The tab's chat from offset on (-1: its end). ago: seconds since you sent /clear (0: you didn't). reset: another
    chat goes on in the tab (/resume), or the file is a new one: it takes the place of what the view holds."""
    tag = tag_of(session)
    if not tag and not file:
        return {"waiting": True, "unknown": True}
    first = READ_MAX
    while True:
        res = ssh.run(read_command(tag, file, offset, ago, first, session=session), timeout=60)
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))
        if data.get("waiting"):
            return {"waiting": True}
        if data.get("windows", 0) > 1 and chat_follow.look_in_front(ssh, session):
            continue
        lines = data.get("lines") or []
        if offset >= 0 or not data.get("trimmed") or first >= LINE_MAX or enough(lines):
            break
        first = min(first * 2, LINE_MAX)  # a first read of a chat with pictures in it: back further
    cwd = next((d["cwd"] for d in reversed(lines) if isinstance(d, dict) and isinstance(d.get("cwd"), str)), "")
    return {"file": data["file"], "offset": data["offset"], "start": data.get("start", 0), "size": data["size"],
            "trimmed": data["trimmed"], "reset": data.get("reset", False), "cwd": cwd, "events": events(lines),
            "links": links(lines), "now": using(lines)}


def read_before(ssh: SshMaster, session: str, file: str, before: int) -> dict:
    """The piece of the chat before the earliest line the view holds (its start, from read), for a scroll to the
    top: {start, trimmed, events, links}, start 0 and trimmed False once the file's start is held. A READ_MAX piece
    may hold no whole line (a picture): the cluster is asked for a bigger one, doubling up to LINE_MAX."""
    tag = tag_of(session)
    first = READ_MAX
    while True:
        res = ssh.run(read_command(tag, file, before=before, first=first), timeout=60)
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))
        if data.get("waiting"):
            return {"start": 0, "trimmed": False, "events": [], "links": []}
        lines = data.get("lines") or []
        start = int(data.get("start", 0))
        if start == 0 or first >= LINE_MAX or len(lines) >= FIRST_LINES:
            break
        first = min(first * 2, LINE_MAX)
    return {"start": start, "trimmed": start > 0, "events": events(lines), "links": links(lines)}


def using(lines: list[dict]) -> dict:
    """The model and effort of Claude's latest answer in these lines (each answer's line carries them: message.model,
    effort), so the Chat view shows what Claude really uses, not "As started" (2026-12-01 report). {} if none."""
    for d in reversed(lines):
        if not isinstance(d, dict) or d.get("type") != "assistant":
            continue
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        model = msg.get("model") if isinstance(msg.get("model"), str) and not msg["model"].startswith("<") else ""
        effort = d.get("effort") if isinstance(d.get("effort"), str) else ""
        if model or effort:
            return {k: v for k, v in (("model", model), ("effort", effort)) if v}
    return {}


# -- what waits on you, from the screen -----------------------------------------------------------------

BOX = " │|─╭╮╰╯╌┄┈"  # frames and dividers around Claude's questions, never part of what they say
# the input box's edges: a rule across the pane, or the rounded box of older Claudes ("╰────╯")
# Recent Claudes write the session's name into the top one ("───── Claude · Kpath ─"; 2026-11-23, the owner's
# laptop: with it, the box wasn't found and sending said Claude was still starting)
EDGE = re.compile(r"^\s*[╭┌╰└]?─{20,}[╮┐╯┘]?\s*$|^\s*[╭┌]?─{10,} [^─]{1,60} ─+[╮┐]?\s*$")


def _edges(lines: list[str]) -> list[int]:
    """The rows drawn from the pane's edge."""
    return [i for i, ln in enumerate(lines) if EDGE.match(ln) and not ln[0].isspace()]


STATUS_WORDS = ("shift+tab", "for shortcuts", "mode on", "accept edits", "bypass permissions", "esc to interrupt")


def _status_line(lines: list[str]) -> str | None:
    """The rows under Claude's input box, where it says its mode; None while there is no input box (Claude is
    still starting, or a question takes its place). Only these rows: the answer above may mention "plan mode"."""
    edges = _edges(lines)
    if len(edges) < 2 or len(lines) - edges[-1] > 5:
        return None
    below = "\n".join(lines[edges[-1] + 1:]).lower()
    # only a real status line: Claude's welcome box has the same edges, with other words under it
    return below if any(w in below for w in STATUS_WORDS) else None


# the start of Claude's input box: its prompt (❯, then a no-break space in recent Claudes; > in older ones)
PROMPT = re.compile(r"^\s*[❯>][ \u00a0]")
BOX_PROMPT = re.compile(r"^\s*│?\s*[❯>](?:[ \u00a0]|$)")  # also inside the rounded box of older Claudes


BOX_REACH = 30  # rows under the box at most: Claude may list its background tasks or agents there


def _columns(row: str) -> int:
    """The columns a row takes on the pane: two for a wide sign, none for a mark, a joiner or a direction."""
    return sum(0 if unicodedata.category(c) in ("Mn", "Me", "Cf") else 2 if unicodedata.east_asian_width(c) in "WF"
               else 1 for c in row)


# the box's upper edge with the chat's name in it: "──────── Fix the parser ─". A long name leaves no line before it
NAMED = re.compile(r"^(?:─+ | )\S.* ─$")
HISTORY = re.compile(r"^─+ History \d+/\d+ ─+$")  # or with where Up has brought you in what you sent before


def _box_top(row: str, bottom: str) -> bool:
    """Is row the upper edge of the box whose lower one is bottom? As wide as it, a name in it or not. The terminal and
    Claude count some emoji (joined ones, "❤️") differently, so for each of those it may be off by two."""
    if row == bottom or len(row) == len(bottom) and (EDGE.match(row) or HISTORY.match(row)):
        return True
    unsure = 2 * (row.count("\ufe0f") + row.count("\u200d"))
    return bool(NAMED.match(row)) and abs(_columns(row) - _columns(bottom)) <= unsure


def _left(lines: list[str], bottom: int) -> bool:
    """Is there a row at the pane's edge under the box? Claude starts none there; what comes after Claude does, such as
    a shell's prompt, on this computer or on one it was started on by ssh or srun."""
    return any(ln and not ln[0].isspace() for ln in lines[bottom + 1:])


def _box_rows(lines: list[str]) -> tuple[int, int] | None:
    """Where the input box of a Claude that runs is (its two edges), or None."""
    where = _box_shape(lines)
    return None if where and _left(lines, where[1]) else where


def _box_shape(lines: list[str]) -> tuple[int, int] | None:
    """Where Claude's input box is (its two edges), or None. Found by its shape: two
    edges of one width from the pane's edge on, with the prompt right under the first. Some Claudes leave nothing
    under the box once text is in it, others list background tasks there (2026-11-23 reports: "Claude is still
    starting" hours after it started)."""
    edges = _edges(lines)
    under = lines[edges[-1] + 1:] if edges else []
    if chat_forms.waits(under) or any(chat_forms.DOTS.match(ln) or chat_forms.hint_row(ln) for ln in under):
        return None  # a question stands under it, in its place
    for bottom in reversed(edges):  # the lowest pair of edges around the prompt
        if len(lines) - bottom > BOX_REACH:
            break
        for top in range(bottom - 1, -1, -1):
            if top < bottom - 1 and BOX_PROMPT.match(lines[top + 1]) and _box_top(lines[top], lines[bottom]):
                return top, bottom
            if top in edges:
                break
    return None


def shape(text: str) -> str:
    """The screen's layout in counts, for the log when no input box is found: never what it says."""
    lines = [TERMINAL_CODES.sub("", ln).rstrip() for ln in text.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    edges = [i - len(lines) for i, ln in enumerate(lines) if EDGE.match(ln)][-4:]
    prompts = [i - len(lines) for i, ln in enumerate(lines) if BOX_PROMPT.match(ln)][-3:]
    return (f"{len(lines)} rows, rules at {edges or 'none'}, prompts at {prompts or 'none'}, "
            f"mode words under the last rule: {'yes' if _status_line(lines) is not None else 'no'}")


# what an empty box shows, dim; told apart by its style (screen captures keep it) or, in plain text, by its words
HINTS = ('Try "', "Press up to edit queued messages")
STYLED = re.compile(r"\x1b\[[0-9;]*m")
TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


GREYS = {"240", "241", "242", "243", "244", "245", "246", "247", "248"}


def _dim(raw_row: str) -> bool:
    """Is the first thing after the prompt dim (SGR 2) or grey: Claude's hint, not something typed? The style in
    force there, not only a code right before it: while Claude works its prompt is dim too, and tmux then writes one
    code ahead of the prompt for both (2026-12-06 report: "Press up to edit queued messages" came up as a message
    you hadn't sent, and landed in the box)."""
    dim = grey = cursor = False
    past_prompt = "❯" not in raw_row
    i = 0
    while i < len(raw_row):
        m = STYLED.match(raw_row, i)
        if m:
            params = m.group(0)[2:-1].split(";")
            k = 0
            while k < len(params):
                c = params[k]
                if c in ("", "0"):
                    dim = grey = cursor = False
                elif c in ("7", "27"):
                    cursor = c == "7"
                elif c == "2":
                    dim = True
                elif c == "22":
                    dim = False
                elif c == "38":  # a colour by number (38;5;n) or by its parts (38;2;r;g;b)
                    grey = params[k + 1:k + 2] == ["5"] and params[k + 2:k + 3] and params[k + 2] in GREYS
                    k += 2 if params[k + 1:k + 2] == ["5"] else 4
                elif c == "90":
                    grey = True
                elif c == "39" or (c.isdigit() and (30 <= int(c) <= 37 or 91 <= int(c) <= 97)):
                    grey = False
                k += 1
            i = m.end()
            continue
        ch = raw_row[i]
        i += 1
        if not past_prompt:
            past_prompt = ch == "❯"
        elif ch not in " \u00a0":
            # the cursor sits on the first letter of a message Claude suggests, drawn plain: the next one tells
            # (2026-12-11: "when do agents finish?" came up as a message you hadn't sent)
            if cursor and STYLED.sub("", raw_row[i:]).strip(" \u00a0│"):
                continue
            return bool(dim or grey)
    return False


def _draft(lines: list[str], raw: list[str]) -> str:
    """What sits in Claude's input box, not sent: a message it gave back when you stopped it before it answered, or
    the one you went back to with Esc Esc. Typing more would add to it (2026-11-22 report: messages ran together).
    "" for an empty box (or one that shows only Claude's hint) and when there is no box."""
    where = _box_rows(lines)
    if where is None:
        return ""
    top, bottom = where
    rows = lines[top + 1:bottom]
    if not rows or not PROMPT.match(rows[0]) or (top + 1 < len(raw) and _dim(raw[top + 1])):
        return ""
    width = len(lines[bottom])
    text = ""
    for k, row in enumerate(rows):
        part = row[2:] if k else PROMPT.sub("", row, count=1)
        if k:  # a long line Claude wrapped goes on with a space, a new line of yours with a line break
            text += " " if len(rows[k - 1]) >= width - 12 else "\n"
        text += part.replace("\u00a0", " ")
    text = text.strip()
    plain = not any("\x1b[" in r for r in raw)  # no colours to tell by: the hint's own words
    if plain and len(rows) == 1 and text.startswith(HINTS):
        return ""
    return text


# the hints under a menu of Claude's own (/auto-mode-setup, /config, /permissions...) that has no numbered choices
MENU_HINTS = ("esc to cancel", "to navigate", "space to toggle", "esc to close", "esc to exit", "enter to select",
              "enter to confirm", "esc to go back", "enter to continue", "space to select", "esc to reject")


def waiting(agent: str, lines: list[str]) -> dict:
    """An agent asks something in a form the view doesn't know: no choices, the terminal answers it."""
    return {"question": t("backend.chat.waitingInTerminal", agent=agent), "detail": "", "options": [],
            "permission": False, "menu": True, "pane": chat_ask.rows_of(lines[-30:])}  # Esc goes to these rows only


def sign_in(agent: str, lines: list[str], ask: dict | None) -> dict:
    """The agent's sign-in, which only the terminal can work (ask: what was read of it, if anything)."""
    said = {**waiting(agent, lines), "question": t("backend.chat.signIn", agent=agent)}
    return {**(ask or said), "signIn": True}


def _terminal_menu(lines: list[str]) -> dict | None:
    """Something in the input box's place the view has no form for: no choices, and in the view's own words, so it
    says that it is open and offers the terminal or Esc (2026-11-30 report: /auto-mode-setup was open, and sending
    said only "Claude is still starting or has a menu open")."""
    # in one row: in a narrow pane a hint goes on in the next one ("... · esc to", "close")
    under = " ".join(" ".join(lines[-6:]).split()).lower()
    if any(h in under for h in MENU_HINTS):
        title = lines[max((i for i, ln in enumerate(lines) if chat_forms.EDGE.match(ln)), default=-2) + 1:][:1]
        named = title and chat_forms.CLAUDE_MENUS.match(title[0])
        return {**waiting("Claude", lines), "question": named.group(1) if named else
                t("backend.chat.menuOpen", agent="Claude")}
    return waiting("Claude", lines) if chat_forms.waits(lines[-30:]) else None


# Claude's sign-in pages (first start, or /login): its link and a box for the code, which only the terminal can work
SIGN_IN = ("paste code here if prompted", "use the url below to sign in", "opening browser to sign in",
           "select login method")


def _signing_in(lines: list[str]) -> bool:
    """Claude shows its sign-in in place of the input box (2026-12-04 owner: "when user want to login, it won't
    switch from chat to terminal": the view said only that Claude was still starting)."""
    bottom = "\n".join(lines[-30:]).lower()
    return any(words in bottom for words in SIGN_IN)


def _unframed(ln: str) -> str:
    """A row of a question without Claude's frame around it, its own indent kept."""
    return ln.strip(BOX) if ln.startswith("│") else re.sub(r"^ ?(?:│ ?)?", "", ln).rstrip()


def _question(lines: list[str], form: chat_forms.Form) -> dict:
    """What a form asks, all of it that the pane shows: {question, detail, options, permission, rows, pane} and, with
    rows missing, cut (how many; -1: some) and what chat_ask needs to find them."""
    start, cut, opened = form.edge + 1, 0, 0
    if form.kind in ("permission", "plan"):
        # the line it starts under, as wide as the one under what Claude wants to do (a plan has a third one)
        width = len(lines[form.edge])
        above = [i for i in range(form.edge) if len(lines[i]) == width]
        rule = max((i for i in above if chat_forms.EDGE.match(lines[i])), default=-1)
        start, cut = (0, form.more) if form.more else (rule + 1, 0) if rule >= 0 else (0, -1)
        opened = next((i + 1 for i in above if i >= start and chat_forms.DOTS.match(lines[i])), start)
    options = form.options(form.numbers and form.kind not in ("trust", "folder", "theme"))
    if form.write_in:
        options[-2 if form.go_on else -1]["type"] = True
    said = [i for i in range(start, form.first) if lines[i].strip(BOX)]
    if form.kind in ("ask", "send"):
        said = said[1:]  # its title
    if form.kind == "send":
        question, detail = t("backend.chat.sendAnswers"), "\n".join(lines[i].strip() for i in said)
    elif form.kind == "ask":
        question, detail = " ".join(lines[i].strip() for i in said), ""
    else:
        end = form.first if form.kind == "permission" else form.told or form.asked + 1
        if form.kind in ("trust", "folder"):  # its question ends in the row with the question mark
            end = next(i for i in range(form.asked, form.first) if "?" in lines[i]) + 1
        asked = [i for i in said if form.asked <= i < end]
        question = " ".join(lines[i].strip() for i in asked)
        detail = "\n".join(_unframed(lines[i]) for i in said
                           if i not in asked and (form.kind != "trust" or i < form.asked))
    ask = {"question": question, "detail": detail, "options": options, "marked": form.marked,
           "permission": form.kind in ("permission", "plan"), "pane": chat_ask.rows_of(lines[start:]),
           "rows": chat_ask.rows_of(lines[start:form.end] if cut <= 0 else lines[start:])}
    if cut:
        end = next((i for i in range(form.edge, start, -1) if chat_forms.DOTS.match(lines[i])), form.edge)
        plan = re.search(r"([\w-]+\.md) · ", "\n".join(lines[form.end:]))
        ask.update(cut=cut, body=lines[opened if opened <= end else start:end], width=len(lines[form.edge]),
                   under=[_unframed(ln) for ln in lines[end:form.asked] if ln.strip(BOX)],
                   planFile=plan.group(1) if plan else "")
    return ask


# Claude's agents, listed under its box while they work: "● main", then "○ fork  Reading the paper   1m 37s · ↓ 653k
# tokens" for each
AGENT = re.compile(r"^\s*[●○◯⏺◉◎•]\s+(\S+)(?:\s+(\S.*?))?(?:\s{2,}((?:\d+[dhms]\s?)+)(?:\s*·\s*(.+?))?)?\s*$")


def working_agents(under: list[str]) -> list[dict]:
    """The agents at work, from the rows under Claude's box: [{kind, task, time, tokens}]; main, the chat itself, is
    left out. 2026-12-11 owner: "in chats we don't show the agents that are working"."""
    out: list[dict] = []
    listing = False
    for ln in under:
        m = AGENT.match(ln)
        if not m:
            if listing:
                break
            continue
        if not listing:  # the list starts with main
            listing = m.group(1) == "main"
            continue
        out.append({"kind": m.group(1), "task": m.group(2) or "", "time": (m.group(3) or "").strip(),
                    "tokens": m.group(4) or ""})
    return out


WARN_MARK = re.compile(r"^\s*(?:[│|]\s*)?⚠\ufe0f?(.+)$")
WARN_COUNT = re.compile(r"^\d+\s+warnings?\b|f2 to view", re.I)
LIMIT_WORDS = re.compile(r"\b(limit|quota|rate[- ]?limit|usage|credits?|capacity|5-?h(?:our)?|weekly)\b", re.I)
LIMIT_NOTICE = re.compile(
    r"heads up,?\s+you have less than \d+%\s+of your .*limit"
    r"|approaching\s+(?:your\s+)?(?:\d+-?h(?:our)?|weekly|daily|usage|rate|session)\s+limit"
    r"|you(?:'ve| have)\s+(?:hit|reached)\s+your\s+(?:(?:\d+-?h(?:our)?|weekly|daily|usage|rate|session)\s+)?limit"
    r"|(?:usage|rate|session|5-?h(?:our)?|weekly)\s+limit\s+(?:reached|exceeded|left)"
    r"|you(?:'ve| have)\s+used\s+\d+%\s+of\s+your\s+(?:(?:\d+-?h(?:our)?|weekly|daily|usage|rate|session)\s+)?limit"
    r"|out of\s+(?:extra\s+)?(?:usage|credits|quota)"
    r"|quota\s+(?:exceeded|reached|exhausted|limit)",
    re.I,
)
PROMPT_START = re.compile(r"^\s*[›❯>]")
PROSE_START = re.compile(r"^\s*[•●⏺]")


def limit_warning(lines: list[str]) -> str:
    """Latest usage/rate-limit warning visible on the agent's terminal pane (e.g. Codex's
    '⚠ Heads up, you have less than 5% of your 5h limit left. Run /status for a breakdown.' or Claude's
    limit notices), or '' when none is showing."""
    tail = lines[-35:]
    # the agent's own reply or a tool's output (a bullet and the indented lines under it) is prose, not a notice:
    # "you have hit your limit" in an answer, or a cluster's "Disk quota exceeded" under a command it ran
    # so is your own message as the screen repeats it, with all its lines (in the input box: up to an empty one)
    prose, inside = set(), ""
    box = max((i for i, ln in enumerate(tail) if ln[:1] in ("›", "❯", ">")), default=-1)
    for i, ln in enumerate(tail):
        if PROSE_START.match(ln):
            inside = "agent"
        elif ln[:1] in ("›", "❯", ">"):
            inside = "mine"
        elif EDGE.match(ln) or (ln.strip() and ln[:1] not in " \t"):
            inside = ""
        elif inside == "mine" and (WARN_MARK.match(ln) or ln.lstrip()[:1] == "⎿" or (i > box and not ln.strip())):
            inside = ""
        if inside:
            prose.add(i)
    for i in range(len(tail) - 1, -1, -1):
        ln = tail[i]
        stripped = ln.strip()
        if not stripped or i in prose or PROMPT_START.match(ln):
            continue
        m = WARN_MARK.match(ln)
        if m:
            body = m.group(1).strip()
            if len(body) > 1 and body[-1] in "│|":  # the box's edge
                body = body[:-1].rstrip()
            if not body or WARN_COUNT.search(body):
                continue
            if i + 1 < len(tail) and tail[i + 1].startswith("  ") and tail[i + 1].strip() \
                    and not WARN_MARK.match(tail[i + 1]) and not PROMPT_START.match(tail[i + 1]) \
                    and not PROSE_START.match(tail[i + 1]) and not EDGE.match(tail[i + 1]):
                body = f"{body} {tail[i + 1].strip()}"
            if LIMIT_WORDS.search(body):
                return body[:300]
            continue
        if PROSE_START.match(ln) or EDGE.match(ln):
            continue
        clean = stripped.strip("│| ").strip()
        if len(clean) <= 240 and not WARN_COUNT.search(clean) and LIMIT_NOTICE.search(clean):
            return clean
    return ""


def parse_screen(text: str) -> dict:
    """The pane (with its colours, or as plain text): busy (Claude is working), mode (ask, edits, plan or auto, from
    the footer), ask: a question with numbered choices waiting for an answer ({question, detail, options: [{key,
    label}]}), ready (its input box is up), box (the input box shows, so typing goes into it) and draft (what is in
    that box, not sent) and agents (Claude's own at work, listed under the box)."""
    raw = text.splitlines()
    lines = [TERMINAL_CODES.sub("", ln).rstrip() for ln in raw]
    # a Claude that draws from the top of the pane leaves empty rows under its footer (a short conversation): the
    # footer is the last row with something on it, not the pane's last row (2026-11-19 report: the mode never read)
    while lines and not lines[-1].strip():
        lines.pop()
        raw.pop()
    tail = "\n".join(lines[-6:]).lower()
    where = _box_rows(lines)
    # the mode is in a row under the box: around it may be your own status line, tasks, agents, notices
    under = lines[-1:] if where is None else lines[where[1] + 1:]
    # only the rows under the box say so: anywhere else the words may be the agent's, or a question's
    working = next((i for i in range(where[1] + 1, len(lines)) if "esc to interrupt" in lines[i].lower()), None) \
        if where else None
    busy = working is not None
    ask = None
    # Claude's transcript (Ctrl+O) over the chat, maybe with a question waiting under it: nothing here is a menu
    transcript = where is None and "showing detailed transcript" in tail
    form = None if transcript else chat_forms.claude([ln.replace("\u00a0", " ") for ln in lines])
    if form:
        ask = _question(lines, form)
    # a question says nothing of the mode ("switch to accept edits" is one of its choices)
    mode, row = ("", 0) if ask or transcript else chat_mode.named(under)
    if transcript:
        ask = {"question": t("backend.chat.menuOpen", agent="Claude"), "detail": "", "options": [],
               "permission": False, "menu": True, "pane": chat_ask.rows_of(lines[-30:])}
    # ready: Claude's input box is up (it has started); until then the window says it is starting
    up = where is not None
    if ask is None and not up:
        ask = _terminal_menu(lines)
    if not up and _signing_in(lines):  # the view goes to the terminal, where the sign-in is done
        ask = sign_in("Claude", lines, ask)
    box = ready = up and not ask
    # a shell command Claude runs now can go on in the background (Ctrl+B), as Claude says under it
    background = busy and not ask and "to run in background" in "\n".join(lines[-40:]).lower()
    out = {"busy": busy and not ask, "background": background, "mode": mode, "ask": ask, "ready": ready, "box": box,
           "draft": _draft(lines, raw) if box else "", "agents": working_agents(lines[where[1] + 1:]) if where else []}
    if not up and not ask and (any(re.match(r"^─{20,}$", ln) for ln in lines[-5:]) or _box_shape(lines)):
        out["lost"] = True  # its lower edge without the rest: a long text in it, or its shell mode ("!"); or _left
    if where and box:  # what a message, or a switch of the mode, is typed into (chat_ask.guarded)
        out["at"] = {"box": chat_ask.rows_of(lines[where[0]:where[1] + 1]), "rows": where,
                     "high": where[1] - where[0] - 1,
                     "foot": chat_ask.rows_of(lines[where[1]:where[1] + 2 + row])}
        if working is not None:  # what Esc goes to, to stop it
            out["at"]["busy"] = chat_ask.rows_of(lines[where[0]:working + 1])
    if warn := limit_warning(lines):
        out["warning"] = warn
    return out


def screen_line(session: str) -> str:
    # -e: with its colours, so Claude's dim hint in an empty box isn't taken for something you typed
    pane = shlex.quote(session + ":")
    return chat_live.with_look(session, f"tmux capture-pane -p -e -t {pane} ';' display-message -p -t {pane} "
                                        f"'{CURSOR}#{{cursor_y}} #{{cursor_flag}}' 2>/dev/null")


CURSOR = "hpchub-cursor "  # the last row of a look: the cursor's row, also when it is hidden (0)


@dataclass
class Look:
    """A pane as it showed: what the look's line said, and the row its cursor is in (-1: not told)."""
    returncode: int
    stdout: str
    stderr: str
    cursor: int = -1


def read_screen(ssh: SshMaster, session: str, node: str = "") -> Look:
    """The pane as it shows now, every agent's; read through the node's kept shell (tmux.read_on)."""
    res = tmux.read_on(ssh, node, screen_line(session))
    text, told, at = res.stdout.rpartition(CURSOR)
    m = re.match(r"(\d+) ([01])\s*$", at) if told else None
    if not m:
        return Look(res.returncode, res.stdout, res.stderr)
    row = len("".join(f"{r}\n" for r in text.split("\n")[:int(m.group(1))]).splitlines())  # as parse_screen counts them
    return Look(res.returncode, text, res.stderr, row)


def in_box(got: dict, look: Look, edge: int = 0) -> dict:
    """got, what a reader made of the look, without its input box when the cursor is outside it: the agent keeps it in
    there as long as it runs, hidden or not (Claude always hides it), and what comes after the agent has it under its
    last screen. The box's last row is the line or the empty row under what you type: outside. edge: rows at its top
    that are outside too."""
    rows = (got.get("at") or {}).get("rows")
    if not got["box"] or not rows or look.cursor < 0 or rows[0] + edge <= look.cursor < rows[1]:
        return got
    return {**{k: v for k, v in got.items() if k != "at"}, "busy": False, "background": False, "ready": False,
            "box": False, "draft": "", "lost": True}


def over(res, mode: str = "") -> dict | None:
    """What screen() says when nobody is there: gone: the session itself; ended: only the agent, whose last screen may
    still show (any agent's). None while it runs."""
    gone = res.returncode != 0 and not res.stdout
    if not gone and not chat_live.ended(res):
        return None
    return {"gone" if gone else "ended": True, "busy": False, "background": False, "mode": mode, "ask": None,
            "ready": False, "box": False, "draft": ""}


def screen(ssh: SshMaster, session: str, node: str = "") -> dict:
    chat_follow.nodes[session] = node
    res = read_screen(ssh, session, node)
    if nobody := over(res):
        return nobody
    got = in_box(parse_screen(res.stdout), res, edge=1)  # the line over it
    if not got["ready"]:
        got["shape"] = shape(res.stdout)
    if (got["ask"] or {}).get("cut"):
        got["ask"] = chat_ask.complete(ssh, session, tag_of(session), got["ask"])
    return got


# keys the view may press: an answer's number, Escape (stop Claude, or say no), Enter, Shift+Tab (next mode)
# empty: what is written in a choice goes
# background: Ctrl+B, a running shell command goes on in the background (Claude asks twice in tmux, for tmux eats
# the first; sent straight to the pane, once is enough)
KEYS = {**{str(n): str(n) for n in range(1, 10)}, "escape": "Escape", "enter": "Enter", "mode": "BTab",
        "background": "C-b", "empty": "C-e C-u"}


MOVE = re.compile(r"^(move|go):([+-]\d)$")  # move: to a choice and Enter; go: only to it
CLEAR_MAX = 60  # lines of a draft cleared at most (each line takes two rounds of keys)


def clear_keys(draft: str, high: int = 0) -> list[str]:
    """Rounds of keys that empty Claude's input box wherever the cursor is: the lines below it (start of line, cut to
    its end, Delete joins the next), then those above (end of line, cut to its start, Backspace joins the one before).
    Never Esc: twice on an idle Claude opens its rewind menu. Never Ctrl+C: twice quits Claude. A line here is a row of
    the box, so one that wraps in a narrow pane is several. high: how many rows the box has."""
    n = min(max(draft.count("\n") + 2 + len(draft) // 100, high + 1), CLEAR_MAX)
    return ["C-a C-k Delete"] * n + ["C-e C-u BSpace"] * n


def _clear(session: str, draft: str, high: int, at_once: int = 2) -> str:
    """The line that presses them, a few rounds at a time: dozens of keys in one go are text to Claude, not keys."""
    target, rounds = shlex.quote(session + ":"), clear_keys(draft, high)
    return tmux.leave_scroll(target) + " && sleep 0.02 && ".join(
        f"tmux send-keys -t {target} {' '.join(rounds[i:i + at_once])}" for i in range(0, len(rounds), at_once))


WHOLE_MAX = 14  # rounds Claude still takes as keys in one go (2.1.354: 14 always, 16 never, and then nothing changes)


def clear_whole(session: str, draft: str, node: str = "", high: int = 0) -> str:
    """The same in one go, so that the draft goes whole or stays as it was; "" for one too long for that."""
    if len(clear_keys(draft, high)) > WHOLE_MAX:
        return ""
    return tmux.on(node, _clear(session, draft, high, WHOLE_MAX))


def send_at_once(session: str, text: str) -> tuple[str, str, str]:
    """text as one paste and Enter, for chat_ask.guarded's at_once. Into an empty box only: clearing keys that reach
    Claude in one go with a paste are text to it."""
    return tmux.text_at_once(session, text)


def send_command(session: str, text: str, draft: str = "", node: str = "") -> str:
    """Type text into Claude as one paste, then Enter; first empties its input box when something is in it, so your
    message is sent on its own, never added to what was there."""
    line = tmux.send_text(session, text, "", True)
    if draft:
        line = f"{_clear(session, draft, 0)} && {line}"
    return tmux.on(node, line)


def clear_command(session: str, draft: str, node: str = "", high: int = 0) -> str:
    """Empty Claude's input box without sending anything: text typed there in the terminal, or a message it gave back
    that you don't want (2026-11-30 report: a "۵" typed on a Persian keyboard sat in the box)."""
    return tmux.on(node, _clear(session, draft, high))


def key_command(session: str, key: str, node: str = "") -> str:
    """The keys for an answer: a number, Escape, Enter, Shift+Tab, move:+N (down N choices, then Enter) or go:+N
    (down N choices only)."""
    move = MOVE.fullmatch(key)
    if move:
        n = int(move.group(2))
        keys = " ".join(["Down" if n > 0 else "Up"] * abs(n) + (["Enter"] if move.group(1) == "move" else []))
    elif key in KEYS:
        keys = KEYS[key]
    else:
        raise ValueError(t("backend.chat.notAKey", pressed=key))
    target = shlex.quote(session + ":")
    return tmux.on(node, f"{tmux.leave_scroll(target)}tmux send-keys -t {target} {keys}")
