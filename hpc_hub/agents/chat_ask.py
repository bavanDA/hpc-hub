"""A question on an agent's screen, tied to the answer you give it, and shown whole.

What is asked: the rows of the question as the pane draws them (ask["rows"]) make its id, which the view sends back
with your answer; chat.key refuses an answer to any other question, and the keys go in only while those rows still
show (guarded): on a slow connection the next question can come up between your press and its landing.

What you approve: Claude draws only the end of a long command, edit or plan, with "↑ 27 more lines" under its choices
(ask["cut"]). The whole of it is in Claude's own file, as the tool call that waits; it is shown only when what the
pane shows is the end of it. Otherwise the view says that lines are missing, and approving waits until you looked."""

import base64
import difflib
import hashlib
import json
import re
import shlex
import time

from ..core.ssh import SshMaster
from ..core.text import t
from ..terminals import tmux

MARK = re.compile(r"^([\s│|]*)[❯›→▶>](?=\s)")  # the picked choice: where it is says nothing about what is asked
CHANGED = "hpchub: the screen shows something else"  # what guarded() says when the rows are gone
MORE_ABOVE = re.compile(r"^\s*↑ (\d+) more lines?\s*$")
LOOK_EVERY = 10.0  # seconds the text found for a cut question is kept (an answer always looks again)
CALLS_TAIL = 8_000_000  # bytes of Claude's file read back for the call that waits
WHOLE_MAX = 200_000  # characters shown at most; a longer one is said to be cut
OURS = ("rows", "call", "body", "under", "planFile", "marked")  # what a question holds for this module only


def rows_of(lines: list[str]) -> str:
    """Rows of the pane as guarded() compares them: no spaces at their ends, no empty ones. Claude draws a no-break
    space after its prompt: a space like any other here."""
    return "\n".join(r for r in (ln.replace("\u00a0", " ").rstrip(" \t") for ln in lines) if r)


WRITE_IN = re.compile(r"^(type something\b|other$|tell claude what to change)", re.I)


def unwritten(label: str) -> bool:
    """Does a choice you write words for still show its own, not yours?"""
    return bool(WRITE_IN.match(label))


CHECK = re.compile(r"(\d\.\s+)\[[ ✔✓x]\]")


def ask_id(ask: dict) -> str:
    """Which question this is: its rows, whichever choice is marked, and the call it is about when that is known.
    Where several may be picked, what is picked comes after a dot: "3f…9c.101"."""
    rows = ask.get("rows")
    if rows is None:
        rows = json.dumps([ask.get("question"), ask.get("detail"), [o.get("label") for o in ask.get("options") or []]])
    said = "\n".join(CHECK.sub(r"\1[ ]", MARK.sub(lambda m: m.group(1) + " ", r)) for r in rows.split("\n"))
    picked = "".join(str(int(o["checked"])) for o in ask.get("options") or [] if "checked" in o)
    return hashlib.sha256(f"{ask.get('call', '')}\n{said}".encode()).hexdigest()[:20] + (f".{picked}" if picked else "")


def same(ask: dict, given: str, key: str) -> bool:
    """Is ask the question the answer was given to? A box may be checked while others are on their way; sending
    what is picked (Submit) only as it was seen."""
    mine = ask_id(ask)
    one = next((o for o in ask.get("options") or [] if o["key"] == key), {})
    if "checked" in one:
        return mine.partition(".")[0] == given.partition(".")[0]
    return mine == given


def for_view(screen: dict) -> dict:
    """The screen as the app gets it: the question with its id, without the rows it was read from."""
    out = {k: v for k, v in screen.items() if k != "at"}
    if ask := out.get("ask"):
        out["ask"] = {**{k: v for k, v in ask.items() if k not in OURS}, "id": ask_id(ask)}
        if ask.get("cut"):  # a Yes to what isn't all here: the view asks you to look first
            out["ask"]["options"] = [{**o, "look": True} if approves(ask, o["key"]) else o for o in ask["options"]]
    return out


def trimmed(detail: str) -> bool:
    """Does the agent itself say it left some of this out ("… +12 lines", a row that ends in "…")?"""
    return bool(re.search(r"…[ \t]*$|[+\d] ?(?:more )?(?:lines|rows)\b.*(?:…|expand|hidden)|… ?\+\d+", detail, re.M))


