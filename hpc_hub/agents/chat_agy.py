"""The Chat view of an Antigravity (agy) tab: the same running agy as the terminal, shown as a conversation.

agy keeps each conversation in ~/.gemini/antigravity-cli/conversations/<id>.db: SQLite, one row per step (your
message, its answer, each tool call), the step itself as protobuf (gemini_coder.Step, whose schema the agy program
carries). Rows are written as the chat goes, in WAL mode: read on the node agy runs on, so the newest steps (still in
the -wal file) are seen, and nothing is written there by us. A step still running is read again next time.

agy picks a new chat's id itself, so HPC Hub starts it with --log-file ~/.hpc-hub/agy/<tag>.log (catalog.command) and
the tab's tmux name ends in the tag (hpchub-agy-<job>-<tag>): agy logs "Streaming conversation <id>" for the chat it
shows, also after /clear. A resumed chat's tag is its id's first 8 characters, so it is found without the log too.

What waits on you (a permission question, a question with choices) is read from the pane (parse_screen)."""

import base64
import json
import re
import shlex

from ..core.ssh import SshMaster
from ..core.text import t
from ..terminals import tmux
from . import chat_view

NAME = "Antigravity"
MODES = True  # Shift+Tab goes through its modes in Claude's order: default, accept-edits, plan (and auto)
ON_NODE = True  # read on the node agy runs on (chat.read passes it)
TAG = re.compile(r"^hpchub-agy-(?:host-|\d*-?)([0-9a-f]{8})$")  # host: a server without Slurm
LOG_DIR = "~/.hpc-hub/agy"
FIRST_STEPS = 300  # steps the first read shows of a long chat (its end)
STEPS_MAX = 400  # steps read at once
READ_MAX = 2_000_000  # bytes of steps read at once, about
STRING_MAX = 12_000  # characters kept of any one string
WORDS_MAX = 400_000  # of what you and the agent say, a plan, a command: read and copied whole (chat_view.py)


def log_file(tag: str) -> str:
    """Where agy writes its log for the tab with this tag (catalog.command), so the chat it shows is found."""
    return f"{LOG_DIR}/{tag}.log"


def tag_of(session: str) -> str:
    m = TAG.match(session)
    return m.group(1) if m else ""


