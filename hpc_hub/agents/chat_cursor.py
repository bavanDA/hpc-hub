"""The Chat view of a Cursor tab: the same running cursor-agent as the terminal, shown as a conversation.

Cursor's CLI writes each chat as it goes to ~/.cursor/projects/<folder>/agent-transcripts/<chat id>/<chat id>.jsonl
(<folder>: the workspace path with every other character made "-"; under $CURSOR_DATA_DIR instead when that is set).
One line per message: {"role": "user"|"assistant", "message": {"content": [{"type": "text", "text"} |
{"type": "tool_use", "name", "input"}]}}, and {"type": "turn_ended", "status", "error"?} after each turn. It has no
tool results, no ids and no times: an item's id is where its line starts in the file. (Its other store,
~/.cursor/chats/<hash>/<id>/store.db, is a database of encoded blobs: never read.)

HPC Hub starts a new Cursor chat with --resume <a new id> (catalog.command; cursor-agent takes an id it hasn't seen
as a new chat by that id), and the tab's tmux name ends in the id's first 8 characters (hpchub-cursor-<job>-<tag>),
so the file is found from the tab alone, as for Claude (chat_view.py).

Grok Build (2026-12-16: Cursor's CLI moved itself to Grok Build 2.0; cursor-agent then runs ~/.grok/bin/agent-host)
writes each session to ~/.grok/sessions/<folder, URL-encoded>/<session id>/updates.jsonl ($GROK_HOME instead of ~/.grok
when that is set): one JSON-RPC line per Agent Client Protocol session update, {"method": "session/update" (or
"_x.ai/session/update"), "params": {"sessionId", "update": {"sessionUpdate": "user_message_chunk" |
"agent_message_chunk" | "agent_thought_chunk" | "tool_call" | "tool_call_update" | "plan" | ...}}}. A message comes
in pieces, one line each, while it is written: they're joined into one item, and the pieces at the end of a file
written in the last few seconds wait for the next read (READ_HOLD), so a message is shown once, whole. HPC Hub starts
a new Grok Build chat with --session-id <a new id> (catalog.command), so the tab finds it the same way.

What waits on you (Cursor's "Run this command?", the workspace trust question) isn't in the file: it is read from
the pane's screen (parse_screen), and the terminal answers it."""

import base64
import json
import re
import shlex

from ..core.ssh import SshMaster
from ..core.text import t
from ..terminals import tmux
from . import chat_ask, chat_forms, chat_view

NAME = "Cursor"
MODES = False  # Cursor's Shift+Tab goes Agent, Plan, Debug, Ask: not Claude's modes for chat.mode to switch
READ_HOLD = 3  # seconds: a Grok Build message's last pieces in a file written this recently wait for the next read
READ_MAX = 800_000  # bytes read at once; the first read shows this much of a long chat's end
STRING_MAX = 12_000  # characters kept of any one string
WORDS_MAX = 400_000  # of what you and the agent say, a plan, a command: read and copied whole (chat_view.py)
TAG = re.compile(r"^hpchub-cursor-(?:host-|\d*-?)([0-9a-f]{8})$")  # host: a server without Slurm