def approves(ask: dict, key: str) -> bool:
    """Does this key say yes to something, or could it? Not a No, nor a choice you write words for."""
    o = next((o for o in ask.get("options") or [] if o["key"] == key), None)
    return not (o and (o.get("type") or re.match(r"(no|cancel|skip|reject)\b", o["label"], re.I)))


def guarded(session: str, rows: str, line: str, node: str = "") -> str:
    """line (keys for the session, without its node) run only while rows still show in the pane, one right after the
    other on the cluster. rows "": always."""
    if not rows:
        return tmux.on(node, line)
    target = shlex.quote(session + ":")
    want = base64.b64encode(rows.encode()).decode()
    # in a shell of its own: "exit" there never ends the shell kept open on the cluster
    check = (f"( want=$(printf %s {want} | base64 -d); "
             f"now=$(tmux capture-pane -p -t {target} 2>/dev/null | sed 's/\u00a0/ /g; s/[ \t]*$//' | grep -v '^$'); "
             f"case \"$now\" in *\"$want\"*) ;; *) echo '{CHANGED}' >&2; exit 97;; esac ) && ")
    return tmux.on(node, check + line)


def press(ssh: SshMaster, line: str) -> bool:
    """Run a guarded line; False when the screen had changed, so nothing was pressed."""
    try:
        tmux.run(ssh, line)
    except RuntimeError as e:
        if CHANGED in str(e):
            return False
        raise
    return True


# Runs on the cluster: the tool calls in a Claude tab's chat (and its helpers') that have no result yet, and the plan
# file it was told to write. argv: the tab's tag, bytes read back, characters of one call at most. Prints one JSON
# object.
CALLS = r'''
import glob, json, os, sys
tag, tail, most = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
home = os.path.realpath(os.path.expanduser("~/.claude"))
root = os.path.join(home, "projects")
def aged(paths):
    out = []
    for p in paths:
        try:
            if os.path.realpath(p).startswith(root + os.sep):
                out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since it was listed
            pass
    return [p for _, p in sorted(out)]
calls, plan = [], ""
mains = aged(glob.glob(os.path.join(root, "*", tag + "*.jsonl")))[-1:]
for path in mains + (aged(glob.glob(os.path.join(mains[0][:-6], "subagents", "*.jsonl")))[-8:] if mains else []):
    waits, done = [], set()
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - tail))
            data = f.read(tail)
    except OSError:  # quiet: gone since it was listed
        continue
    for raw in data.split(b"\n"):
        if b"tool_use" not in raw and b"plan_mode" not in raw and b"call-started" not in raw:
            continue
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:  # quiet: a line still being written, or one this read began in the middle of
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") == "call-started":  # it was allowed already, and runs
            done.add(str(d.get("toolUseId")))
        att = d.get("attachment")
        if isinstance(att, dict) and isinstance(att.get("planFilePath"), str) and path == mains[0]:
            plan = att["planFilePath"]
        msg = d.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("input"), dict):
                waits.append({"id": str(b.get("id")), "name": str(b.get("name")), "input": b["input"]})
            elif isinstance(b, dict) and b.get("type") == "tool_result":
                done.add(str(b.get("tool_use_id")))
    calls += [c for c in waits if c["id"] not in done and len(json.dumps(c["input"])) <= most]
text = ""
if plan and os.path.realpath(plan).startswith(os.path.join(home, "plans") + os.sep):
    try:
        with open(plan, "rb") as f:
            text = f.read(most + 1).decode("utf-8", "replace")
    except OSError:  # quiet: no plan written yet
        pass
print(json.dumps({"calls": calls[-40:], "plan": {"path": plan, "text": text if len(text) <= most else ""}}))
'''


def calls_command(tag: str) -> str:
    return f"python3 -I -c {shlex.quote(CALLS)} {shlex.quote(tag)} {CALLS_TAIL} {WHOLE_MAX}"


