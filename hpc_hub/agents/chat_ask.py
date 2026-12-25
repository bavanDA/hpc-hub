"""A question on an agent's screen, tied to the answer you give it, and shown whole.

What is asked: the rows of the question as the pane draws them (ask["rows"]) make its id, which the view sends back
with your answer; chat.key takes an answer only for that question, and the keys go in while those rows show (guarded).

What you approve: Claude draws only the end of a long command, edit or plan, with "↑ 27 more lines" under its choices
(ask["cut"]). The whole of it is in Claude's own file, as the tool call that waits; it is shown only when what the
pane shows is the end of it. Otherwise the view says that lines are missing, and approving waits until you looked."""

import base64
import difflib
import hashlib
import json
import re
import shlex
import subprocess
import time
import unicodedata

from ..core.ssh import SshMaster
from ..core.text import t
from ..terminals import tmux
from . import chat_follow, chat_live

MARK = re.compile(r"^([\s│|]*)[❯›→▶>](?=\s)")  # the picked choice: where it is says nothing about what is asked
CHANGED = "hpchub: the screen shows something else"  # what guarded() says when the rows are gone
OLD = "hpchub: this tmux is too old"  # and when the tmux there can't look and type in one go
LOOK_EVERY = 10.0  # seconds the text found for a cut question is kept (an answer always looks again)
CALLS_TAIL = 8_000_000  # bytes of Claude's file read back for the call that waits
WHOLE_MAX = 200_000  # characters shown at most; a longer one is said to be cut
LOOK_AGAIN = 1.0  # and one whose text isn't found, at first: Claude may write the call down just after it asks
# what a question holds for this module only
OURS = ("rows", "pane", "call", "body", "under", "planFile", "marked", "width")


def rows_of(lines: list[str]) -> str:
    """Rows of the pane as guarded() compares them: no spaces at their ends, no empty ones. Claude draws a no-break
    space after its prompt: a space like any other here."""
    return "\n".join(r for r in (ln.replace("\u00a0", " ").rstrip(" \t") for ln in lines) if r)


WRITE_IN = re.compile(r"^(type something\b|other$|tell claude what to change)", re.I)


def unwritten(label: str) -> bool:
    """Does a choice you write words for still show its own, not yours?"""
    return bool(WRITE_IN.match(label))


CHECK = re.compile(r"(\d\.\s+)\[[ ✔✓x]\]")


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", "surrogatepass")).hexdigest()[:20]


def ask_id(ask: dict) -> str:
    """Which question this is: its rows, whichever choice is marked; for a cut one, after a dash, the call it is
    about with its whole text, or else all calls that wait. Where several may be picked, what is picked comes after a
    dot: "3f…9c-7a…01.101"."""
    rows = ask.get("rows")
    if rows is None:
        rows = json.dumps([ask.get("question"), ask.get("detail"), [o.get("label") for o in ask.get("options") or []]])
    said = "\n".join(CHECK.sub(r"\1[ ]", MARK.sub(lambda m: m.group(1) + " ", r)) for r in rows.split("\n"))
    picked = "".join(str(int(o["checked"])) for o in ask.get("options") or [] if "checked" in o)
    call = f"-{_hash(ask['call'])}" if ask.get("call") else ""
    return _hash(said) + call + (f".{picked}" if picked else "")


def choice(ask: dict, key: str) -> int:
    """Which choice has this key, -1 when none has. "pick:2" is the second one wherever the mark is by now: move:+1, the
    way there from the mark, is another choice once the mark has moved."""
    options = ask.get("options") or []
    if m := re.fullmatch(r"pick:(\d{1,2})", key):
        n = int(m.group(1)) - 1
        return n if 0 <= n < len(options) and options[n]["key"].startswith("move:") else -1
    return next((n for n, o in enumerate(options) if o["key"] == key), -1)


