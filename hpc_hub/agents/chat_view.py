"""The Chat view of a Claude tab: the same running Claude as the terminal, shown as a conversation.

Claude writes each conversation to ~/.claude/projects/<folder>/<session id>.jsonl as it goes. HPC Hub starts it with
--session-id (catalog.command), and the tab's tmux name ends in the id's first 8 characters
(hpchub-claude-<job>-<tag>), so the file is found from the tab alone. It is read from where the last read stopped, a
bounded piece at a time; the first read takes only the end of a long chat.

What waits on you (a permission question, a menu) isn't in the file: it is read from the pane's screen
(parse_screen), and answered with keys (KEYS)."""

import base64
import json
import re
import shlex

from ..core.ssh import SshMaster
from ..core.text import t
from ..terminals import tmux
from . import chat_ask

READ_MAX = 800_000  # bytes read at once; the first read shows this much of a long chat's end
STRING_MAX = 12_000  # characters kept of any one string (a file's whole text, a long command output)
LINE_MAX = 16 * READ_MAX  # the longest line read whole; a longer one is left out, so the chat goes on past it
FIRST_LINES = 40  # a first read goes back until it holds this many lines and a message of yours (enough())
TAG = re.compile(r"^hpchub-claude-(?:host-|\d*-?)([0-9a-f]{8})$")  # host: a server without Slurm

# Runs on the cluster (python3 3.6+). argv[1]: base64 JSON {tag, file, offset, since, first, before}. Prints one JSON
# object. before > 0: the piece of the file before that byte (the earliest line the view holds), for a scroll to the
# top; first says how big a piece.
SCRIPT = r'''
import base64, glob, json, os, sys
a = json.loads(base64.b64decode(sys.argv[1]).decode())
READ_MAX, STRING_MAX, LINE_MAX = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
root = os.path.realpath(os.path.expanduser("~/.claude/projects"))
def ours(p):
    r = os.path.realpath(p)
    return r.startswith(root + os.sep) and r.endswith(".jsonl")
def shrink(v):
    if isinstance(v, str):
        return v if len(v) <= STRING_MAX else v[:STRING_MAX] + "\n[%d more characters]" % (len(v) - STRING_MAX)
    if isinstance(v, list):
        return [shrink(x) for x in v]
    if isinstance(v, dict):
        return dict((k, shrink(x)) for k, x in v.items())
    return v
path = os.path.expanduser(a.get("file") or "")
if path and not ours(path):
    path = ""
if not path and a.get("tag"):
    found = [p for p in glob.glob(os.path.join(root, "*", a["tag"] + "*.jsonl")) if ours(p)]
    found.sort(key=os.path.getmtime)
    path = found[-1] if found else ""
offset = int(a.get("offset", -1))
before = int(a.get("before") or 0)
if path and a.get("since"):  # after /clear or /resume Claude writes a new file in the same folder
    newer = [p for p in glob.glob(os.path.join(os.path.dirname(path), "*.jsonl"))
             if p != path and ours(p) and os.path.getmtime(p) >= a["since"]]
    if newer:
        newer.sort(key=os.path.getmtime)
        path, offset = newer[-1], 0
if not path:
    print(json.dumps({"waiting": True}))
    sys.exit(0)
size = os.path.getsize(path)
start, trimmed, reset = offset, False, False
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
                  "reset": reset, "lines": lines}))
'''


class NotSaved(RuntimeError):
    """A tab's agent has saved no chat yet (no message went to it): there is nothing to resume. where() raises it, so
    Restart (tools.agent_restart) starts the agent as it first started instead."""


def tag_of(session: str) -> str:
    """The session id's first 8 characters, from a Claude tab's tmux name; "" for other tabs."""
    m = TAG.match(session)
    return m.group(1) if m else ""


