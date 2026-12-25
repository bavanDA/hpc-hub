"""The questions the Chat view can answer, by the form their agent draws them in.

A form is the whole lower part of the pane, row by row to its end: the line at the pane's edge, the question, the
choices right under it (their numbers in order, in the column that agent uses, one of them marked) and the hints under
those. Each form here is one seen on a captured screen (tests/agents/screens). A pane that matches none has no choices:
the view then says that the agent waits, and the terminal answers it."""

import re
from dataclasses import dataclass, replace

EDGE = re.compile(r"^(?:─{20,}|▔{20,})$")
DOTS = re.compile(r"^╌{20,}$")  # Claude's, around what it wants to do
MARKED = re.compile(r"^\s*[│|]?\s*[❯›→▶>](?:\s|$)")
MORE_ABOVE = re.compile(r"^ {1,2}↑ (\d+) more lines?$")
FEEDBACK = "shift+tab to approve with this feedback"  # under the plan's choice you write words for


@dataclass
class Form:
    kind: str
    edge: int  # the row of the line it stands under; -1 for a form without one
    asked: int  # the question's first row
    first: int  # its choices' first row
    end: int  # the row after its last choice
    choices: list[dict]  # {label, checked?}
    marked: int
    go_on: str = ""  # Submit or Next, under choices of which several may be picked
    write_in: bool = False  # its last choice takes words of your own
    more: int = 0  # rows of it above the pane, as the agent says
    told: int = 0  # the row after its question, where what it says about that begins; 0: the kind tells
    numbers: bool = True  # are its choices picked by their numbers?

    def options(self, numbered: bool = True) -> list[dict]:
        """As the view gets them: key (the number, or the way there from the marked one) and label."""
        out = [{"key": str(n + 1) if numbered else f"move:{n - self.marked:+d}", **c} for n, c in
               enumerate(self.choices)]
        if self.go_on:
            out.append({"key": f"move:{len(out) - self.marked:+d}", "label": self.go_on, "done": True})
        return out


def _list(lines: list[str], at: int, lead: str, mark: str) -> Form | None:
    """The numbered choices that start in row at: lead, the mark or a space, a space, "1. " and the text. A long text
    goes on in rows that start under it, three columns right of the number or further."""
    row = re.compile(rf"^{lead}([{mark} ]) (\d)\. (\S.*)$")
    goes_on = " " * (len(lead) + 5)
    choices: list[dict] = []
    marks: list[int] = []
    go_on, i = "", at
    while i < len(lines):
        if m := row.match(lines[i]):
            if int(m.group(2)) != len(choices) + 1:
                return None
            if m.group(1) != " ":
                marks.append(len(choices))
            label = m.group(3).strip()
            box = re.match(r"^\[([ ✔✓x])\]\s*(.*)$", label)
            choices.append({"label": box.group(2).strip(), "checked": box.group(1) != " "} if box else {"label": label})
        elif choices and lines[i].startswith(goes_on) and not re.match(r"^\s*(Submit|Next)$", lines[i]):
            choices[-1]["label"] += " " + lines[i].strip()
        else:
            break
        i += 1
    several = [("checked" in c) for c in choices]
    if any(several):
        m = re.match(rf"^{lead}([{mark} ])    (Submit|Next)$", lines[i]) if i < len(lines) else None
        if not all(several) or not m:
            return None
        if m.group(1) != " ":
            marks.append(len(choices))
        go_on, i = m.group(2), i + 1
    if len(choices) < 2 or len(marks) != 1:
        return None
    # "Later      3. No": a text that holds the next number like that may, on another row, be a choice or be none
    if any(re.search(rf"(?:\s{{2,}}|[{mark}▶❯›→>]\s){n}\. ", c["label"]) for n, c in enumerate(choices, 2)):
        return None
    return Form("", -1, at, at, i, choices, marks[0], go_on)


KEY = r"(?:(?:ctrl|shift|alt|cmd|opt)\+\S+(?: [a-z])?|tab|esc|enter|space|↑/↓|←/→)"
HINT = re.compile(rf"^{KEY}(?: {KEY})*(?: twice)? to [a-z][\w' -]*$", re.I)