def _bare(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _words(s: str) -> str:
    """Letters and digits only: a plan is drawn without its Markdown marks."""
    return re.sub(r"[\W_]+", "", s)


ROW_NUMBER = re.compile(r"^\s*\d+ ?")
DIFF_ROW = re.compile(r"^\s*\d+ ([-+ ])(.*)$")


def _diff(old: str, new: str) -> list[str]:
    """An edit as its removed (-) and added (+) lines, each block of changes in the order Claude draws them."""
    a, b = old.split("\n"), new.split("\n")
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            out += ["-" + x for x in a[i1:i2]] + ["+" + x for x in b[j1:j2]]
    return out


def _diff_rows(body: list[str]) -> str:
    said, sign = "", " "
    for r in body:
        m = DIFF_ROW.match(r)
        if m:
            sign = m.group(1)
            said += "" if sign == " " else sign + m.group(2)
        elif sign != " ":  # a long line going on in the next row
            said += r
    return _bare(said)


def _shows(call: dict, body: list[str]) -> str:
    """The whole text of a call, when the rows on screen are the end of it; else ""."""
    name, given = call["name"], call["input"]

    def got(k: str) -> str:
        return given[k] if isinstance(given.get(k), str) else ""
    if name == "Bash":
        seen = _bare("".join(re.sub(r"^ ?(?:│ ?)?", "", r) for r in body))
        text = "\n".join(x for x in (got("description"), got("command")) if x)
        return text if seen and _bare(got("command")).endswith(seen) else ""
    if name == "Write":
        seen = _bare("".join(ROW_NUMBER.sub("", r) for r in body))
        return f"{got('file_path')}\n\n{got('content')}" if seen and _bare(got("content")).endswith(seen) else ""
    if name == "Edit" and not given.get("replace_all"):  # all of them: the call doesn't say where they are
        change = _diff(got("old_string"), got("new_string"))
        seen = _diff_rows(body)
        return f"{got('file_path')}\n\n" + "\n".join(change) if seen and _bare("".join(change)).endswith(seen) else ""
    if name == "ExitPlanMode":
        seen = _words("".join(body))
        return got("plan") if seen and _words(got("plan")).endswith(seen) else ""
    return ""


def whole(ask: dict, found: dict) -> dict:
    """A cut question with all of its text, when the call it is about is found for sure: exactly one that waits ends
    in what the pane shows. The same question, still cut, when not."""
    body = ask.get("body") or []
    plan = found.get("plan") or {}
    waits = [c for c in found.get("calls") or [] if isinstance(c.get("input"), dict)]
    tail = ask.get("planFile", "")
    if tail and str(plan.get("path", "")).endswith(tail) and not any(c["name"] == "ExitPlanMode" for c in waits):
        # Claude writes the plan's own call only once it is answered; its plan is in the file named under the choices
        waits.append({"id": plan["path"], "name": "ExitPlanMode", "input": {"plan": plan.get("text", "")}})
    fits = [(c, text) for c in waits if (text := _shows(c, body))]
    if len(fits) != 1:
        return ask
    call, text = fits[0]
    under = "\n".join(ask.get("under") or [])
    return {**ask, "detail": f"{text}\n\n{under}".strip("\n"), "cut": 0, "call": call["id"]}


_found: dict[str, tuple[float, str, dict]] = {}  # tab -> when, the question's rows, the question whole


def forget(session: str) -> None:
    """The next look at a cut question reads the agent's file again (before an answer)."""
    _found.pop(session, None)


def complete(ssh: SshMaster, session: str, tag: str, ask: dict) -> dict:
    """ask with its missing lines, from Claude's file; as it is when they can't be told for sure."""
    at, rows, was = _found.get(session, (0.0, "", {}))
    if was and rows == ask["rows"] and time.monotonic() - at < LOOK_EVERY:
        return was
    res = ssh.run(calls_command(tag), timeout=30)
    try:
        found = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):  # quiet: no answer: the question says that its start is missing
        return ask
    got = whole(ask, found if isinstance(found, dict) else {})
    if not got.get("cut"):
        _found[session] = (time.monotonic(), ask["rows"], got)
    return got


def missing(ask: dict) -> str:
    return t("backend.chat.lookFirst", n=ask["cut"]) if ask["cut"] > 0 else t("backend.chat.lookFirstSome")