def read_command(tag: str, file: str = "", offset: int = -1, since: float = 0, first: int = 0, before: int = 0) -> str:
    a = {"tag": tag, "file": file, "offset": offset, "since": since, "first": first, "before": before}
    args = base64.b64encode(json.dumps(a).encode()).decode()
    return f"python3 -c {shlex.quote(SCRIPT)} {args} {READ_MAX} {STRING_MAX} {LINE_MAX}"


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
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
# what Claude writes as your message when you stop it (Esc, the view's Stop): a note, not something you said
INTERRUPTED = re.compile(r"^\[Request interrupted by user[^\]]*\]$")
ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
# (these may have no end: a very long text is cut on the way, shrink())
STDOUT = re.compile(r"<local-command-stdout>(.*?)(?:</local-command-stdout>|\Z)", re.S)
SHELL = re.compile(r"^<bash-input>(.*?)(?:</bash-input>)?$", re.S)  # your "!ls"
SHELL_SAID = re.compile(r"<bash-std(?:out|err)>(.*?)(?:</bash-std(?:out|err)>|\Z)", re.S)
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# a long paste, as Claude Code 2.1.3xx writes it into your message:
# <pasted_content id="b253">…</pasted_content id="b253">
# The view's own sends are one paste, so a long message was all tags: it started with "<" (Claude's own notes do) and
# was left out, and its "Sending…" copy never went (2026-12-05: "when she sends long text, it gets stuck").
PASTED = re.compile(r'<pasted_content id="([^"]*)">\n?(.*?)\n?</pasted_content(?: id="\1")?>', re.S)


def _unpasted(text: str) -> str:
    """Your message as you wrote it: a paste's tags taken off, its text kept where it was."""
    return PASTED.sub(lambda m: m.group(2), text).strip() if "<pasted_content" in text else text.strip()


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


HOOK_BLOCK = re.compile(r"^(\w+) operation blocked by hook:\s*(.*?)\s*(?:\n\s*Original prompt:.*)?$", re.S)
BLOCKED = "backend.chat.hookBlockedMessage"  # model.ts HOOK_NOTE says it in English


def _blocked(content: str) -> str:
    """A hook's refusal (Claude's "UserPromptSubmit operation blocked by hook: <why>") as a note, or "". Claude puts
    your message back in its box and writes this only as a system line, which the view left out (2026-11-30 report:
    an authenticator lock refused a message three times, and the chat showed only the text sitting in the box)."""
    m = HOOK_BLOCK.match(content.strip())
    if not m:
        return ""
    why = m.group(2).strip()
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
    if text.startswith("<command-") and (m := COMMAND.search(text)):
        args = ARGS.search(text)
        said = " ".join(x for x in (m.group(1), args.group(1) if args else "") if x.strip())
        out.append({"kind": "command", "id": uid, "text": said.strip()})
    elif text.startswith("<local-command-stdout") and (m := STDOUT.search(text)):
        if said := ANSI.sub("", m.group(1)).strip():
            out.append({"kind": "note", "id": uid, "text": said})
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
            if b.get("type") == "text" and b.get("text", "").strip():
                out.append({"kind": "text", "id": f"{uid}-{i}", "text": b["text"].strip()})
            elif b.get("type") == "tool_use":
                out.append({"kind": "tool", "id": b.get("id") or f"{uid}-{i}", "name": b.get("name", ""),
                            "input": b.get("input") if isinstance(b.get("input"), dict) else {}})


# Runs on the cluster: the newest conversation file whose name starts with the tag (argv[1]), and the folder Claude
# ran in, from the first lines that say. Prints {} when there is none.
WHERE = r'''
import glob, json, os, sys
root = os.path.realpath(os.path.expanduser("~/.claude/projects"))
found = [p for p in glob.glob(os.path.join(root, "*", sys.argv[1] + "*.jsonl"))
         if os.path.realpath(p).startswith(root + os.sep)]
if not found:
    print("{}")
    sys.exit(0)
found.sort(key=os.path.getmtime)
path, cwd = found[-1], ""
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
print(json.dumps({"chat_id": os.path.basename(path)[:-len(".jsonl")], "folder": cwd}))
'''