def _hints(rows: list[str], needs: str, plan: bool = False) -> bool:
    """Are these rows Claude's hints and nothing else ("tab to amend · esc to cancel"), with one that says needs?"""
    if not rows or any(not r.startswith(" ") or not r.strip() for r in rows):
        return False
    hints = " ".join(r.strip() for r in rows).split(" · ")
    known = [h for h in hints if HINT.match(h) or plan and re.match(r"^…?[\w -]+\.md$|^…?[\w -]+ \.md$", h)]
    return known == hints and any(h.lower() == needs for h in hints)


def hint_row(row: str) -> bool:
    """Is this row one under a question of Claude's: "Enter to confirm · Esc to cancel", or the last of its themes?"""
    hints = [" " + row.strip()]
    return _hints(hints, "esc to cancel") or _hints(hints, "enter to continue") or row.startswith("  Syntax theme: ")


def _claude_edge(lines: list[str]) -> int:
    """The lowest line Claude draws from edge to edge, as long as the others; -1 without one."""
    drawn = [i for i, ln in enumerate(lines) if EDGE.match(ln) or DOTS.match(ln)]
    return drawn[-1] if drawn and len(lines[drawn[-1]]) == max(len(lines[i]) for i in drawn) else -1


CLAUDE_MENUS = re.compile(r"^  (Switch model\?|Teach auto mode about your environment\?)$")
ASK = re.compile(r"^  Ask(?: · |  )\S")  # "  Ask · City", or a tab for each question: "  Ask  Colour ✔   Submit"


def claude(lines: list[str]) -> Form | None:
    """The question at the end of Claude's pane."""
    edge = _claude_edge(lines)
    if edge < 0:
        return _theme(lines)
    under = [i for i in range(edge + 1, len(lines)) if lines[i].strip()]
    if not under:
        return None
    top = lines[under[0]]
    if DOTS.match(lines[edge]):
        form = _permission(lines, edge) or _theme(lines)
    elif top == " Would you like to proceed?":
        form = _plan(lines, edge)
    elif ASK.match(top) or CLAUDE_MENUS.match(top):
        form = _box(lines, edge, under[0])
    else:
        form = _trust(lines, edge) or _folder(lines, edge) or _worded(lines, edge)
    if form is None or form.kind == "theme":
        return form
    form.edge = edge
    # one mark, on one of its choices
    if any(MARKED.match(lines[i]) for i in range(edge + 1, form.first)):
        return None
    return form


def _permission(lines: list[str], edge: int) -> Form | None:
    """╌╌╌, a warning now and then, "Do you want to ...?", Yes ... No, "↑ 27 more lines", hints."""
    asked = max((i for i in range(edge + 1, len(lines)) if lines[i].startswith(" Do you want to ")), default=-1)
    if asked < 0:
        return None
    first = next((i for i in range(asked, len(lines)) if lines[i].endswith("?")), len(lines)) + 1
    form = _list(lines, first, " ", "❯")
    if not form or form.go_on or not all(lines[i].startswith(" ") for i in range(asked, first)):
        return None
    if not form.choices[0]["label"].startswith("Yes") or not re.match(r"No\b", form.choices[-1]["label"]):
        return None
    form.kind, form.asked = "permission", asked
    return _ended(lines, form, "esc to cancel")


def _plan(lines: list[str], edge: int) -> Form | None:
    """╌╌╌ under the plan, an empty row, ───, "Would you like to proceed?", an empty row, the choices, hints."""
    if edge < 2 or len(lines) < edge + 4 or lines[edge - 1].strip() or not DOTS.match(lines[edge - 2]) \
            or len(lines[edge - 2]) != len(lines[edge]) or lines[edge + 2].strip():
        return None
    form = _list(lines, edge + 3, " ", "❯")
    if not form or form.go_on or not form.choices[-1]["label"].endswith(" " + FEEDBACK):
        return None
    form.choices[-1]["label"] = form.choices[-1]["label"][:-len(" " + FEEDBACK)]
    if not all(c["label"].startswith("Yes") for c in form.choices[:-1]):
        return None
    form.kind, form.asked, form.write_in = "plan", edge + 1, True
    return _ended(lines, form, "esc to cancel", plan=True)