def asked(ask: dict) -> str:
    """What stands in the question's rows, whichever choice is marked, whatever is picked, and however it wraps: your
    own words wrap in another way once the mark is on them."""
    rows = ask.get("rows")
    if rows is None:
        rows = json.dumps([ask.get("question"), ask.get("detail"), [o.get("label") for o in ask.get("options") or []]])
    rows = "\n".join(MARK.sub(lambda m: m.group(1) + " ", r) for r in rows.split("\n"))
    return "".join(CHECK.sub(r"\1[ ]", rows).split())


def alike(ask: dict, other: dict) -> bool:
    """Are these the same question, with the same picks, as ask_id tells it, or but for how your own words wrap?"""
    if ask_id(ask) == ask_id(other):
        return True

    def rest(q: dict) -> tuple:
        return asked(q), [o.get("checked") for o in q["options"]], q.get("call")

    return all(any(o.get("type") for o in q.get("options") or []) for q in (ask, other)) and rest(ask) == rest(other)


def same(ask: dict, given: str, key: str) -> bool:
    """Is ask the question the answer was given to? A box may be checked while others are on their way; sending
    what is picked (Submit) only as it was seen."""
    mine = ask_id(ask)
    n = choice(ask, key)
    if n >= 0 and "checked" in ask["options"][n]:
        return mine.partition(".")[0] == given.partition(".")[0]
    if not approves(ask, key):  # a No to these rows, also when the call behind them can't be read just now
        return re.split(r"[-.]", mine)[0] == re.split(r"[-.]", given)[0]
    return mine == given


ARABIC = re.compile("[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufefc]")
BLANK = "\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0"  # letters and marks that draw nothing


def marked(text: str) -> str:
    """The text with characters that draw nothing written out, as "<U+202E>"."""
    if text.isascii() and text.isprintable():
        return text
    out = []
    for i, c in enumerate(text):
        kind = unicodedata.category(c)
        hidden = (kind in ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn") and c not in "\n\t" or c in BLANK
                  or kind == "Zs" and c not in " \u00a0" or "\ufe00" <= c <= "\ufe0e" or c >= "\U000e0100")
        if c == "\u200c" and ARABIC.match(text[i - 1:i] or " ") and ARABIC.match(text[i + 1:i + 2] or " "):
            hidden = False  # inside a Persian word
        out.append(f"<U+{ord(c):04X}>" if hidden else c)
    return "".join(out)


def typed(text: str) -> str:
    """Your words, without control characters."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")


def for_view(screen: dict) -> dict:
    """The screen as the app gets it: the question with its id, without the rows it was read from. A choice reached with
    the arrows is named by its place (choice)."""
    out = {k: v for k, v in screen.items() if k != "at"}
    if ask := out.get("ask"):
        out["ask"] = {**{k: v for k, v in ask.items() if k not in OURS}, "id": ask_id(ask),
                      "question": marked(ask["question"]), "detail": marked(ask.get("detail") or ""),
                      "options": [{**o, "label": marked(o["label"])} for o in ask.get("options") or []]}
        if ask.get("cut"):  # a Yes to what isn't all here: the view asks you to look first
            out["ask"]["options"] = [{**o, "look": True} if approves(ask, o["key"]) else o
                                     for o in out["ask"]["options"]]
        out["ask"]["options"] = [{**o, "key": f"pick:{n}"} if o["key"].startswith("move:") else o
                                 for n, o in enumerate(out["ask"]["options"], 1)]
    return out


COUNT = re.compile(r"[+\d] ?(?:more )?(?:lines|rows)\b")


def trimmed(detail: str) -> bool:
    """Does the agent itself say it left some of this out ("… +12 lines", a row that ends in "…")?"""
    if re.search(r"…[ \t]*$|… ?\+\d+", detail, re.M):
        return True
    # a row's first count is enough: what doesn't follow it doesn't follow a later one either
    counts = [(row, m.end()) for row in detail.split("\n") if (m := COUNT.search(row))]
    return any(re.search("…|expand|hidden", row[end:]) for row, end in counts)


def approves(ask: dict, key: str) -> bool:
    """Does this key say yes to something, or could it? Not a No, nor a choice you write words for."""
    n = choice(ask, key)
    o = ask["options"][n] if n >= 0 else None
    return not (o and (o.get("type") or re.match(r"(no|cancel|skip|reject)\b", o["label"], re.I)))


def answers(session: str, ask: dict, line: str, node: str = "", choice: bool = False, first: bool = False) -> str:
    """line (keys that answer ask) run only while the pane ends in the very rows ask was read from: its menu is still
    the lowest one, with the same words at each number. choice, first: as guarded's."""
    return guarded(session, ask.get("pane") or ask.get("rows", ""), line, node, last=True, choice=choice,
                   first=first)