def where(ssh: SshMaster, session: str) -> dict:
    """A Claude tab's conversation, also after its session ended: {chat_id, folder} for claude --resume in the same
    folder. The tab's tmux name ends in the chat id's first 8 characters (catalog.command, tools.agent_start)."""
    tag = tag_of(session)
    if not tag:
        raise ValueError(t("backend.chat.notOurClaudeChat"))
    res = ssh.run(f"python3 -c {shlex.quote(WHERE)} {shlex.quote(tag)}", timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.notFound"))
    if not data.get("chat_id"):
        raise NotSaved(t("backend.chat.neverSaved"))
    return {"chat_id": data["chat_id"], "folder": data.get("folder") or ""}


def enough(lines: list[dict]) -> bool:
    """Does a first read hold enough of the chat: FIRST_LINES lines and a message of yours, or many lines anyway?
    The end of a chat with screenshots in it is a few lines of a megabyte each, so READ_MAX of it was Claude's
    last answer alone, under "Earlier messages are in the terminal" (2026-12-15: "for what prompt?")."""
    if len(lines) >= 10 * FIRST_LINES:
        return True
    return len(lines) >= FIRST_LINES and any(e["kind"] == "user" for e in events(lines))


def read(ssh: SshMaster, session: str, file: str = "", offset: int = -1, since: float = 0) -> dict:
    tag = tag_of(session)
    if not tag and not file:
        return {"waiting": True, "unknown": True}
    first = READ_MAX
    while True:
        res = ssh.run(read_command(tag, file, offset, since, first), timeout=60)
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))
        if data.get("waiting"):
            return {"waiting": True}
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

OPTION = re.compile(r"^[\s│|]*([❯›]\s*)?(\d)\.\s+(.+?)\s*[│|]?\s*$")
BOX = " │|─╭╮╰╯╌┄┈"  # frames and dividers around Claude's questions, never part of what they say
POINTED = re.compile(r"^(\s*)❯ +(?:✔ +)?(\S.*)$")  # "❯ ✔ Auto", and "❯   Light mode" (room kept for the ✔)
CHECKED = re.compile(r"^(\s*)✔ ")  # the setting in use now, on a row the cursor isn't on
TITLE = re.compile(r"^(choose|select|pick)\b", re.I)


def _arrow_menu(lines: list[str], boxless: bool = False) -> tuple[list[dict], int | None]:
    """A menu without numbers ("❯ No, exit / Yes, I trust this folder"): its choices in a column, ❯ on the picked
    one, and "Enter to confirm" under them. Each choice's key moves to it and presses Enter (move:+1, move:-2).
    Your own message echoed in the history ("❯ fix the plot") has neither neighbours nor that line.
    Claude's first start asks for a text style with no such line ("❯ ✔ Auto (match terminal)", a preview under it;
    2026-12-01 report: the Chat view showed nothing): with no input box on screen, a ✔ on the setting in use or a
    "Choose ..." title above makes it a menu too."""
    bottom = [CHECKED.sub(lambda c: c.group(1) + "  ", ln) for ln in lines[-40:]]
    start = len(lines) - len(bottom)
    for i, ln in reversed(list(enumerate(bottom))):  # the lowest: a menu written in the chat is above it
        m = POINTED.match(ln)
        if not m:
            continue
        indent = m.start(2)
        top = i
        while top > 0 and bottom[top - 1].startswith(" " * indent) and bottom[top - 1].strip() \
                and not bottom[top - 1].startswith(" " * (indent + 1)):
            top -= 1
        end = i + 1
        while end < len(bottom) and bottom[end].startswith(" " * indent) and bottom[end].strip() \
                and not bottom[end].startswith(" " * (indent + 1)):
            end += 1
        below = " ".join(bottom[end:end + 3]).lower()
        if end - top < 2:
            continue
        if "enter to confirm" not in below:
            checked = any("✔" in lines[start + j] for j in range(top, end))
            titled = any(TITLE.match(t.strip()) for t in bottom[max(0, top - 4):top])
            if not (boxless and (checked or titled)):
                continue
        options = [{"key": f"move:{j - i:+d}", "label": ("".join(bottom[j][indent:]) if j != i else m.group(2)).strip()}
                   for j in range(top, end)]
        return options, start + top
    return [], None