def _ended(lines: list[str], form: Form, needs: str, plan: bool = False) -> Form | None:
    i = form.end
    if i < len(lines) and (m := MORE_ABOVE.match(lines[i])):
        form.more, i = int(m.group(1)), i + 1
    if i < len(lines) and not lines[i].strip():
        i += 1
    return form if _hints(lines[i:], needs, plan) else None


def _box(lines: list[str], edge: int, title: int) -> Form | None:
    """Claude's own question ("Ask · City"), the page that sends its answers, or a menu of Claude's: its title, an
    empty row, what it says, the choices, an empty row, hints."""
    ask = bool(ASK.match(lines[title]))
    if title != edge + 1:
        return None
    # in a narrow pane Claude leaves "↑/↓ to navigate" out while the mark is on the choice you write
    needs = "esc to cancel" if ask else "enter to confirm"
    fits = []
    for i in range(title + 1, len(lines)):
        if re.match(r"^  [❯ ] 1\. ", lines[i]) and (form := _list(lines, i, "  ", "❯")):
            if form.end < len(lines) and not lines[form.end].strip() and _hints(lines[form.end + 1:], needs):
                fits.append(form)
    if len(fits) != 1:
        return None
    form = fits[0]
    sends = [c["label"] for c in form.choices] == ["Submit answers", "Cancel"]
    form.kind, form.asked = ("send" if sends else "ask") if ask else "menu", title
    form.write_in = form.kind == "ask"  # its last choice is always the one you write
    return form if any(ln.strip() for ln in lines[title + 1:form.first]) or not ask else None


def _exact(lines: list[str], labels: list[str], at: int) -> Form | None:
    """Choices without numbers: these very ones, from row at on, one of them marked."""
    rows = lines[at:at + len(labels)]
    marks = [n for n, ln in enumerate(rows) if ln.startswith(" ❯ ")]
    said = [re.sub(r"^✔ ", "", ln[3:].strip()) for ln in rows]
    if said != labels or len(marks) != 1 or any(not ln.startswith("   ") for n, ln in enumerate(rows) if n != marks[0]):
        return None
    return Form("", -1, at, at, at + len(labels), [{"label": x} for x in labels], marks[0])


def _trust(lines: list[str], edge: int) -> Form | None:
    """"Accessing workspace:", its folder, "... Is this a project you created or one you trust? ..."."""
    forms = [_exact(lines, ["No, exit", "Yes, I trust this folder"], i)
             for i in range(max(edge, len(lines) - 6), len(lines))]
    form = next((f for f in forms if f), None)
    if not form or lines[edge + 1] != " Accessing workspace:" or lines[form.first - 1].strip() \
            or any(ln.strip() for ln in lines[form.end:form.end + 1]) \
            or not _hints(lines[form.end + 1:], "enter to confirm"):
        return None
    asked = max((i for i in range(edge + 2, form.first) if lines[i].startswith(" Quick safety check: ")), default=-1)
    said = " ".join(ln.strip() for ln in lines[asked:form.first])
    if asked < 0 or not said.startswith("Quick safety check: Is this a project you created or one you trust?"):
        return None
    form.kind, form.asked = "trust", asked
    return form


TRUST = {  # the question, and its Yes. "No, exit" is always the other choice, above it
    "Trust this folder?": "Yes, I trust this folder",
    "Trust this repository?": "Yes, I trust this repository",
    "Trust this repository and your home folder?": "Yes, I trust this repository and my home folder"}