# Runs on the cluster (python3 3.6+), on the node agy runs on. argv[1]: base64 JSON {tag, file, offset}. Prints one
# JSON object: the steps from offset on, each cut down to what the view shows ("lines").
SCRIPT = r'''
import base64, glob, json, os, re, sqlite3, sys
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)
try:
    from urllib.parse import unquote
except ImportError:  # quiet: Python 2's name for it (on the cluster)
    from urllib import unquote
a = json.loads(base64.b64decode(sys.argv[1]).decode())
FIRST, STEPS, READ_MAX, STRING_MAX, WORDS_MAX = [int(x) for x in sys.argv[2:7]]
home = os.path.expanduser("~")
conv = os.path.realpath(os.path.join(home, ".gemini", "antigravity-cli", "conversations"))
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
tag = a.get("tag") or ""
tag = tag if re.match(r"[0-9a-f]{8}\Z", tag) else ""
WHOLE = ("user", "text", "args")
def shrink(v, key=""):
    if isinstance(v, str):
        most = WORDS_MAX if key in WHOLE else STRING_MAX
        return v if len(v) <= most else v[:most] + "\n[%d more characters]" % (len(v) - most)
    if isinstance(v, list):
        return [shrink(x, key) for x in v]
    if isinstance(v, dict):
        return dict((k, shrink(x, k)) for k, x in v.items())
    return v
def shown_in_log():
    path = os.path.join(home, ".hpc-hub", "agy", tag + ".log")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 4000000))
            text = f.read().decode("utf-8", "replace")
    except OSError:  # quiet: no agy log yet: no chat to name
        return ""
    found = re.findall(r"Streaming conversation (" + UUID + ")", text) or \
        re.findall(r"Created conversation (" + UUID + ")", text)
    return found[-1] if found else ""
cid = shown_in_log() if tag else ""
if not cid and tag:  # a chat HPC Hub resumed: its tag is the start of its id
    found = [p for p in glob.glob(os.path.join(conv, tag + "*.db")) if re.match(UUID + r"\.db$", os.path.basename(p))]
    found = [p for _, p in aged(found)]
    cid = os.path.basename(found[-1])[:-3] if found else ""
given = os.path.basename(a.get("file") or "")[:-3] if (a.get("file") or "").endswith(".db") else ""
given = given if re.match("^" + UUID + "$", given) else ""
cid = cid or given
path = os.path.join(conv, cid + ".db") if cid else ""
if not path or not os.path.isfile(path):
    print(json.dumps({"waiting": True}))
    sys.exit(0)
def varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i
def pb(b):
    out = {}
    i = 0
    try:
        while i < len(b):
            k, i = varint(b, i)
            f, w = k >> 3, k & 7
            if w == 0:
                v, i = varint(b, i)
            elif w == 2:
                n, i = varint(b, i)
                v, i = b[i:i + n], i + n
            elif w == 1:
                v, i = b[i:i + 8], i + 8
            elif w == 5:
                v, i = b[i:i + 4], i + 4
            else:
                break
            out.setdefault(f, []).append(v)
    except IndexError:  # quiet: a cut-off record: the fields read so far count
        pass
    return out
def one(d, f, default=b""):
    v = d.get(f)
    return v[0] if v else default
def txt(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else ""
def call(b):
    d = pb(b)
    return {"id": txt(one(d, 1)), "name": txt(one(d, 2)), "args": txt(one(d, 3))}
def error(b):
    d = pb(b)
    return txt(one(d, 1)) or txt(one(d, 2)) or txt(one(d, 3))
def step(idx, payload):
    d = pb(payload or b"")
    out = {"i": idx, "t": one(d, 1, 0), "s": one(d, 4, 0)}
    meta = pb(one(d, 5))
    if meta.get(4):
        out["call"] = call(meta[4][0])
    if d.get(19):  # your message
        u = pb(d[19][0])
        items = [txt(one(pb(x), 1)) for x in u.get(3, [])]
        out["user"] = txt(one(u, 1)) or txt(one(u, 2)) or "\n".join(x for x in items if x)
    if d.get(20):  # the answer: text and the tools it calls
        r = pb(d[20][0])
        out["text"] = txt(one(r, 8)) or txt(one(r, 1))
        out["calls"] = [call(x) for x in r.get(7, [])]
    if d.get(140):  # a tool's step: its result
        res = pb(one(pb(d[140][0]), 2))
        out["result"] = txt(one(res, 1))
    if d.get(31):
        out["error"] = error(d[31][0])
    if d.get(24):  # an error step
        out["error"] = out.get("error") or error(one(pb(d[24][0]), 3))
    return out
uri = "file:" + path + ("?mode=ro" if os.path.exists(path + "-wal") else "?mode=ro&immutable=1")
con = sqlite3.connect(uri, uri=True, timeout=10)
total = con.execute("select coalesce(max(idx) + 1, 0) from steps").fetchone()[0]
offset = int(a.get("offset", -1)) if given == cid else (0 if given else -1)
start, trimmed, reset = offset, False, False
if offset < 0:
    start = max(0, total - FIRST)
    trimmed = start > 0
elif offset > total:
    start, reset = 0, True
OPEN = (1, 2, 8, 9, 11)  # pending, running, generating, waiting, queued: read again next time
lines, used, nxt, held = [], 0, start, None
for idx, payload in con.execute("select idx, step_payload from steps where idx >= ? order by idx limit ?",
                                (start, STEPS)):
    used += len(payload or b"")
    if lines and used > READ_MAX:
        break
    s = step(idx, payload)
    nxt = idx + 1
    if s["s"] in OPEN:
        held = idx if held is None else held
        continue
    lines.append(shrink(s))
if held is not None and total - held < 200:  # one left running long ago (agy quit) holds nothing back
    nxt = held
cwd = ""
try:
    blob = con.execute("select data from trajectory_metadata_blob").fetchone()
    uris = pb(blob[0] if blob else b"").get(7, [])
    if uris and txt(uris[0]).startswith("file://"):
        cwd = unquote(txt(uris[0])[7:])
except sqlite3.Error:  # quiet: no folder recorded: the chat shows without one
    pass
shown = path.replace(home, "~", 1) if path.startswith(home + os.sep) else path
print(json.dumps({"file": shown, "id": cid, "offset": nxt, "size": total, "trimmed": trimmed, "reset": reset,
                  "cwd": cwd, "lines": lines}))
'''