# Runs on the cluster (python3 3.6+). argv[1]: base64 JSON {tag, file, offset, ago, pane}. Prints one JSON object;
# each line read comes with "_at", where it starts in the file.
SCRIPT = r'''
import base64, glob, json, os, re, sys, time
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)
a = json.loads(base64.b64decode(sys.argv[1]).decode())
READ_MAX, STRING_MAX, WORDS_MAX = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[5])
HOLD = float(sys.argv[4])
data_dir = os.environ.get("CURSOR_DATA_DIR", "").strip() or os.path.expanduser("~/.cursor")
root = os.path.realpath(os.path.join(data_dir, "projects"))
grok_home = os.environ.get("GROK_HOME", "").strip() or os.path.expanduser("~/.grok")
groot = os.path.realpath(os.path.join(grok_home, "sessions"))
def is_grok(p):
    r = os.path.realpath(p)
    return r.startswith(groot + os.sep) and os.path.basename(r) == "updates.jsonl"
def ours(p):
    r = os.path.realpath(p)
    if is_grok(p):
        return True
    return r.startswith(root + os.sep) and r.endswith(".jsonl") and os.sep + "agent-transcripts" + os.sep in r
def grok_chats(group, tag):
    return [p for p in glob.glob(os.path.join(group, tag + "*", "updates.jsonl")) if is_grok(p)]
def piece(d):
    u = d.get("params") if isinstance(d.get("params"), dict) else {}
    for x in (u.get("update"), d.get("update"), d):
        if isinstance(x, dict) and isinstance(x.get("sessionUpdate"), str):
            return x["sessionUpdate"].endswith("_chunk")
    return False
WHOLE = ("text", "command")
def shrink(v, key="", out=False):  # out: inside what a tool gave back
    if isinstance(v, str):
        most = WORDS_MAX if key in WHOLE and not out else STRING_MAX
        return v if len(v) <= most else v[:most] + "\n[%d more characters]" % (len(v) - most)
    if isinstance(v, list):
        return [shrink(x, key, out) for x in v]
    if isinstance(v, dict):
        tool = str(v.get("sessionUpdate")).startswith("tool_call")
        return dict((k, shrink(x, "text" if k == "content" and "role" in v else k,
                               out or tool and k in ("content", "rawOutput"))) for k, x in v.items())
    return v
def chats(folder, tag):
    return [p for p in glob.glob(os.path.join(folder, tag + "*", tag + "*.jsonl")) if ours(p)]
home = os.path.expanduser("~")
path = a.get("file") or ""
path = os.path.join(home, path[2:]) if path.startswith("~/") else path
if path and not ours(path):
    path = ""
if not path and a.get("tag"):
    found = chats(os.path.join(root, "*", "agent-transcripts"), a["tag"])
    found += grok_chats(os.path.join(groot, "*"), a["tag"])
    found = [p for _, p in aged(found)]
    path = found[-1] if found else ""
offset = int(a.get("offset", -1))
def begun(p):
    """When a chat began: its folder was last changed as its files were made, and the first of them stays."""
    folder, at = os.path.dirname(p), []
    for x in [folder] + glob.glob(os.path.join(folder, "*")):
        try:
            at.append(os.path.getmtime(x))
        except OSError:  # quiet: gone since it was listed
            pass
    return min(at) if at else 0
def on_screen(p):
    """Does the tab's screen (a["pane"], without spaces) show the chat's first message?"""
    try:
        with open(p, "rb") as f:
            text = "".join(re.findall(r"<user_query>(.*?)</user_query>",
                                      f.read(1 << 20).decode("utf-8", "replace"))[:1])
    except OSError:  # quiet: gone since it was listed
        return False
    text = re.sub(r"\s|\\n", "", text)[:60]
    return len(text) > 7 and text in (a.get("pane") or "")
if path and a.get("ago"):  # after /clear Cursor (and Grok Build, /new) begins a new chat in the same folder
    group, since = os.path.dirname(os.path.dirname(path)), time.time() - a["ago"] - 2
    if begun(path) < since:
        newer = [p for p in (grok_chats(group, "") if is_grok(path) else chats(group, "")) if begun(p) >= since]
        # its screen says which; without that, the first one begun in the minute after
        newer = [p for p in newer if on_screen(p)] or [p for p in newer if begun(p) < since + 62]
        if newer:
            path, offset = min(newer, key=begun), 0
if not path:
    print(json.dumps({"waiting": True}))
    sys.exit(0)
try:
    size = os.path.getsize(path)
except OSError:  # quiet: gone since it was found: the app asks again
    print(json.dumps({"waiting": True}))
    sys.exit(0)
start, trimmed, reset = offset, False, False
if offset < 0:  # the first read: only the end of a long chat
    start = max(0, size - READ_MAX)
    trimmed = start > 0
elif offset > size:  # a different file now: from its start
    start, reset = 0, True
with open(path, "rb") as f:
    f.seek(start)
    data = f.read(min(READ_MAX, size - start))
skip = 0
if trimmed:  # begin at a whole line
    cut = data.find(b"\n")
    skip = cut + 1 if cut >= 0 else len(data)
end = data.rfind(b"\n")  # and stop after one: a line still being written comes next time
done = end + 1 if end >= skip else skip
lines, at = [], start + skip
for raw in data[skip:done].split(b"\n"):
    here, at = at, at + len(raw) + 1
    try:
        d = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:  # quiet: a line still being written: read next time
        continue
    if isinstance(d, dict):
        d = shrink(d)
        d["_at"] = here
        lines.append(d)
held = len(lines)
if HOLD and is_grok(path) and os.path.getmtime(path) > time.time() - HOLD:  # a message still being written
    while held and piece(lines[held - 1]):
        held -= 1
    if held < len(lines):
        done = lines[held]["_at"] - start
        lines = lines[:held]
shown = path.replace(home, "~", 1) if path.startswith(home + os.sep) else path
print(json.dumps({"file": shown, "offset": start + done, "size": size, "trimmed": trimmed, "reset": reset,
                  "lines": lines}))
'''