def _folder(lines: list[str], edge: int) -> Form | None:
    """The same in Claude's words since 2.1.354, with an empty row between its parts: "Trust this folder?", the folder,
    what a Yes means ("Files here can run code without asking."), the choices, hints. In a narrow pane any part goes
    on in more rows; a word that isn't one of these, and the terminal answers it."""
    parts: list[list[int]] = [[]]
    for i in range(edge + 1, len(lines)):
        if lines[i].strip():
            parts[-1].append(i)
        else:
            parts.append([])
    if len(parts) < 5 or not all(parts) or any(not lines[i].startswith(" ") for part in parts for i in part):
        return None
    title, picks, hints = parts[0], parts[-2], parts[-1]

    def said(rows: list[int]) -> str:
        return " ".join(lines[i].strip() for i in rows)

    yes = TRUST.get(said(title))
    marks = [n for n, i in enumerate(picks) if lines[i].startswith(" ❯ ")]
    means = said([i for part in parts[2:-2] for i in part])
    if not yes or len(marks) != 1 or marks[0] > 1 or "Files here can run code without asking." not in means \
            or not _hints([lines[i] for i in hints], "enter to confirm"):
        return None
    rows = [lines[i][3:] for i in picks]
    if any(r.startswith(" ") or n not in marks and lines[picks[n]][:3].strip() for n, r in enumerate(rows)) \
            or rows[0] != "No, exit" or " ".join(rows[1:]) != yes:
        return None
    return Form("folder", edge, title[0], picks[0], picks[-1] + 1, [{"label": "No, exit"}, {"label": yes}], marks[0])


@dataclass
class Worded:
    """A question of Claude's that is known by its very words (2.1.356)."""
    lead: str  # what each of its rows begins with
    title: re.Pattern  # all of its question
    says: tuple[str, ...]  # what stands between that and the choices, in this order; the first begins it
    choices: list[str]
    hint: str
    numbered: bool = False


WORDED = [
    Worded("  ", re.compile(r"New MCP server found in this project: \S.*"),
           ("MCP servers may execute code or access system resources. All tool calls require approval.",),
           ["Use this MCP server", "Use this and all future MCP servers in this project",
            "Continue without using this MCP server"], "esc to reject"),
    Worded("  ", re.compile(r"Allow external CLAUDE\.md file imports\?"),
           ("This project's CLAUDE.md or .claude/rules imports files outside the current working directory.",
            "External imports:", "Important: Only use Claude Code with files you trust."),
           ["No, disable external imports", "Yes, allow external imports"], "esc to disable"),
    Worded(" ", re.compile(r"Adding a new directory:"),
           ("/", "Is this a directory you created or one you trust?",
            "be able to read, edit, and execute files here."),
           ["No, leave it out", "Yes, add it"], "esc to cancel"),
    Worded("  ", re.compile(r"Add directory to workspace"),  # after that Yes, or alone for a folder it knows
           ("/", "be able to read files in this directory and make edits"),
           ["Yes, for this session", "Yes, and remember this directory", "No"], "esc to cancel", numbered=True)]


def _worded(lines: list[str], edge: int) -> Form | None:
    """One of WORDED: its question, what it says, the choices, hints. Any of them goes on in more rows in a narrow pane,
    and in a low one there are no empty rows between them. Over the whole pane some stand under ▔▔▔, further in."""
    rows = [i for i in range(edge + 1, len(lines)) if lines[i].strip()]
    for q in WORDED:
        if lines[edge].startswith("▔") and all(lines[i].startswith("   ") for i in rows):
            q = replace(q, lead="   ")
        if any(not lines[i].startswith(q.lead) for i in rows):
            continue
        for at, first in enumerate(rows):
            if form := _in_words(lines, rows[at:], q):
                told = _asks(lines, rows[:at], q)
                if told:
                    form.edge, form.asked, form.told = edge, rows[0], told
                    return form
                return None
            if lines[first][len(q.lead):].startswith("❯"):
                break  # the marked choice: they don't begin under it
    return None