def guarded(session: str, rows: str, line: str, node: str = "", last: bool = False, below: bool = True,
            sign: bool = False, choice: bool = False, first: bool = False,
            at_once: tuple[str, str, str] | None = None) -> str:
    """line (keys for the session, without its node) run only while rows still show in the pane (last: as its last
    ones; below: False when a row under them that starts at the pane's edge isn't the agent's) and the agent itself is
    in front there (chat_live): the rows are looked at last, right before the keys. sign: where only a program that
    runs Claude is in front, Claude first shows that it is there itself (chat_live.signed); choice: the same where it
    asks something (chat_live.moved; first: its first choice is the marked one). at_once: a message (tmux.text_at_once)
    in line's place: it lies ready in tmux before the looks, and tmux types it in one go only if, at that very moment,
    the pane still has the same program in front and its cursor in the same column."""
    if not rows:
        raise ValueError("no rows to look for: nothing may be pressed")
    target = shlex.quote(session + ":")
    want = base64.b64encode(rows.encode()).decode()
    # in a shell of its own: "exit" there never ends the shell kept open on the cluster
    left = "" if below else ("; rest=$(printf %s \"${now##*\"$want\"}\" | sed 1d | grep -c '^[^ ]'); "
                             f"[ \"$rest\" = 0 ] || {{ echo '{CHANGED}' >&2; exit 97; }}")
    check = (f"( want=$(printf %s {want} | base64 -d); "
             f"now=$(tmux capture-pane -p -t {target} 2>/dev/null | sed 's/\u00a0/ /g; s/[ \t]*$//' | grep -v '^$'); "
             f"case \"$now\" in *\"$want\"{'' if last else '*'}) ;; *) echo '{CHANGED}' >&2; exit 97;; esac"
             f"{left} )")
    proof = chat_live.signed(session, check) if sign else chat_live.moved(session, check, first) if choice else ""
    apart = f"{check} && {proof}" if proof else ":"
    if not at_once:
        return tmux.on(node, chat_live.only(session, f"{check} && {line}", apart=apart))
    ready, buf, commands = at_once
    look = (f"( raw=$(tmux capture-pane -p -t {target} ';' display-message -p -t {target} '#{{cursor_x}}' "
            f"2>/dev/null); "
            f"want=$(printf %s {want} | base64 -d); x=$(printf '%s\\n' \"$raw\" | tail -n 1); "
            f"now=$(printf '%s\\n' \"$raw\" | sed '$d; s/\u00a0/ /g; s/[ \\t]*$//' | grep -v '^$'); "
            f"case \"$now\" in *\"$want\"*) ;; *) echo '{CHANGED}' >&2; exit 97;; esac{left}; "
            f"same=\"#{{==:#{{cursor_x}}/#{{pane_current_command}},$x/$front}}\"; "
            f"case $front in ''|*[!A-Za-z0-9._-]*) same=\"#{{==:#{{cursor_x}},$x}}\";; esac; "
            f"said=$(tmux if-shell -F -t {target} \"$same\" "
            f"{shlex.quote(commands + ' ; display-message -p typed')} "
            f"'display-message -p moved') || exit; "
            f"case $said in *moved*) echo '{CHANGED}' >&2; exit 97;; esac )")
    front = (f"front=$(tmux display-message -p -t {target} '#{{==:a,a}} #{{pane_current_command}}'); "
             f"case $front in '1 '*) front=${{front#1 }};; *) echo '{OLD}' >&2; exit 96;; esac")
    return tmux.on(node, f"( {front}; {ready} || exit; {{ {chat_live.only(session, look, apart=apart)}; }} || "
                         f"{{ r=$?; tmux delete-buffer -b {buf} 2>/dev/null; exit $r; }} )")