def tag_of(session: str) -> str:
    """The chat id's first 8 characters, from a Cursor tab's tmux name; "" for other tabs."""
    m = TAG.match(session)
    return m.group(1) if m else ""


WHERE = r'''
import glob, json, os, sys
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)
from urllib.parse import unquote
tag = sys.argv[1]
data_dir = os.environ.get("CURSOR_DATA_DIR", "").strip() or os.path.expanduser("~/.cursor")
root = os.path.realpath(os.path.join(data_dir, "projects"))
grok_home = os.environ.get("GROK_HOME", "").strip() or os.path.expanduser("~/.grok")
groot = os.path.realpath(os.path.join(grok_home, "sessions"))
found = [p for p in glob.glob(os.path.join(root, "*", "agent-transcripts", tag + "*", tag + "*.jsonl"))
         if os.path.realpath(p).startswith(root + os.sep)]
found += [p for p in glob.glob(os.path.join(groot, "*", tag + "*", "updates.jsonl"))
          if os.path.realpath(p).startswith(groot + os.sep)]
found = [p for _, p in aged(found)]
cid, folder = "", ""
for place in () if found else (root, groot):
    try:
        os.listdir(place)
    except FileNotFoundError:  # quiet: no chat was ever saved here
        pass
    except OSError as e:  # it can't be read now, which doesn't say that there is no chat
        sys.exit("%s: %s" % (e.filename, e.strerror))
if found and os.path.basename(found[-1]) == "updates.jsonl":  # Grok Build: the folder names the session's own
    cid = os.path.basename(os.path.dirname(found[-1]))
    group = os.path.dirname(os.path.dirname(found[-1]))
    try:
        with open(os.path.join(group, ".cwd")) as f:  # a name too long to encode: the path is kept here
            folder = f.read().strip()
    except (IOError, OSError):  # quiet: the usual case, the group's name is the folder, URL-encoded
        folder = unquote(os.path.basename(group))
    if not folder.startswith("/"):
        folder = ""
elif found:
    cid = os.path.basename(found[-1])[:-len(".jsonl")]
print(json.dumps({"chat_id": cid, "folder": folder}))
'''