def _in_words(lines: list[str], rows: list[int], q: Worded) -> Form | None:
    """Are these rows its choices, all of them and one marked, and then its hints?"""
    marks, n, said = [], 0, ""
    first = rows[0]
    for at, i in enumerate(rows):
        mark, text = lines[i][len(q.lead):len(q.lead) + 2], lines[i][len(q.lead) + 2:]
        if q.numbered:
            before = "   " if said else f"{n + 1}. "
            if not text.startswith(before):
                return None
            text = text[3:]
        if text.startswith(" ") or mark not in ("  ", "❯ ") or mark == "❯ " and said:
            return None
        if mark == "❯ ":
            marks.append(n)
        said = f"{said} {text}".strip()
        if said == q.choices[n]:
            n, said = n + 1, ""
            if n == len(q.choices):
                hints = [lines[k] for k in rows[at + 1:]]
                ok = len(marks) == 1 and _hints(hints, "enter to confirm") and _hints(hints, q.hint)
                picks = [{"label": x} for x in q.choices]
                return Form("worded", -1, first, first, i + 1, picks, marks[0], numbers=q.numbered) if ok else None
        elif not q.choices[n].startswith(said + " "):
            return None
    return None


def _asks(lines: list[str], rows: list[int], q: Worded) -> int:
    """The row where what it says about its question begins, if these rows are the question and that; 0: they aren't."""
    text = [lines[i].strip() for i in rows]
    listed = False  # the files under "External imports:"; anything else that far in may be one more choice
    for i, words in zip(rows, text, strict=True):
        listed = words == "External imports:" or listed and not words.startswith("Important:")
        if lines[i][len(q.lead)] == " " and not listed:
            return 0
    for at in range(1, len(rows)):
        says, where = " ".join(text[at:]), 0
        if q.title.fullmatch(" ".join(text[:at])) and says.startswith(q.says[0]):
            for words in q.says:
                where = says.find(words, where)
                if where < 0:
                    return 0
            return rows[at]
    return 0


THEMES = ["Auto (match terminal)", "Dark mode", "Light mode", "Dark mode (colorblind-friendly)",
          "Light mode (colorblind-friendly)", "Dark mode (ANSI colors only)", "Light mode (ANSI colors only)"]
THEME = "Choose the text style that looks best with your terminal"
THEME_SAYS = "To change this later, run /theme"


def _theme(lines: list[str]) -> Form | None:
    """Claude's first start: nothing an agent wrote is on the pane yet. A sample of the style stands under it, then the
    sample's own name or, in a newer Claude, hints. A narrow pane wraps its rows and cuts its choices ("Dark mo…")."""
    asked = max((i for i, ln in enumerate(lines) if ln.startswith(" Choose the text ")), default=-1)
    first = next((i + 1 for i in range(asked, len(lines)) if not lines[i].strip()), 0) if asked >= 0 else 0
    said = [ln.strip() for ln in lines[asked:first - 1]]
    told = next((n for n in range(1, len(said)) if " ".join(said[:n]) == THEME), 0)
    if not told or " ".join(said[told:]) != THEME_SAYS:
        return None
    rows = lines[first:first + len(THEMES)]
    whole = [ln[:5] + x if len(ln) > 20 and ln.endswith("…") and x.startswith(ln[5:-1]) else ln
             for ln, x in zip(rows, THEMES, strict=False)]
    form = _exact([*lines[:first], *whole], THEMES, first)
    under = lines[first + len(THEMES):]
    drawn = [n for n, ln in enumerate(under) if DOTS.match(ln.removeprefix(" "))]
    if not form or not under or under[0].strip() or len(drawn) != 2 or any(MARKED.match(ln) for ln in under):
        return None
    last = [ln for ln in under[drawn[1] + 1:] if ln.strip()]
    if not (len(last) == 1 and last[0].startswith("  Syntax theme: ") or _hints(last, "enter to continue")):
        return None
    form.kind, form.asked, form.told, form.edge = "theme", asked, asked + told, asked - 1
    return form


# -- Antigravity ------------------------------------------------------------------------------------------

AGY_EDGE = re.compile(r"^─{20,}$")
AGY_HINT = re.compile(r"^  ↑/↓ Navigate(?: · (?:tab Amend|ctrl\+g edit/expand command|enter Select|enter Confirm"
                      r"|esc Skip))+$")