# the input box's edges: a rule across the pane, or the rounded box of older Claudes ("╰────╯")
# Recent Claudes write the session's name into the top one ("───── Claude · Kpath ─"; 2026-11-23, the owner's
# laptop: with it, the box wasn't found and sending said Claude was still starting)
EDGE = re.compile(r"^\s*[╭┌╰└]?─{20,}[╮┐╯┘]?\s*$|^\s*[╭┌]?─{10,} [^─]{1,60} ─+[╮┐]?\s*$")


STATUS_WORDS = ("shift+tab", "for shortcuts", "mode on", "accept edits", "bypass permissions", "esc to interrupt")


def _status_line(lines: list[str]) -> str | None:
    """The rows under Claude's input box, where it says its mode; None while there is no input box (Claude is
    still starting, or a question takes its place). Only these rows: the answer above may mention "plan mode"."""
    edges = [i for i, ln in enumerate(lines) if EDGE.match(ln)]
    if len(edges) < 2 or len(lines) - edges[-1] > 5:
        return None
    below = "\n".join(lines[edges[-1] + 1:]).lower()
    # only a real status line: Claude's welcome box has the same edges, with other words under it
    return below if any(w in below for w in STATUS_WORDS) else None


# the start of Claude's input box: its prompt (❯, then a no-break space in recent Claudes; > in older ones)
PROMPT = re.compile(r"^\s*[❯>][ \u00a0]")
BOX_PROMPT = re.compile(r"^\s*│?\s*[❯>](?:[ \u00a0]|$)")  # also inside the rounded box of older Claudes


BOX_REACH = 30  # rows under the box at most: Claude may list its background tasks or agents there


def _box_rows(lines: list[str]) -> tuple[int, int] | None:
    """Where Claude's input box is (its two edges), or None. Found by the words under it, or else by its shape: two
    edges with the prompt right under the first. Some Claudes leave nothing under the box once text is in it, others
    list background tasks there (2026-11-23 reports: "Claude is still starting" hours after it started)."""
    edges = [i for i, ln in enumerate(lines) if EDGE.match(ln)]
    if len(edges) >= 2 and _status_line(lines) is not None:
        return edges[-2], edges[-1]
    for k in range(len(edges) - 1, 0, -1):  # the lowest pair of edges around the prompt
        top, bottom = edges[k - 1], edges[k]
        if len(lines) - bottom > BOX_REACH:
            break
        if bottom - top >= 2 and BOX_PROMPT.match(lines[top + 1]):
            return top, bottom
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
              "enter to confirm", "esc to go back")


def _terminal_menu(lines: list[str]) -> dict | None:
    """A menu the view can't answer for you, taking the input box's place: its title, and no choices, so the view
    says it is open and offers the terminal or Esc (2026-11-30 report: /auto-mode-setup was open, and sending
    said only "Claude is still starting or has a menu open")."""
    bottom = lines[-30:]
    hint = next((i for i in range(len(bottom) - 1, max(-1, len(bottom) - 6), -1)
                 if any(h in bottom[i].lower() for h in MENU_HINTS)), None)
    if hint is None:
        return None
    rule = max((i for i in range(hint) if EDGE.match(bottom[i])), default=-1)
    above = [ln.strip(BOX) for ln in bottom[rule + 1:hint]]
    above = [ln for ln in above if ln]
    title = next((ln for ln in above if ln.endswith("?")), above[0] if above else "")
    return {"question": title or t("backend.chat.menuOpen", agent="Claude"), "detail": "", "options": [],
            "permission": False, "menu": True}