def where(ssh: SshMaster, session: str) -> dict:
    """A Cursor tab's conversation, also after its job ended: {chat_id, folder} for cursor-agent --resume."""
    tag = tag_of(session)
    if not tag:
        raise ValueError(t("backend.chat.notFound"))
    res = ssh.run(f"python3 -I -c {shlex.quote(WHERE)} {shlex.quote(tag)}", timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.notFound"))
    if not data.get("chat_id"):
        raise chat_view.NotSaved(t("backend.chat.neverSaved", agent=NAME))
    return {"chat_id": data["chat_id"], "folder": data.get("folder") or ""}


EFFORT_SUFFIX = re.compile(r"^(.+?)-(none|minimal|low|medium|extra-high|high|xhigh|max)(-fast)?$")
RANK = {"none": 0, "minimal": 1, "low": 2, "medium": 3, "high": 4, "xhigh": 5, "max": 6}
# a model none of whose names goes without a level starts with the first of these it has
FIRST = ("high", "medium", "low", "xhigh", "max", "minimal", "none")


def _level_word(effort: str) -> re.Pattern:
    """The level in a model's name: "Claude Opus 5.6 Extra High", "GPT-5.6 Sol 1M High Fast", "Claude Opus 5 1M Low
    Thinking". Only the level its slug says: "Codex Max" is a name."""
    word = "(?:Extra High|XHigh)" if effort == "xhigh" else "(?<!Extra )High" if effort == "high" else effort
    return re.compile(rf"(?<!\s)\s+\(?{word}\)?(?=(?:\s+(?:No )?Thinking)?(?:\s+Fast)?(?:\s+\([^()]*\))?$)", re.I)


LEVEL_WORDS = {e: _level_word(e) for e in RANK}


DEFAULT_MODELS = [
    {"slug": "auto", "name": "Auto", "default": "", "efforts": []},
    {"slug": "composer-2.5", "name": "Composer 2.5", "default": "", "efforts": []},
    {"slug": "claude-opus-5-6", "name": "Claude Opus 5.6", "default": "high",
     "efforts": [{"value": e, "slug": f"claude-opus-5-6-{e}"} for e in ("low", "medium", "high")]},
    {"slug": "claude-sonnet-5-6", "name": "Claude Sonnet 5.6", "default": "high",
     "efforts": [{"value": e, "slug": f"claude-sonnet-5-6-{e}"} for e in ("low", "medium", "high")]},
    {"slug": "gpt-6.3-astra", "name": "GPT-6.3 Astra", "default": "high",
     "efforts": [{"value": e, "slug": f"gpt-6.3-astra-{e}"} for e in ("low", "medium", "high")]},
    {"slug": "gemini-3.8-flash", "name": "Gemini 3.8 Flash", "default": "high",
     "efforts": [{"value": e, "slug": f"gemini-3.8-flash-{e}"} for e in ("low", "medium", "high")]},
    {"slug": "grok-4.7", "name": "Grok 4.7", "default": "high",
     "efforts": [{"value": e, "slug": f"grok-4.7-{e}"} for e in ("low", "medium", "high")]},
]


def parse_models(text: str) -> list[dict]:
    """Parse `cursor-agent --list-models` output (`slug - Display Name` or `slug\\tDisplay Name`)."""
    groups: dict[str, dict] = {}
    plain: dict[str, str] = {}  # the slugs without a level, and their names
    order: list[str] = []
    for raw in text.splitlines():
        line = chat_view.TERMINAL_CODES.sub("", raw).strip().lstrip("*•>- ").strip()
        if not line or line.lower().startswith(("available", "tip:", "loading")):
            continue
        if " - " in line:
            slug, label = [p.strip() for p in line.split(" - ", 1)]
        elif "\t" in line:
            slug, label = [p.strip() for p in line.split("\t", 1)]
        else:
            continue
        slug = slug.split()[0]
        if not slug or not re.fullmatch(r"[\w.:-]+", slug):
            continue
        label = re.sub(r"[\u200b-\u200d\ufeff]", "", label)
        label = re.sub(r"(?<!\s)\s*\((current|default)\)\s*$", "", label, flags=re.I).strip() or slug
        m = EFFORT_SUFFIX.match(slug)
        if not m:
            if slug not in groups and slug not in plain:
                order.append(slug)
            plain.setdefault(slug, label)
            continue
        base, effort = m.group(1) + (m.group(3) or ""), "xhigh" if m.group(2) == "extra-high" else m.group(2)
        word = LEVEL_WORDS[effort]
        if base not in groups:
            groups[base] = {"slug": base, "name": word.sub("", label, count=1).strip() or label, "default": "",
                            "efforts": []}
            if base not in plain:
                order.append(base)
        if not word.search(label):  # Cursor names its own choice of level without one
            groups[base]["default"] = effort
        if not any(e["value"] == effort for e in groups[base]["efforts"]):
            groups[base]["efforts"].append({"value": effort, "slug": slug})
    for slug, label in plain.items():
        g = groups.get(slug)
        if not g:
            groups[slug] = {"slug": slug, "name": label, "default": "", "efforts": []}
        else:  # "gpt-5.2" beside "gpt-5.2-low" and "-high": Cursor's own level of that model, the one not listed
            level = next(e for e in ("medium", "high", "low", "xhigh", "max", "minimal", "none", "")
                         if all(x["value"] != e for x in g["efforts"]))
            g.update(name=label, default=level)
            g["efforts"].append({"value": level, "slug": slug})
    for g in groups.values():
        g["efforts"].sort(key=lambda e: RANK.get(e["value"], 99))
        has = [e["value"] for e in g["efforts"]]
        if has and not g["default"]:
            g["default"] = next((e for e in FIRST if e in has), has[0])
    return [groups[k] for k in order]


def models(ssh: SshMaster) -> list[dict]:
    """Cursor's available models from `cursor-agent --list-models`, falling back to built-in defaults."""
    res = ssh.read('export PATH="$HOME/.local/bin:$PATH"; cursor-agent --list-models 2>/dev/null', timeout=20)
    parsed = parse_models(res.stdout or "") if res.returncode == 0 else []
    return parsed or DEFAULT_MODELS


def read_command(tag: str, file: str = "", offset: int = -1, ago: float = 0, pane: str = "") -> str:
    a = {"tag": tag, "file": file, "offset": offset, "ago": ago, "pane": pane}
    args = base64.b64encode(json.dumps(a).encode()).decode()
    return f"python3 -I -c {shlex.quote(SCRIPT)} {args} {READ_MAX} {STRING_MAX} {READ_HOLD} {WORDS_MAX}"


_pane: dict[str, str] = {}  # tab -> its screen at the last look, without spaces


def seen(session: str, text: str) -> None:
    """Keep what the tab's screen shows, for read() after /clear."""
    _pane[session] = re.sub(r"\s", "", chat_view.TERMINAL_CODES.sub("", text))[-8000:]


def read(ssh: SshMaster, session: str, file: str = "", offset: int = -1, ago: float = 0) -> dict:
    """The tab's chat from offset on (-1: its end). ago: seconds since you sent /clear (0: you didn't)."""
    tag = tag_of(session)
    if not tag and not file:
        return {"waiting": True, "unknown": True}
    res = ssh.run(read_command(tag, file, offset, ago, _pane.get(session, "") if ago else ""), timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))
    if data.get("waiting"):
        return {"waiting": True}
    lines = data.get("lines") or []
    return {"file": data["file"], "offset": data["offset"], "size": data["size"], "trimmed": data["trimmed"],
            "reset": data.get("reset", False), "cwd": _cwd(lines),
            "events": chat_view.own_ids(events(lines), data["file"]), "links": []}