def agy(lines: list[str]) -> Form | None:
    """The question at the end of Antigravity's pane: the choices, an empty row, its hints and its last row."""
    if len(lines) < 8 or not AGY_HINT.match(lines[-2]) or lines[-3].strip() \
            or not re.match(r"^(?:esc to cancel(?:\s{3,}\S.*)?|\s{3,}\S.*)$", lines[-1]):
        return None
    drawn = [i for i, ln in enumerate(lines) if AGY_EDGE.match(ln)]
    edge = drawn[-1] if drawn else -1
    title = lines[edge - 1] if edge > 0 and len(lines[edge]) == max(len(lines[i]) for i in drawn) else ""
    form = None
    if title == "Command":
        asked = next((i for i in range(edge + 1, len(lines)) if lines[i] == "Run this command?"), -1)
        said = [ln for ln in lines[edge + 1:asked] if ln.strip()] if asked > 0 else []
        form = _list(lines, asked + 1, "", ">") if said and said[0] == "Requesting permission for:" \
            and all(ln.startswith("   ") for ln in said[1:]) else None
        if form and not (form.choices[0]["label"].startswith("Yes") and form.choices[-1]["label"] == "No, cancel"):
            form = None
    elif title == "Question":
        asked = next((i for i in range(edge + 1, len(lines)) if lines[i].strip()), -1)
        if re.match(r"^Question \d+/\d+: \S", lines[asked]):
            starts = [i for i in range(asked + 1, len(lines)) if re.match(r"^[> ] 1\. ", lines[i])]
            fits = [f for f in (_list(lines, i, "", ">") for i in starts) if f and f.end == len(lines) - 3]
            form = fits[0] if len(fits) == 1 and not lines[fits[0].first - 1].strip() else None
    else:
        asked = next((i for i, ln in enumerate(lines) if ln == "Do you trust the contents of this project?"), -1)
        first = len(lines) - 5
        rows = [ln[:2] + ln[2:].strip() for ln in lines[first:first + 2]]
        if asked > 0 and [r[2:] for r in rows] == ["Yes, I trust this folder", "No, exit"] \
                and sorted(r[:2] for r in rows) == ["  ", "> "] \
                and "Accessing workspace:" in lines[:asked] and not lines[first - 1].strip():
            form = Form("trust", -1, asked, first, first + 2, [{"label": r[2:]} for r in rows], int(rows[1][0] == ">"))
            edge = lines.index("Accessing workspace:")
    if not form or form.go_on or form.end != len(lines) - 3 \
            or any(MARKED.match(lines[i]) for i in range(edge + 1, form.first)):
        return None
    form.kind, form.edge, form.asked = form.kind or title.lower(), edge, asked
    return form


# -- ChatGPT (Codex): its menus for the model. No screen of its other questions has been captured ---------------------

CODEX_TITLE = re.compile(r"^  Select (?:Model and Effort|Reasoning Level for \S.*)$")
CODEX_HINTS = ("  enter select · esc back", "  enter default · s session · esc back")


def codex(lines: list[str]) -> Form | None:
    if len(lines) < 4 or lines[-1] not in CODEX_HINTS:
        return None
    asked = max((i for i, ln in enumerate(lines) if CODEX_TITLE.match(ln)), default=-1)
    first = next((i for i in range(asked + 1, len(lines)) if lines[i].strip()), -1) if asked >= 0 else -1
    form = _list(lines, first, "", "›") if first > 0 else None
    if not form or form.go_on or any(ln.strip() not in ("", "↓", "↑") for ln in lines[form.end:-1]):
        return None
    form.kind, form.asked = "menu", asked
    return form


def waits(rows: list[str]) -> bool:
    """Do these rows hold a menu, in whatever form? Then nothing is typed there, and the terminal answers it."""
    return any(re.match(r"^[\s│|]*[❯›→▶>]\s*(?:\d{1,2}[.)]\s|\[\w\]\s|\S.*\([^()]+\)\s*$)", ln)
               or re.match(r"^\s{0,3}(?:Do you want to |Would you like to )", ln) for ln in rows)