def _press_enter(lines: list[str]) -> dict | None:
    """A page of Claude's first start that waits for Enter ("Security notes: ... Press Enter to continue"): one
    choice, Continue, so the Chat view isn't stuck on "starting"."""
    bottom = [ln.strip(BOX) for ln in lines[-30:]]
    hint = next((i for i in range(len(bottom) - 1, max(-1, len(bottom) - 6), -1)
                 if "press enter to continue" in bottom[i].lower()), None)
    if hint is None:
        return None
    rule = max((i for i in range(hint) if EDGE.match(lines[len(lines) - len(bottom) + i])), default=-1)
    said = [ln.strip() for ln in bottom[rule + 1:hint] if ln.strip()]
    title = said[0] if said else t("backend.chat.waiting", agent="Claude")
    return {"question": title, "detail": "\n".join(said[1:])[-1500:],
            "options": [{"key": "enter", "label": t("backend.chat.continue")}], "permission": False}


# Claude's sign-in pages (first start, or /login): its link and a box for the code, which only the terminal can work
SIGN_IN = ("paste code here if prompted", "use the url below to sign in", "opening browser to sign in",
           "select login method")


def _signing_in(lines: list[str]) -> bool:
    """Claude shows its sign-in in place of the input box (2026-12-04 owner: "when user want to login, it won't
    switch from chat to terminal": the view said only that Claude was still starting)."""
    bottom = "\n".join(lines[-30:]).lower()
    return any(words in bottom for words in SIGN_IN)


CHECKBOX = re.compile(r"^\[([ ✔✓x])\]\s*(.*)$")  # a question where you may pick several
GO_ON = re.compile(r"^\s*(❯\s+)?(Submit|Next)\s*$")  # the row under those: it takes what you picked
FEEDBACK = "shift+tab to approve with this feedback"  # under the plan's choice you write words for
ASK_TITLE = re.compile(r"^\s*Ask(?: · |\s{2,})\S")  # Claude's own question box: "Ask · City", "Ask  Colour ✔   Submit"
# the line a question starts under: at the pane's edge, where nothing of what is asked ever is
RULE = re.compile(r"^[╭┌]?[─▔]{20,}[╮┐]?$")
DIVIDER = re.compile(r"^╌{20,}$")
UNDER = 5  # rows under a menu at most (its hints)
WRAPPED = 3  # a choice's text going on to the next row stands this far right of its number


def _numbered(lines: list[str]) -> tuple[list[dict], int | None, int, int]:
    """The menu with numbers at the bottom of the screen: its choices, its first row and its last, and the marked
    choice. With boxes to check, each choice says whether it is, and Submit (or Next) under them is a choice of its
    own, reached with the arrows. What Claude asks about may hold rows that look like a menu ("❯ 1. No"), so only the
    lowest one counts, under the last line Claude draws at the pane's edge, its numbers all in one column."""
    options: list[dict] = []
    first, last, marked, column = None, 0, -1, 0
    several = write_in = ended = False
    go_on = None
    drawn = max((i for i, ln in enumerate(lines) if RULE.match(ln) or DIVIDER.match(ln)), default=-1)
    for i in range(max(0, len(lines) - 40, drawn + 1), len(lines)):
        ln = lines[i]
        m = OPTION.match(ln)
        begins = m and m.group(2) == "1" and (ended or not options or m.start(2) < column + WRAPPED)
        if begins or m and not ended and int(m.group(2)) == len(options) + 1 and m.start(2) == column:
            if begins:
                options, first, marked, several, write_in, go_on, ended = [], i, -1, False, False, None, False
                column = m.start(2)
            if m.group(1):
                marked = len(options)
            label = m.group(3).strip()
            option = {"key": m.group(2), "label": label}
            if box := CHECKBOX.match(label):
                several = True
                option.update(label=box.group(2).strip(), checked=box.group(1) != " ")
            options.append(option)
            last = i
        elif ended:
            continue
        elif several and go_on is None and (m := GO_ON.match(ln)):
            go_on, last = m.group(2), i
            if m.group(1):
                marked = len(options)
        elif options and ln.strip(" │|─╭╮╰╯") and not ln.startswith(("   ", "│  ")):
            ended = True  # another may come: the rows of a command end so too
        elif options and ln.strip(" │|─╭╮╰╯") and go_on is None:  # a choice's text going on to the next line
            last = i
            if FEEDBACK in ln:
                write_in = True
            else:
                options[-1]["label"] += " " + ln.strip(" │|")
    # only a real menu: Claude marks the picked choice with ❯ (a numbered list in its answer has no mark)
    if len(options) < 2 or marked < 0 or first is None or sum(1 for ln in lines[last + 1:] if ln.strip(BOX)) > UNDER:
        return [], None, 0, 0
    if write_in or chat_ask.unwritten(options[-1]["label"]):
        options[-1]["type"] = True
    if go_on:
        options.append({"key": f"move:{len(options) - marked:+d}", "label": go_on, "done": True})
    return options, first, last, marked