# -- the conversation, as the Chat view shows it --------------------------------------------------------


def _cwd(lines: list[dict]) -> str:
    """The folder Cursor works in, from its last shell command that says (the file has no other record of it)."""
    for d in reversed(lines):
        for b in _content(d):
            folder = b.get("input", {}).get("working_directory") if isinstance(b.get("input"), dict) else None
            if b.get("type") == "tool_use" and isinstance(folder, str) and folder.startswith("/"):
                return folder
    return ""


def _content(d) -> list[dict]:
    msg = d.get("message") if isinstance(d, dict) and isinstance(d.get("message"), dict) else {}
    content = msg.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _said(text: str) -> str:
    """What you wrote, out of what Cursor sends its model ("<timestamp>…</timestamp> <user_query>…</user_query>");
    "" for what Cursor adds on its own (its tool lists, reminders)."""
    said = chat_view._tagged(text, "user_query", cut=True)
    if said is not None:
        return said.strip()
    text = text.strip()
    return "" if text.startswith("<") else text


def _tool(name: str, given) -> tuple[str, dict]:
    """Cursor's tool call in the names and fields the view knows from Claude (model.ts describe)."""
    i = dict(given) if isinstance(given, dict) else {"input": given}
    path = i.get("path")
    if name in ("Read", "ReadFile"):
        return "Read", {**i, "file_path": path}
    if name == "Write":
        return "Write", {**i, "file_path": path, "content": i.get("contents", "")}
    if name == "StrReplace":
        return "Edit", {**i, "file_path": path}
    if name == "Shell":
        return "Bash", i
    if name == "rg":
        return "Grep", i
    if name == "Glob":
        return "Glob", {**i, "pattern": i.get("glob_pattern", ""), "path": i.get("target_directory", "")}
    if name == "WebSearch":
        return "WebSearch", {**i, "query": i.get("search_term", "")}
    if name == "TodoWrite":  # merge: only the changed items come, some without their text
        todos = [t for t in i.get("todos", []) if isinstance(t, dict) and t.get("content")]
        return "TodoWrite", {**i, "todos": todos}
    return name, i


def _update(d) -> dict | None:
    """A Grok Build line's session update ({"sessionUpdate": ...}), from its JSON-RPC envelope; None for others."""
    if not isinstance(d, dict):
        return None
    params = d.get("params") if isinstance(d.get("params"), dict) else {}
    for u in (params.get("update"), d.get("update"), d):
        if isinstance(u, dict) and isinstance(u.get("sessionUpdate"), str):
            return u
    return None