def read_command(tag: str, file: str = "", offset: int = -1) -> str:
    args = base64.b64encode(json.dumps({"tag": tag, "file": file, "offset": offset}).encode()).decode()
    return f"python3 -I -c {shlex.quote(SCRIPT)} {args} {FIRST_STEPS} {STEPS_MAX} {READ_MAX} {STRING_MAX} {WORDS_MAX}"


def read(ssh: SshMaster, session: str, file: str = "", offset: int = -1, since: float = 0, node: str = "") -> dict:
    """The chat from offset (a step's number; -1: the end of it) on. Read on the node agy runs on (its newest steps
    are only there, in the -wal file); on the login node when it runs there. since: Claude's, not needed here (the
    log says when agy starts another chat)."""
    tag = tag_of(session)
    if not tag and not file:
        return {"waiting": True, "unknown": True}
    res = tmux.read_on(ssh, node, read_command(tag, file, offset), timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.unread"))
    if data.get("waiting"):
        return {"waiting": True}
    return {"file": data["file"], "offset": data["offset"], "size": data["size"], "trimmed": data["trimmed"],
            "reset": data.get("reset", False), "cwd": data.get("cwd", ""),
            "events": events(data.get("lines") or [], data.get("id", "")), "links": []}


# -- the conversation, as the Chat view shows it --------------------------------------------------------

USER, ANSWER = 14, 15
STOPPED = (6, 12)  # canceled, interrupted
FAILED = (6, 7, 12)  # canceled, error, interrupted


def _args(raw: str) -> dict:
    try:
        v = json.loads(raw or "{}")
    except ValueError:  # quiet: arguments that aren't JSON: the card shows none
        return {}
    return v if isinstance(v, dict) else {}


def tool(name: str, raw: str) -> tuple[str, dict]:
    """agy's tool call as the view's cards know them (named as Claude's: model.ts describe); others keep their own
    name and arguments."""
    a = _args(raw)
    path = a.get("Path") or a.get("AbsolutePath") or a.get("TargetFile") or ""
    if name == "run_command":
        return "Bash", {"command": a.get("CommandLine", ""), "description": a.get("toolSummary", "")}
    if name in ("read_file", "view_file"):
        return "Read", {"file_path": path}
    if name in ("write_file", "write_to_file"):
        return "Write", {"file_path": path, "content": a.get("Content", a.get("CodeContent", ""))}
    if name == "edit_file":
        return "Edit", {"file_path": path, "old_string": a.get("Target", ""), "new_string": a.get("Replacement", "")}
    if name == "replace_file_content":
        return "Edit", {"file_path": path, "old_string": a.get("TargetContent", ""),
                        "new_string": a.get("ReplacementContent", "")}
    if name == "multi_replace_file_content":
        chunks = a.get("ReplacementChunks") if isinstance(a.get("ReplacementChunks"), list) else []
        return "MultiEdit", {"file_path": path, "edits": [
            {"old_string": c.get("TargetContent", ""), "new_string": c.get("ReplacementContent", "")}
            for c in chunks if isinstance(c, dict)]}
    if name == "grep_search":
        return "Grep", {"pattern": a.get("Query", ""), "path": a.get("SearchPath", "")}
    if name == "find_by_name":
        return "Glob", {"pattern": a.get("Pattern", ""), "path": a.get("SearchDirectory", "")}
    if name == "search_web":
        return "WebSearch", {"query": a.get("query", "")}
    if name == "read_url_content":
        return "WebFetch", {"url": a.get("Url", a.get("url", ""))}
    return name, {k: v for k, v in a.items() if k not in ("toolAction", "toolSummary")}


def events(lines: list[dict], cid: str = "") -> list[dict]:
    """agy's steps as the view's items: your messages, its answers, each tool call and its result. Its own
    bookkeeping (system notes, checkpoints, reminders) and its thinking are left out."""
    out: list[dict] = []
    tools: set[str] = set()
    pre = (cid or "agy")[:8]
    for d in lines:
        if not isinstance(d, dict):
            continue
        i, kind, status = d.get("i", 0), d.get("t"), d.get("s")
        uid = f"{pre}-{i}"
        if kind == USER:
            text = str(d.get("user") or "").strip()
            if text:
                out.append({"kind": "user", "id": uid, "text": text})
            continue
        if kind == ANSWER:
            text = str(d.get("text") or "").strip()
            if text:
                out.append({"kind": "text", "id": uid, "text": text})
            for k, c in enumerate(d.get("calls") or []):
                tid = c.get("id") or f"{uid}-{k}"
                name, args = tool(c.get("name", ""), c.get("args", ""))
                out.append({"kind": "tool", "id": tid, "name": name, "input": args})
                tools.add(tid)
            if status in STOPPED:
                out.append({"kind": "note", "id": f"{uid}-stop", "text": t("backend.chat.stopped")})
            continue
        c = d.get("call") or {}
        error = str(d.get("error") or "")
        if not c.get("id"):
            if error:  # an error not tied to a tool: agy says so in the chat
                out.append({"kind": "note", "id": uid, "text": error.strip()})
            continue
        if c["id"] not in tools:  # its call came before what this read covers, or agy didn't list it
            name, args = tool(c.get("name", ""), c.get("args", ""))
            out.append({"kind": "tool", "id": c["id"], "name": name, "input": args})
            tools.add(c["id"])
        failed = bool(error) or status in FAILED
        out.append({"kind": "result", "id": f"{uid}-result", "tool": c["id"],
                    "text": chat_view.ANSI.sub("", error or str(d.get("result") or "")), "error": failed})
    return out


# -- what waits on you, from the screen -----------------------------------------------------------------

# a choice in agy's menus: "> 1. Yes, run command" (the picked one), "  2. ..."; or without numbers ("> Yes, I trust
# this folder"), with "↑/↓ Navigate · enter ..." under them
CHOICE = re.compile(r"^(\s*)(>\s)?\s*(?:(\d)\.\s+)?(\S.*?)\s*$")
HINT = "navigate"
RULE = re.compile(r"^\s*─{20,}\s*$")
FOOTER_MODES = (("accept-edits", "edits"), ("plan", "plan"), ("auto", "auto"))
BUSY = ("esc to cancel", "esc to interrupt")
# Antigravity's sign-in and first-start onboarding screens: the Chat view switches to the terminal (signIn.ts)
SIGN_IN = (
    "you are currently not signed in",
    "select login method",
    "open the url below in your browser",
    "open this url in a browser",
    "click here to authenticate",
    "paste the authorization code",
    "authorization code...",
    "choose your color scheme",
)


def _signing_in(lines: list[str]) -> bool:
    bottom = "\n".join(lines[-30:]).lower()
    return any(words in bottom for words in SIGN_IN)


def _menu(lines: list[str], use_move: bool = False) -> tuple[list[dict], int | None]:
    """The menu at the bottom: its choices (keys: the number, or move:+N for one without numbers or sign-in menus
    where agy requires Enter instead of digit shortcuts) and its first row."""
    hint = next((i for i in range(len(lines) - 1, max(-1, len(lines) - 8), -1) if HINT in lines[i].lower()
                 and "↑" in lines[i]), None)
    if hint is None:
        return [], None
    end = hint
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    top = end
    while top > 0 and lines[top - 1].strip() and CHOICE.match(lines[top - 1]) \
            and (lines[top - 1].startswith("  ") or lines[top - 1].lstrip().startswith(">")):
        top -= 1
    rows = [m for m in (CHOICE.match(ln) for ln in lines[top:end]) if m]
    numbered = any(m.group(3) for m in rows)
    choices: list[list] = []  # [label, picked]
    for m in rows:
        if numbered and not m.group(3) and choices:  # a long choice going on to the next row
            choices[-1][0] += " " + m.group(4)
        else:
            choices.append([m.group(4), bool(m.group(2))])
    marked = next((k for k, c in enumerate(choices) if c[1]), None)
    if len(choices) < 2 or marked is None:
        return [], None
    # numbers pick a choice at once in agy's chat prompts; sign-in & unnumbered menus need arrows + Enter
    return [{"key": str(k + 1) if (numbered and not use_move) else f"move:{k - marked:+d}", "label": c[0]}
            for k, c in enumerate(choices)], top


def _box(lines: list[str]) -> tuple[int, int] | None:
    rules = [i for i, ln in enumerate(lines) if RULE.match(ln)]
    for k in range(len(rules) - 1, 0, -1):
        top, bottom = rules[k - 1], rules[k]
        if len(lines) - bottom > 4:
            break
        if bottom - top >= 2 and re.match(r"^\s*>(?:\s|$)", lines[top + 1]):
            return top, bottom
    return None


def parse_screen(text: str) -> dict:
    """agy's pane: as chat_view.parse_screen says for Claude (busy, mode, ask, ready, box, draft)."""
    raw = text.splitlines()
    lines = [chat_view.TERMINAL_CODES.sub("", ln).rstrip() for ln in raw]
    while lines and not lines[-1].strip():
        lines.pop()
    footer = lines[-1].lower() if lines else ""
    busy = any(w in footer for w in BUSY)
    left = re.split(r"\s{3,}", footer.strip(), maxsplit=1)
    right = left[-1] if len(left) > 1 else ""
    mode = next((m for word, m in FOOTER_MODES if right.startswith(word + " ")), "ask")
    where = _box(lines)
    up = where is not None
    signing = not up and not busy and _signing_in(lines)
    ask = None
    options, first = _menu(lines, use_move=signing)
    if options and first is not None:
        # what it asks starts under the rule of its panel ("Command", "Question"); a menu without one, 10 rows up
        panel = next((k for k in range(first - 1, max(-1, first - 30), -1) if RULE.match(lines[k])), None)
        above = [ln.strip() for ln in lines[panel + 1 if panel is not None else max(0, first - 10):first]]
        above = [ln for ln in above if ln and ln != "Accessing workspace:"]
        q = next((k for k in range(len(above) - 1, -1, -1) if above[k].endswith("?")), None)
        fallback = t("backend.chat.waitingChoice", agent="Antigravity")
        question = above[q] if q is not None else (above[-1] if above else fallback)
        question = re.sub(r"^Question \d+/\d+:\s*", "", question)
        detail = "\n".join(above[:q] if q is not None else above[:-1])
        permission = "permission" in detail.lower() or question.lower().startswith(("run this", "allow", "do you"))
        ask = {"question": question, "detail": detail[-1500:], "options": options, "permission": permission}
    if signing:  # sign-in or first-start onboarding: Chat view switches to the terminal
        ask = {**(ask or {"question": t("backend.chat.signIn", agent="Antigravity"), "detail": "", "options": [],
                          "permission": False, "menu": True}), "signIn": True}
    draft = ""
    if up and not ask:
        top, bottom = where
        rows = lines[top + 1:bottom]
        draft = "\n".join([re.sub(r"^\s*>\s?", "", rows[0])] + [r[2:] for r in rows[1:]]).strip()
    out = {"busy": busy and not ask, "background": False, "mode": mode, "ask": ask, "ready": up or bool(ask),
           "box": up and not ask, "draft": draft}
    if warn := chat_view.limit_warning(lines):
        out["warning"] = warn
    return out


def screen(ssh: SshMaster, session: str, node: str = "") -> dict:
    res = chat_view.read_screen(ssh, session, node)
    if res.returncode != 0 and not res.stdout:
        return {"gone": True, "busy": False, "background": False, "mode": "ask", "ask": None, "ready": False,
                "box": False, "draft": ""}
    got = parse_screen(res.stdout)
    if not got["ready"]:
        got["shape"] = chat_view.shape(res.stdout)
    return got


def send_command(session: str, text: str, draft: str = "", node: str = "") -> str:
    """Your message into agy as one paste, then Enter; what sat in its input box is emptied first (its box takes the
    same keys as Claude's: start or end of a line, cut, join)."""
    return chat_view.send_command(session, text, draft, node)


def clear_command(session: str, draft: str, node: str = "") -> str:
    """Empty agy's input box without sending (its box takes Claude's keys)."""
    return chat_view.clear_command(session, draft, node)


def key_command(session: str, key: str, node: str = "") -> str:
    """An answer's number (agy picks it at once), move:+N, escape (stop agy, or skip a question), enter, or mode."""
    return chat_view.key_command(session, key, node)


WHERE = r'''
import glob, json, os, re, sys
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)
tag = sys.argv[1]
home = os.path.expanduser("~")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
cid = ""
log = os.path.join(home, ".hpc-hub", "agy", tag + ".log")
try:
    size = os.path.getsize(log)
    with open(log, "rb") as f:
        f.seek(max(0, size - 4000000))
        text = f.read().decode("utf-8", "replace")
    found = re.findall(r"Streaming conversation (" + UUID + ")", text) or \
        re.findall(r"Created conversation (" + UUID + ")", text)
    cid = found[-1] if found else ""
except OSError:  # quiet: no log yet: fall back to conversations/<tag>*.db
    pass
if not cid:
    conv = os.path.realpath(os.path.join(home, ".gemini", "antigravity-cli", "conversations"))
    dbs = [p for p in glob.glob(os.path.join(conv, tag + "*.db")) if re.match(UUID + r"\.db$", os.path.basename(p))]
    dbs = [p for _, p in aged(dbs)]
    cid = os.path.basename(dbs[-1])[:-3] if dbs else ""
folder = ""
if cid:
    try:
        lc = json.load(open(os.path.join(home, ".gemini", "antigravity-cli", "cache", "last_conversations.json")))
        if isinstance(lc, dict):
            for k, v in lc.items():
                if v == cid or (isinstance(v, dict) and v.get("id") == cid):
                    folder = k
                    break
    except (OSError, ValueError):  # quiet: optional folder lookup; workspace.json has tab folder too
        pass
print(json.dumps({"chat_id": cid, "folder": folder}))
'''


def where(ssh: SshMaster, session: str) -> dict:
    """An Antigravity tab's conversation, also after its job ended: {chat_id, folder} for agy --conversation."""
    tag = tag_of(session)
    if not tag:
        raise ValueError(t("backend.chat.notFound"))
    res = ssh.run(f"python3 -I -c {shlex.quote(WHERE)} {shlex.quote(tag)}", timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.notFound"))
    if not data.get("chat_id"):
        raise chat_view.NotSaved(t("backend.chat.neverSaved"))
    return {"chat_id": data["chat_id"], "folder": data.get("folder") or ""}


EFFORT_SUFFIX = re.compile(r"^(.+)-(none|low|medium|high|xhigh|max)$")
LABEL_EFFORT = re.compile(r"^(.+?)\s*\((None|Low|Medium|High|XHigh|Max)\)$", re.I)

DEFAULT_MODELS = [
    {"slug": "gemini-4-neon", "name": "Gemini 4 Neon", "default": "high",
     "efforts": [{"value": e, "slug": f"gemini-4-neon-{e}"} for e in ("low", "medium", "high", "xhigh")]},
    {"slug": "gemini-4-carbon", "name": "Gemini 4 Carbon", "default": "high",
     "efforts": [{"value": e, "slug": f"gemini-4-carbon-{e}"} for e in ("low", "medium", "high")]},
    {"slug": "gemini-4-hydrogen", "name": "Gemini 4 Hydrogen", "default": "high",
     "efforts": [{"value": e, "slug": f"gemini-4-hydrogen-{e}"} for e in ("low", "medium", "high", "xhigh")]},
    {"slug": "claude-opus-5-5", "name": "Claude Opus 5.5", "default": "high",
     "efforts": [{"value": e, "slug": f"claude-opus-5-5-{e}"} for e in ("low", "medium", "high")]},
    {"slug": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5", "default": "high",
     "efforts": [{"value": e, "slug": f"claude-sonnet-5-5-{e}"} for e in ("low", "medium", "high")]},
]


def parse_models(text: str) -> list[dict]:
    """Parse `agy models` output (`slug\\tDisplay Name`) into grouped models with effort variants."""
    groups: dict[str, dict] = {}
    order: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or "\t" not in line:
            continue
        slug, label = [p.strip() for p in line.split("\t", 1)]
        if not slug or not re.fullmatch(r"[\w.:-]+", slug):
            continue
        m_slug = EFFORT_SUFFIX.match(slug)
        m_lbl = LABEL_EFFORT.match(label)
        if m_slug:
            base, effort = m_slug.group(1), m_slug.group(2).lower()
            name = m_lbl.group(1).strip() if m_lbl else label
            if base not in groups:
                groups[base] = {"slug": base, "name": name, "default": effort, "efforts": []}
                order.append(base)
            if not any(e["value"] == effort for e in groups[base]["efforts"]):
                groups[base]["efforts"].append({"value": effort, "slug": slug})
        else:
            if slug not in groups:
                groups[slug] = {"slug": slug, "name": label or slug, "default": "", "efforts": []}
                order.append(slug)
    rank = {"none": 0, "low": 1, "medium": 2, "high": 3, "xhigh": 4, "max": 5}
    for g in groups.values():
        g["efforts"].sort(key=lambda e: rank.get(e["value"], 99))
    return [groups[k] for k in order]


def models(ssh: SshMaster) -> list[dict]:
    """Antigravity's available models from `agy models` on the cluster, falling back to built-in defaults."""
    res = ssh.read('export PATH="$HOME/.local/bin:$PATH"; agy models 2>/dev/null', timeout=20)
    parsed = parse_models(res.stdout or "") if res.returncode == 0 else []
    return parsed or DEFAULT_MODELS