def _asked_from(lines: list[str], first: int, last: int) -> tuple[int, int]:
    """The row a question starts at, and how many of its rows aren't on the pane: Claude says so under its choices
    ("↑ 27 more lines"); -1 when they are missing without a word."""
    more = next((m for m in map(chat_ask.MORE_ABOVE.match, lines[last + 1:]) if m), None)
    if more:
        return 0, int(more.group(1))
    rules = [i for i in range(first) if RULE.match(lines[i])]
    # a plan has a line of its own between it and "Would you like to proceed?"
    if rules and any(DIVIDER.match(ln) for ln in lines[max(0, rules[-1] - 2):rules[-1]]):
        rules.pop()
    return (rules[-1] + 1, 0) if rules else (0, -1)


def _unframed(ln: str) -> str:
    """A row of a question without Claude's frame around it, its own indent kept."""
    return ln.strip(BOX) if ln.startswith("│") else re.sub(r"^ ?(?:│ ?)?", "", ln).rstrip()


def _question(lines: list[str], options: list[dict], first: int, last: int) -> dict:
    """What a menu asks, all of it that the pane shows: {question, detail, options, permission, rows} and, with rows
    missing, cut (how many) and what chat_ask needs to find them."""
    start, cut = _asked_from(lines, first, last)
    known = cut == 0  # its first row is on the pane
    if cut < 0:
        start = max(0, first - 12)
    said = [i for i in range(start, first) if lines[i].strip(BOX + "▔")]
    # only right under the line the box starts with: a plan may hold such a row too, and what is above it would go
    title = said[0] if known and said and ASK_TITLE.match(lines[said[0]]) else None
    dividers = [i for i in range(start, first) if DIVIDER.match(lines[i])]  # Claude's own, around what it wants to do
    if title is not None:  # Claude's own question, or the page that sends its answers
        rows = [lines[i].strip() for i in said if i > title]
        sends = options[0]["label"].lower().startswith("submit")
        question = t("backend.chat.sendAnswers") if sends else " ".join(rows)
        detail = "\n".join(rows) if sends else ""
        q_row = first
        if not sends and not any(o.get("type") for o in options) and options[-1]["key"].isdigit():
            options[-1]["type"] = True  # its last choice is always the one you write, here with your words in it
        elif not sends and options[-1].get("done") and len(options) > 2:
            options[-2]["type"] = True
    else:
        if dividers:  # Claude asks under them: a "?" above is part of what it asks about
            asks = [i for i in said if i > dividers[-1] and lines[i].rstrip().endswith("?")]
            q = said.index(asks[-1]) if asks else None
        above = [lines[i].strip(BOX) for i in said]
        if not dividers:
            q = next((i for i in range(len(above) - 1, -1, -1) if above[i].endswith("?")), None)
        # "Is this a project you trust? (Like your own code…)": the question sits inside the line
        if q is None and not dividers:
            q = next((i for i in range(len(above) - 1, -1, -1) if "?" in above[i]), None)
        titled = None
        # "Choose the text style that looks best with your terminal" (Claude's first start)
        if q is None and not dividers:
            q = titled = next((i for i in range(len(above) - 1, -1, -1) if TITLE.match(above[i].strip())), None)
        fallback = t("backend.chat.waitingChoice", agent="Claude")
        question = above[q] if q is not None else (above[-1] if above and not dividers else fallback)
        # a "Choose ..." title says more under it ("To change this later, run /theme"); above it is the welcome art
        kept = said[q + 1:] if titled is not None else said[:q] if q is not None else said[:-1]
        if dividers:  # all but the question
            kept = [i for n, i in enumerate(said) if n != q]
        detail = "\n".join(_unframed(lines[i]) for i in kept)
        q_row = said[q] if q is not None else first
    low = question.lower()
    ask = {"question": question, "detail": detail, "options": options,
           "permission": title is None and (bool(dividers) or cut > 0
                                            or low.startswith(("do you want", "would you like to proceed"))),
           "rows": chat_ask.rows_of(lines[start:last + 1] if cut <= 0 else lines[start:]),
           "pane": chat_ask.rows_of(lines[start:])}
    if cut and (cut > 0 or ask["permission"]):
        end = dividers[-1] if dividers else q_row
        begin = dividers[-2] + 1 if len(dividers) > 1 else start
        plan = re.search(r"([\w-]+\.md) · ", "\n".join(lines[last + 1:]))
        ask.update(cut=cut, body=lines[begin:end], under=[_unframed(ln) for ln in lines[end:q_row] if ln.strip(BOX)],
                   planFile=plan.group(1) if plan else "",
                   width=max((len(ln) for ln in lines if RULE.match(ln) or DIVIDER.match(ln)), default=80))
    return ask