def _texts(content) -> str:
    """The text in an update's content: one block ({"type": "text", "text"}), a list of them, or ACP's tool call
    content ([{"type": "content", "content": {"type": "text", "text"}}]); diffs and terminals left out."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "content":
            return _texts(content.get("content"))
        return str(content.get("text") or "") if content.get("type", "text") == "text" else ""
    if isinstance(content, list):
        return "".join(_texts(c) for c in content)
    return ""


def _output(u: dict) -> str:
    text = _texts(u.get("content"))
    raw = u.get("rawOutput")
    if not text and isinstance(raw, str):
        text = raw
    elif not text and isinstance(raw, dict):
        text = "\n".join(str(raw[k]) for k in ("output", "stdout", "stderr", "error") if raw.get(k))
    return text.strip()


def _grok_tool(u: dict) -> tuple[str, dict]:
    """A Grok Build tool call (ACP: a kind, a title, rawInput, locations) in the names and fields the view knows from
    Claude (model.ts describe)."""
    raw = u.get("rawInput")
    i = dict(raw) if isinstance(raw, dict) else ({"input": raw} if raw is not None else {})
    title = str(u.get("title") or "")
    places = u.get("locations") if isinstance(u.get("locations"), list) else []
    path = next((str(p["path"]) for p in places if isinstance(p, dict) and p.get("path")), "")
    path = path or str(i.get("file_path") or i.get("path") or "")
    kind = u.get("kind")
    if kind == "read":
        return "Read", {**i, "file_path": path}
    if kind in ("edit", "delete", "move"):
        return "Edit", {**i, "file_path": path}
    if kind == "execute":
        return "Bash", {**i, "command": str(i.get("command") or title)}
    if kind == "search":
        return "Grep", {**i, "pattern": str(i.get("pattern") or i.get("query") or title), "path": path}
    if kind == "fetch":
        return "WebFetch", {**i, "url": str(i.get("url") or title)}
    if kind == "think":
        return "Thinking", {"text": title}
    return title or str(kind or "tool"), i


CHUNK = {"user_message_chunk": "user", "agent_message_chunk": "text", "agent_thought_chunk": "thought"}


def grok_events(lines: list[dict]) -> list[dict]:
    """Grok Build's session updates as the view's items: a message's pieces joined into one (its id: where the first
    starts), each tool call with its result once it has one, and its plan as a to-do list."""
    out: list[dict] = []
    run: list = []  # the message being joined: [kind, line, pieces]

    def flush():
        if not run:
            return
        kind, at, pieces = run
        run.clear()
        text = "".join(pieces).strip()
        if kind == "user":
            text = _said(text)
        if not text:
            return
        if kind == "thought":
            out.append({"kind": "tool", "id": at, "name": "Thinking", "input": {"text": text}, "line": at})
            out.append({"kind": "result", "id": f"{at}-r", "tool": at, "text": "", "error": False, "line": at})
        else:
            out.append({"kind": kind, "id": at, "text": text, "line": at})

    for d in lines:
        u = _update(d)
        if u is None:
            continue
        at = str(d.get("_at", len(out)))
        kind = u["sessionUpdate"]
        if kind in CHUNK:
            if run and run[0] == CHUNK[kind]:
                run[2].append(_texts(u.get("content")))
            else:
                flush()
                run.extend([CHUNK[kind], at, [_texts(u.get("content"))]])
            continue
        flush()
        call = str(u.get("toolCallId") or at)
        if kind == "tool_call":
            name, given = _grok_tool(u)
            out.append({"kind": "tool", "id": f"tool-{call}", "name": name, "input": given, "line": at})
        if kind in ("tool_call", "tool_call_update") and u.get("status") in ("completed", "failed"):
            out.append({"kind": "result", "id": f"{at}-r", "tool": f"tool-{call}", "text": _output(u),
                        "error": u.get("status") == "failed", "line": at})
        elif kind == "plan" and isinstance(u.get("entries"), list):
            todos = [{"content": str(e.get("content", "")), "status": str(e.get("status", "pending"))}
                     for e in u["entries"] if isinstance(e, dict) and e.get("content")]
            out.append({"kind": "tool", "id": at, "name": "TodoWrite", "input": {"todos": todos}, "line": at})
            out.append({"kind": "result", "id": f"{at}-r", "tool": at, "text": "", "error": False, "line": at})
    flush()
    return out


def events(lines: list[dict]) -> list[dict]:
    """Cursor's lines as the view's items (the same as chat_view.events gives for Claude): your messages, its text,
    its tool calls (each with an empty result: Cursor writes none), and a note when a turn was stopped or ended in
    an error. Grok Build's lines: grok_events."""
    if any(_update(d) is not None for d in lines):
        return grok_events(lines)
    out: list[dict] = []
    for d in lines:
        if not isinstance(d, dict):
            continue
        at = str(d.get("_at", len(out)))
        if d.get("type") == "turn_ended":
            if d.get("status") == "aborted":  # you stopped it (Esc): your message went back into its box, unsaved
                out.append({"kind": "note", "id": at, "text": t("backend.chat.stopped"), "line": at})
            elif d.get("status") == "error":
                why = str(d.get("error") or "").strip()
                out.append({"kind": "note", "id": at, "text": t("backend.chat.cursorStoppedWhy", why=why) if why
                            else t("backend.chat.cursorStopped"),
                            "line": at})
            continue
        role = d.get("role")
        for i, b in enumerate(_content(d)):
            kind = b.get("type")
            if kind == "text" and role == "user":
                text = _said(str(b.get("text") or ""))
                if text:
                    out.append({"kind": "user", "id": f"{at}-{i}", "text": text, "line": at})
            elif kind == "text" and role == "assistant" and str(b.get("text") or "").strip():
                out.append({"kind": "text", "id": f"{at}-{i}", "text": str(b["text"]).strip(), "line": at})
            elif kind == "tool_use" and role == "assistant":
                name, given = _tool(str(b.get("name", "")), b.get("input"))
                out.append({"kind": "tool", "id": f"{at}-{i}", "name": name, "input": given, "line": at})
                # Cursor keeps no result: an empty one, so the card doesn't say "running" for ever (the view says
                # Cursor is working while it does)
                out.append({"kind": "result", "id": f"{at}-{i}-r", "tool": f"{at}-{i}", "text": "", "error": False,
                            "line": at})
    return out