class Ended(RuntimeError):
    """The agent's program has ended."""


class Unsigned(RuntimeError):
    """The agent did not show that it is there: a shell may have the terminal it ran in."""


class Unmoved(Unsigned):
    """Its choices took no arrow."""


class OldTmux(RuntimeError):
    """The tmux there knows no comparisons (before 2.4), so it can't look and type in one go."""


class CursorShown(Unsigned):
    """And it can't be asked: the terminal's cursor shows."""


def press(ssh: SshMaster, line: str) -> bool:
    """Run a guarded line; False when the screen had changed, so nothing was pressed."""
    try:
        tmux.run(ssh, line)
    except RuntimeError as e:
        if chat_live.ENDED in str(e):
            raise Ended(str(e)) from e
        if chat_live.SHOWN in str(e):
            raise CursorShown(str(e)) from e
        if chat_live.UNMOVED in str(e):
            raise Unmoved(str(e)) from e
        if OLD in str(e):
            raise OldTmux(str(e)) from e
        if chat_live.UNSIGNED in str(e):
            raise Unsigned(str(e)) from e
        if CHANGED in str(e) or chat_live.UNSURE in str(e):
            return False
        raise
    return True


# Runs on the cluster: the tool calls in a Claude tab's chat (and its helpers') that have no result yet, and the plan
# file it was told to write. argv: the tab's tag, bytes read back, characters of one call at most, the tab's tmux name.
# Prints one JSON object.
CALLS = chat_follow.NOW_IN + r'''
import sys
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
calls, plan, left = [], "", 0
mains = aged(glob.glob(os.path.join(root, "*", tag + "*.jsonl")))[-1:]
mains = [p for p in [now_in(sys.argv[4], mains[0] if mains else "")] if p]
helpers = aged(glob.glob(os.path.join(mains[0][:-6], "subagents", "*.jsonl")))[::-1] if mains else []
left += len(helpers[60:])  # left: what may wait and isn't in the answer
for n, path in enumerate(mains + helpers[:60]):
    if n > 8:  # an old helper: only its end, to see whether it waits
        tail = min(tail, 262144)
    waits, done = [], set()
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - tail))
            data = f.read(tail)
            if len(data) == tail and data.find(b"\n") not in range(most):  # it begins inside a very long line
                left += 1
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
                waits.append({"id": str(b.get("id")), "name": str(b.get("name")), "input": b["input"],
                              "helper": path != mains[0]})
            elif isinstance(b, dict) and b.get("type") == "tool_result":
                done.add(str(b.get("tool_use_id")))
    waits = [c for c in waits if c["id"] not in done]
    calls += [c for c in waits if len(json.dumps(c["input"])) <= most]
    left += sum(1 for c in waits if len(json.dumps(c["input"])) > most)
text = ""
if plan and os.path.realpath(plan).startswith(os.path.join(home, "plans") + os.sep):
    try:
        with open(plan, "rb") as f:
            text = f.read(most + 1).decode("utf-8", "replace")
    except OSError:  # quiet: no plan written yet
        pass
left += len(calls[:-40])
plan = {"path": plan, "text": text if len(text) <= most else ""}
print(json.dumps({"calls": calls[-40:], "left": left, "plan": plan}))
'''


def calls_command(tag: str, session: str = "") -> str:
    return (f"python3 -I -c {shlex.quote(CALLS)} {shlex.quote(tag)} {CALLS_TAIL} {WHOLE_MAX} "
            f"{shlex.quote(chat_follow.tab(session))}")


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


HEAD = 12  # rows of a question's box that aren't the call's text, at most (its title, a tip, what it is for, context)