def _mode(status: str) -> str:
    """The permission mode the row under the box names; "" when it names none (a notice takes its place now and then:
    "! 14 new features"): the view then says none, never a wrong one."""
    words = status.lower()
    if re.search(r"\bon\b", words) and (named := next((m for w, m in MODES if w in words), "")):
        return named
    plain = "manual mode" in words or "for shortcuts" in words or words.strip().startswith("esc to interrupt")
    return "ask" if plain else ""


MODES = (("accept edits", "edits"), ("plan mode", "plan"), ("auto mode", "auto"), ("bypass permissions", "auto"),
         ("don't ask", "auto"))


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


WARN_MARK = re.compile(r"^\s*[│|]?\s*⚠\ufe0f?\s*(.+?)\s*[│|]?\s*$")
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
    prose, inside = set(), False
    for i, ln in enumerate(tail):
        inside = bool(PROSE_START.match(ln)) or (inside and (not ln.strip() or ln[:1] in " \t") and not EDGE.match(ln))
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
    # the mode is in the row under the box (more rows may follow: tasks, agents, notices)
    status = _status_line(lines) if where is None else "\n".join(lines[where[1] + 1:where[1] + 3])
    busy = "esc to interrupt" in tail
    ask = None
    # Claude's transcript (Ctrl+O) over the chat, maybe with a question waiting under it: nothing here is a menu
    transcript = "showing detailed transcript" in tail
    options, first, last, marked = ([], None, 0, 0) if transcript else _numbered(lines)
    if not options and not transcript:
        options, first = _arrow_menu(lines, boxless=where is None and not busy)
        if first is not None and where is not None and first < where[0]:  # said in the chat above the input box
            options, first = [], None
        last = first + len(options) - 1 if first is not None else 0
    if len(options) >= 2 and first is not None:
        ask = {**_question(lines, options, first, last), "marked": marked}
    # a question says nothing of the mode ("switch to accept edits" is one of its choices)
    mode = "" if ask or transcript else _mode(status if status is not None else tail)
    if transcript:
        ask = {"question": t("backend.chat.menuOpen", agent="Claude"), "detail": "", "options": [],
               "permission": False, "menu": True}
    # ready: Claude's input box is up (it has started); until then the window says it is starting
    up = where is not None
    if ask is None and not up and not busy:
        ask = _press_enter(lines) or _terminal_menu(lines)
    if not up and not busy and _signing_in(lines):  # the view goes to the terminal, where the sign-in is done
        ask = {**(ask or {"question": t("backend.chat.signIn", agent="Claude"), "detail": "", "options": [],
                          "permission": False, "menu": True}), "signIn": True}
    ready = up or "shift+tab" in tail or "for shortcuts" in tail
    box = up and not ask
    # a shell command Claude runs now can go on in the background (Ctrl+B), as Claude says under it
    background = busy and not ask and "to run in background" in "\n".join(lines[-40:]).lower()
    out = {"busy": busy and not ask, "background": background, "mode": mode, "ask": ask, "ready": ready, "box": box,
           "draft": _draft(lines, raw) if box else "", "agents": working_agents(lines[where[1] + 1:]) if where else []}
    if where and box:  # what a message, or a switch of the mode, is typed into (chat_ask.guarded)
        out["at"] = {"box": chat_ask.rows_of(lines[where[0]:where[1] + 1]),
                     "foot": chat_ask.rows_of(lines[where[1]:where[1] + 2])}
    if warn := limit_warning(lines):
        out["warning"] = warn
    return out