# -- what waits on you, from the screen -----------------------------------------------------------------

TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
SGR = re.compile(r"\x1b\[([0-9;]*)m")
# the input box's edges: half blocks across the pane, set in by one at most (what Cursor says or asks is set in further)
TOP = re.compile(r"^ ?▄{20,}$")
BOTTOM = re.compile(r"^ ?▀{20,}$")
PROMPT = re.compile(r"^\s*→ ?")
BUSY = "ctrl+c to stop"  # at the right of the box while Cursor works
# what an empty box shows, dim: told apart by its style, or in plain text by these words
HINTS = ("Plan, search, build anything", "Add a follow-up", "Tell the agent what to do instead")


def _dim_text(raw_row: str) -> bool:
    """Is most of what follows the box's arrow drawn dim (SGR 2): Cursor's hint, not something typed? The cursor
    sits on its first letter, drawn reversed, so it goes by most of the letters."""
    at = raw_row.find("→")
    if at < 0:
        return False
    dim = plain = 0
    on = False
    pos = at + 1
    for m in SGR.finditer(raw_row, pos):
        for ch in raw_row[pos:m.start()]:
            if ch.strip():
                dim, plain = dim + on, plain + (not on)
        params = m.group(1).split(";") if m.group(1) else ["0"]
        for p in params:
            if p in ("0", "22", ""):
                on = False
            elif p == "2":
                on = True
        pos = m.end()
    for ch in raw_row[pos:]:
        if ch.strip():
            dim, plain = dim + on, plain + (not on)
    return dim > plain


LINE = re.compile(r"^─{20,}$")


def _marked(rows: list[str]) -> bool:
    return chat_forms.waits(rows) or any(re.match(r"^\s{0,3}Run this command\?", ln) for ln in rows)


def _box(lines: list[str]) -> tuple[int, int] | None:
    """Where the input box is (its two edges), or None: the lowest ▄ … ▀ pair with the prompt (→) just inside."""
    bottoms = [i for i, ln in enumerate(lines) if BOTTOM.match(ln)]
    for bottom in reversed(bottoms[-3:]):
        top = next((i for i in range(bottom - 1, max(-1, bottom - 40), -1) if TOP.match(lines[i])), None)
        if top is not None and bottom - top >= 2 and len(lines) - bottom <= 8 and len(lines[top]) == len(lines[bottom]):
            # an old frame Cursor left behind can sit above the real first row: the last row with the arrow
            first = max((i for i in range(top + 1, bottom) if PROMPT.match(lines[i])), default=None)
            if first is not None:
                # a question down from the last line drawn across the pane: no input box
                line = max((i for i in range(top) if LINE.match(lines[i])), default=None)
                return None if line is not None and _marked(lines[line + 1:top]) else (first - 1, bottom)
    return None


def _draft(lines: list[str], raw: list[str], where: tuple[int, int]) -> str:
    top, bottom = where
    rows = lines[top + 1:bottom]
    if not rows:
        return ""
    if top + 1 < len(raw) and _dim_text(raw[top + 1]):
        return ""
    text = "\n".join([PROMPT.sub("", rows[0], count=1)] + [r[4:] if r.startswith("    ") else r.strip()
                                                            for r in rows[1:]])
    text = text.replace(BUSY, "").strip()
    plain = not any("\x1b[" in r for r in raw)  # no styles to tell by: the hint's own words
    if (plain or len(rows) == 1) and text.startswith(HINTS):
        return ""
    return text