def _rows(text: str, width: int) -> tuple[int, int]:
    """How many rows a text takes on the pane, at least and at most (letters may be two wide, a tab eight)."""
    lines = text.strip("\n").split("\n")
    room = max(10, width - 12)
    return len(lines), sum(1 + (2 * len(x) + 7 * x.count("\t")) // room for x in lines)


def _as_long(call: dict, ask: dict) -> bool:
    """Is the call's text as long as the rows on the pane and the "↑ 27 more lines" above them, roughly?"""
    given, width = call["input"], ask.get("width") or 80
    seen = ask["cut"] + len(ask["body"])

    def rows(k: str) -> tuple[int, int]:
        return _rows(str(given.get(k) or ""), width)
    if call["name"] == "Edit":
        (a, b), (c, d) = rows("old_string"), rows("new_string")
        least, most = max(a, c), b + d
    elif call["name"] == "ExitPlanMode":  # drawn from Markdown: no marks and fences, rows around tables and titles
        text = str(given.get("plan") or "")
        least = sum(1 for x in text.split("\n") if re.search(r"\w", x) and not x.lstrip().startswith("```"))
        most = 3 * _rows(text, width)[1]
    else:
        least, most = rows("command" if call["name"] == "Bash" else "content")
    return least <= seen <= most + HEAD


def whole(ask: dict, found: dict) -> dict:
    """A cut question with all of its text, when the call it is about is found for sure: exactly one that waits ends
    in what the pane shows, none was left out, and it is as long as the pane says. Still cut when not, its id then
    naming what waits."""
    plan = found.get("plan") or {}
    waits = [c for c in found.get("calls") or [] if isinstance(c.get("input"), dict)]
    tail = ask.get("planFile", "")
    if tail and str(plan.get("path", "")).endswith(tail) and not any(c["name"] == "ExitPlanMode" for c in waits):
        # Claude writes the plan's own call only once it is answered; its plan is in the file named under the choices
        waits.append({"id": plan["path"], "name": "ExitPlanMode", "input": {"plan": plan.get("text", "")}})
    fits = [(c, text) for c in waits if (text := _shows(c, ask.get("body") or []))]
    if len(fits) != 1 or found.get("left") or ask["cut"] > 0 and not _as_long(fits[0][0], ask):
        return {**ask, "call": json.dumps([[c["id"], c["input"]] for c in waits], sort_keys=True)}
    call, text = fits[0]
    notes = [t("backend.chat.fromHelper")] if call.get("helper") else []
    if call["input"].get("dangerouslyDisableSandbox"):
        notes.append(t("backend.chat.unsandboxed"))
    under = "\n".join(ask.get("under") or [])
    return {**ask, "detail": "\n\n".join(x for x in ("\n".join(notes), text, under) if x).strip("\n"), "cut": 0,
            "call": f"{call['id']}\n{text}"}


# tab -> when it was looked up, when next (time.monotonic), the question's rows, the question as whole as it got
_found: dict[str, tuple[float, float, str, dict]] = {}


def forget(session: str) -> None:
    """The next look at a cut question reads the agent's file again (before an answer)."""
    _found.pop(session, None)


def complete(ssh: SshMaster, session: str, tag: str, ask: dict) -> dict:
    """ask with its missing lines, from Claude's file; as it is when they can't be told for sure."""
    at, again, rows, was = _found.get(session, (0.0, 0.0, "", {}))
    if was and rows == ask["rows"] and time.monotonic() < again:
        return {**was, "marked": ask.get("marked"), "pane": ask.get("pane", "")}
    found = {}
    try:
        res = ssh.run(calls_command(tag, session), timeout=30)
        found = json.loads(res.stdout.strip().split("\n")[-1])
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):  # quiet: the question says it is cut
        pass
    got = whole(ask, found if isinstance(found, dict) else {})
    now = time.monotonic()
    wait = LOOK_EVERY
    if got["cut"]:  # each time twice as long as before
        wait = min(LOOK_EVERY, 2 * (again - at)) if was and was["cut"] and rows == ask["rows"] else LOOK_AGAIN
    _found[session] = (now, now + wait, ask["rows"], got)
    return got


def missing(ask: dict) -> str:
    return t("backend.chat.lookFirst", n=ask["cut"]) if ask["cut"] > 0 else t("backend.chat.lookFirstSome")