def screen_line(session: str) -> str:
    # -e: with its colours, so Claude's dim hint in an empty box isn't taken for something you typed
    return f"tmux capture-pane -p -e -t {shlex.quote(session + ':')} 2>/dev/null"


def read_screen(ssh: SshMaster, session: str, node: str = ""):
    """The pane as it shows now, every agent's; read through the node's kept shell (tmux.read_on)."""
    return tmux.read_on(ssh, node, screen_line(session))


def screen(ssh: SshMaster, session: str, node: str = "") -> dict:
    res = read_screen(ssh, session, node)
    if res.returncode != 0 and not res.stdout:
        return {"gone": True, "busy": False, "background": False, "mode": "", "ask": None, "ready": False,
                "box": False, "draft": ""}
    got = parse_screen(res.stdout)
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
        "background": "C-b", "empty": "C-e C-u",
        **{f"mode:{n}": " ".join(["BTab"] * n) for n in range(1, 4)}}  # several presses at once


MOVE = re.compile(r"^(move|go):([+-]\d)$")  # move: to a choice and Enter; go: only to it
CLEAR_MAX = 60  # lines of a draft cleared at most (each line takes two rounds of keys)


def clear_keys(draft: str) -> str:
    """Keys that empty Claude's input box wherever the cursor is: the lines below it (start of line, cut to its end,
    Delete joins the next), then those above (end of line, cut to its start, Backspace joins the one before).
    Never Esc: twice on an idle Claude opens its rewind menu. Never Ctrl+C: twice quits Claude."""
    n = min(draft.count("\n") + 2 + len(draft) // 100, CLEAR_MAX)
    return " ".join(["C-a C-k Delete"] * n + ["C-e C-u BSpace"] * n)


def send_command(session: str, text: str, draft: str = "", node: str = "") -> str:
    """Type text into Claude as one paste, then Enter; first empties its input box when something is in it, so your
    message is sent on its own, never added to what was there."""
    line = tmux.send_text(session, text, "", True)
    if draft:
        target = shlex.quote(session + ":")
        line = f"{tmux.leave_scroll(target)}tmux send-keys -t {target} {clear_keys(draft)} && {line}"
    return tmux.on(node, line)


def clear_command(session: str, draft: str, node: str = "") -> str:
    """Empty Claude's input box without sending anything: text typed there in the terminal, or a message it gave back
    that you don't want (2026-11-30 report: a "۵" typed on a Persian keyboard sat in the box)."""
    target = shlex.quote(session + ":")
    return tmux.on(node, f"{tmux.leave_scroll(target)}tmux send-keys -t {target} {clear_keys(draft)}")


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