def parse_screen(text: str) -> dict:
    """The pane (with its styles, or as plain text), in the shape chat_view.parse_screen gives for Claude: busy
    (Cursor is working), mode (plan when Cursor says Plan under its box, else ask), ask (a question is up, for the
    terminal), ready (its input box is up), box (typing goes into it) and draft (what is in that box, not sent)."""
    raw = text.splitlines()
    lines = [TERMINAL_CODES.sub("", ln).rstrip() for ln in raw]
    while lines and not lines[-1].strip():
        lines.pop()
        raw.pop()
    where = _box(lines)
    ask = None
    # no screen of its questions has been captured, so the view knows no form of them: the terminal answers
    if chat_forms.waits(lines[where[1] + 1:] if where else lines[-30:]):
        ask = chat_view.waiting("Cursor", lines)
    up = where is not None and ask is None
    if not up and _signing_in(lines):
        ask = chat_view.sign_in("Cursor", lines, ask)
    inside = "\n".join(lines[where[0] + 1:where[1]]).lower() if where else ""
    under = "\n".join(lines[where[1] + 1:where[1] + 4]).lower() if where else ""
    busy = up and BUSY in inside
    mode = "plan" if "plan (shift+tab" in under else "ask"
    out = {"busy": busy, "background": False, "mode": mode, "ask": ask, "ready": up or ask is not None,
           "box": up, "draft": _draft(lines, raw, where) if up and where else ""}
    if up and where:  # what keys go to (chat_ask.guarded)
        out["at"] = {"box": chat_ask.rows_of(lines[where[0]:where[1] + 1]), "high": where[1] - where[0] + 1}
    if warn := chat_view.limit_warning(lines):
        out["warning"] = warn
    return out


SIGN_IN = (
    "authenticating with cursor",
    "waiting for browser authentication",
    "cursor.com/logindeepcontrol",
    "press any key to log in",
    "press any key to sign in",
    "click this link to log in",
    "press q to show a qr code to log in",
    "not logged in",
    "sign in to cursor",
    "choose a sign-in method",  # Grok Build's first screen: Sign in with Cursor, with Grok, or an API key
)


def _signing_in(lines: list[str]) -> bool:
    bottom = "\n".join(lines[-30:]).lower()
    return any(words in bottom for words in SIGN_IN)


def screen(ssh: SshMaster, session: str, node: str = "") -> dict:
    res = chat_view.read_screen(ssh, session, node)
    if nobody := chat_view.over(res, "ask"):
        return nobody
    seen(session, res.stdout)
    return parse_screen(res.stdout)


# Cursor reads keys that come together as one; each goes on its own, a moment apart (tried on 2026.11.22: "Down Down
# Enter" in one go moved once and chose nothing; C-a C-k at once left the text where it was)
GAP = "sleep 0.15"
KEYS = {**{c: c for c in "abcdefghijklmnopqrstuvwxyz0123456789"}, "tab": "Tab", "btab": "BTab", "escape": "Escape",
        "enter": "Enter"}
MOVE = re.compile(r"^(move|go):([+-]\d)$")  # move: to a choice and Enter; go: only to it
CLEAR_MAX = 40  # lines of a draft cleared at most


def _keys(session: str, keys: list[str]) -> str:
    target = shlex.quote(session + ":")
    return tmux.leave_scroll(target) + f" && {GAP} && ".join(f"tmux send-keys -t {target} {k}" for k in keys)


def clear_keys(draft: str, high: int = 0) -> list[str]:
    """Keys that empty Cursor's input box from its end: each line's text, then the line break before it. high: how
    many rows the box has, for a line that wraps in a narrow pane."""
    n = min(max(draft.count("\n") + 1 + len(draft) // 100, high), CLEAR_MAX)
    return ["C-e", "C-u", "BSpace"] * n


def clear_command(session: str, draft: str, node: str = "", high: int = 0) -> str:
    """Empty Cursor's input box without sending."""
    return tmux.on(node, _keys(session, clear_keys(draft, high)))


def send_command(session: str, text: str, draft: str = "", node: str = "") -> str:
    """Your message to Cursor as one paste, then Enter a moment later; what was in its input box is emptied first,
    so your message goes on its own."""
    line = tmux.send_text(session, text, "", False) + f" && {GAP} && {GAP} && " + _keys(session, ["Enter"])
    if draft:
        line = _keys(session, clear_keys(draft)) + f" && {GAP} && " + line
    return tmux.on(node, line)


def key_command(session: str, key: str, node: str = "") -> str:
    """The keys for an answer: the key Cursor names beside a choice (y, n, tab, btab), escape (stops Cursor while it
    works and gives your message back into its box, as Claude does), enter, move:+N (down N choices, then Enter) or
    go:+N (only down)."""
    move = MOVE.fullmatch(key)
    if move:
        n = int(move.group(2))
        keys = ["Down" if n > 0 else "Up"] * abs(n) + (["Enter"] if move.group(1) == "move" else [])
    elif key in KEYS:
        keys = [KEYS[key]]
    else:
        raise ValueError(t("backend.chat.notAKey", pressed=key))
    return tmux.on(node, _keys(session, keys))
