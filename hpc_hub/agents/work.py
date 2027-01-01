"""Installing, updating and signing in to a tool without a terminal tab: the maker's own command runs in a tmux session
of the app's on the login node, which the list of sessions leaves out, and the app reads how far it is from there
(api/methods/work.py). The command has a real terminal, so a sign-in that waits for a code works as it does in one."""

import base64
import re
import shlex
from urllib.parse import urlsplit

from ..terminals.tmux import HIDDEN
from . import catalog, research

SESSION = HIDDEN  # + the tool: one at a time for each (tmux.parse leaves them out)
MARK = "@@hpchub-work "  # then: run, login, done or fail
LONGEST = 1800  # seconds the whole may take, the wait for you to sign in included
AFTER = LONGEST  # seconds the ended session stays, for the app to read how it ended (a laptop may sleep meanwhile)
TOOLS = ("lean", "uv", *catalog.INSTALL)
KINDS = ("install", "update", "signin", "signout")
NO_LOGIN = ("lean", "uv")
# where each sign-in page may be: what a cluster prints is only opened in your browser when it is one of these
PAGES = {"claude": ("claude.ai", "claude.com", "anthropic.com"), "codex": ("openai.com", "chatgpt.com"),
         "agy": ("accounts.google.com", "antigravity.google"), "cursor": ("cursor.com", "x.ai", "grok.com")}
PATH_LINE = 'export PATH="$HOME/.local/bin:$PATH"  # added by HPC Hub for its agents'

_URL = re.compile(r"https://[\w.~:/?#\[\]!$&'()*+,;=%-]+")  # no @ and no backslash: a browser reads those another way
_CODE = re.compile(r"(?<![\w-])[A-Z0-9]{4}-[A-Z0-9]{4,5}(?![\w-])")
_PASTE = re.compile(r"paste (?:the |your )?(?:authorization )?code", re.I)
# what curl, git and node say when the cluster has no way to the internet
_OFFLINE = re.compile(r"Could(?:n't| not) (?:connect to server|resolve host)|Failed to connect to|"
                      r"Network is unreachable|Temporary failure in name resolution|Connection timed out|"
                      r"\bE(?:NOTFOUND|CONNREFUSED|NETUNREACH|AI_AGAIN)\b", re.I)
_MENU = re.compile(r"(?:choose|select|pick) .*(?:sign.?in|log.?in)", re.I)
_MENU_END = re.compile("↑.*↓")  # the line under a menu: "Select ↑/↓ | Continue Enter | Cancel Esc"
_ARROW = re.compile(r"^[▶►❯›>]\s*")
MENU_MAX = 9
_LONG = re.compile(r"[\w#%+/=.~-]{40,}")  # a code, a token or a link's end: never shown


def command_of(tool: str, command: str = "") -> str:
    """The program a shell looks for: your own command from the settings, else the maker's."""
    if tool in research.INSTALLERS:
        return research.INSTALLERS[tool][2]
    return shlex.split(command)[0] if command.strip() else research.agent_bin(tool)


def _word(path: str) -> str:
    """One word for the shell; your home's ~ is still your home."""
    return '"$HOME"/' + shlex.quote(path[2:]) if path.startswith("~/") else shlex.quote(path)


def login(tool: str, command: str = "") -> str:
    """The maker's sign-in line, with the program your settings name."""
    if not command.strip():
        return catalog.LOGIN[tool]
    first = command_of(tool, command)
    if tool == "cursor":
        return catalog.grok_or_cursor(shlex.quote(first), f"{_word(first)} login --device-auth",
                                      f"NO_OPEN_BROWSER=1 {_word(first)} login")
    return f"{_word(first)} {catalog.LOGIN[tool].split(' ', 1)[1]}"


def how(tool: str, kind: str) -> str:
    """The shell line that installs or updates it, the maker's own."""
    if kind == "update":
        return "uv self update" if tool == "uv" else research.update_line(tool)
    return research.INSTALLERS[tool][1] if tool in research.INSTALLERS else catalog.INSTALL[tool]


def script(tool: str, kind: str, command: str = "") -> str:
    """What the session runs. An install goes on to the sign-in, unless you are signed in already."""
    if kind == "install":
        command = ""  # the maker's own program is what it puts there
    exe = _word(command_of(tool, command))
    say = f"hh() {{ printf '\\n{MARK}%s\\n' \"$1\"; }}"
    end = f"sleep {AFTER}; exit"
    lines = ["hh_path=$PATH", research.PRELUDE, "set -o pipefail", say,
             f"( sleep {LONGEST}; kill $$ ) >/dev/null 2>&1 &", "hh run"]
    if kind in ("install", "update"):
        lines.append(f"if ! {{ {how(tool, kind)}; }}; then hh fail; {end}; fi")
    if kind == "install" and tool != "lean":  # elan sets up its own PATH
        lines.append(f"PATH=\"$hh_path\" bash -ic {shlex.quote('type -t ' + exe)} >/dev/null 2>&1 </dev/null || "
                     f"printf '\\n%s\\n' {shlex.quote(PATH_LINE)} >> ~/.bashrc")
    if kind in ("install", "signin") and tool not in NO_LOGIN:
        if kind == "install":
            signed = " || ".join(f"[ -s {research.sh(p)} ]" for p in research.LAYOUTS[tool].signin)
            if tool == "cursor":  # moved to Grok Build, that sign-in is not the one it uses (research.summary)
                signed = f"{{ {signed}; }} && ! {{ {catalog.is_grok(exe)}; }}"
            lines.append(f"if {signed}; then hh done; {end}; fi")
        # a program only ~/.bashrc knows the place of
        lines.append(f"command -v {exe} >/dev/null 2>&1 || {{ p=$(bash -ic {shlex.quote('type -P ' + exe)} 2>/dev/null "
                     "</dev/null | tail -n 1); [ -z \"$p\" ] || PATH=\"$PATH:${p%/*}\"; }")
        lines += ["export BROWSER=true", "hh login", f"if ! {{ {login(tool, command)}; }}; then hh fail; {end}; fi"]
    return "\n".join([*lines, "hh done", f"sleep {AFTER}"]) + "\n"


def start_line(tool: str, kind: str, command: str = "") -> str:
    """Wide, so a sign-in's long link stays in one row. One that still ran for this tool ends first."""
    name = SESSION + tool
    # one line without quotes: tmux gives it to your login shell, and csh takes no line ends inside quotes
    packed = base64.b64encode(script(tool, kind, command).encode()).decode()
    run = f"exec bash -c 'eval \"$(printf %s {packed} | base64 -d)\"'"
    return (f"tmux kill-session -t {shlex.quote('=' + name)} 2>/dev/null; "
            f"tmux new-session -d -x 2000 -y 50 -s {shlex.quote(name)} "
            f"{shlex.quote(run)}")


def read_line(tool: str) -> str:
    return f"tmux capture-pane -p -J -S - -t {shlex.quote('=' + SESSION + tool + ':')}"


def end_line(tool: str) -> str:
    return f"tmux kill-session -t {shlex.quote('=' + SESSION + tool)} 2>/dev/null || :"


def page(tool: str, text: str) -> str:
    """The sign-in page's address, when it is one of the maker's own."""
    for url in _URL.findall(text):
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:  # quiet: "https://[docs]" is no address at all
            continue
        if any(host == h or host.endswith("." + h) for h in PAGES.get(tool, ())):
            return url
    return ""


def shown(text: str) -> list[str]:
    """The last lines of what it said, without codes, tokens and long links."""
    rows, asked = [], False
    for x in text.splitlines():
        if not x.strip():
            continue
        if ask := _PASTE.search(x):  # what you typed stands after the question, or alone under it
            x = x[:ask.end()] + "…"
        elif asked and " " not in x.strip():
            x = "…"
        asked = bool(ask)
        rows.append(x)
    lines = [_CODE.sub("…", _LONG.sub("…", research.clean(x.strip()))) for x in rows]
    return [x[:300] for x in lines if not x.startswith(MARK.strip())][-40:]


def menu(text: str) -> tuple[list[str], int]:
    """The ways to sign in that the program asks you to pick from (Grok Build, 2026-12: "Choose a sign-in method"), and
    which one its arrow is on; [] when it asks for none. Only a menu at the very end of what it said still waits."""
    rows = [x.strip() for x in text.splitlines() if x.strip()]
    if not rows or not _MENU_END.search(rows[-1]):
        return [], 0
    for i in range(len(rows) - 2, max(len(rows) - MENU_MAX - 3, -1), -1):
        if _MENU.search(rows[i]):
            picks = rows[i + 1:-1]
            at = [n for n, x in enumerate(picks) if _ARROW.match(x)]
            names = [_ARROW.sub("", x)[:80] for x in picks]
            return (names, at[0]) if len(at) == 1 and len(names) > 1 and len(set(names)) == len(names) else ([], 0)
    return [], 0


def pick_line(tool: str, moves: int) -> str:
    """The keys that go from the arrow to your pick, a moment apart, then Enter."""
    target = shlex.quote("=" + SESSION + tool + ":")
    keys = ["Down" if moves > 0 else "Up"] * abs(moves) + ["Enter"]
    return " && sleep 0.15 && ".join(f"tmux send-keys -t {target} {k}" for k in keys)


def offline(lines: list[str]) -> bool:
    """Whether what it said last is that the internet can't be reached from there."""
    return any(_OFFLINE.search(x) for x in lines[-10:])


def read(tool: str, text: str) -> dict:
    """How far it is, from what the session shows: step (run, signin, done, fail), lines, url, code, paste."""
    at, step, rows = 0, "run", text.splitlines()
    for i, row in enumerate(rows):
        if row.startswith(MARK):
            at, step = i, row[len(MARK):].strip()
    got = {"step": step if step in ("done", "fail") else "run", "lines": shown(text), "url": "", "code": "",
           "paste": False, "choices": []}
    if step != "login":
        return got
    said = "\n".join(rows[at + 1:])
    if choices := menu(said)[0]:
        return {**got, "lines": [], "choices": choices}
    url = page(tool, said)
    if not url:
        return got
    code = _CODE.search(_URL.sub("", said))
    # its words hold the link and what you type: none of them is shown
    return {**got, "step": "signin", "lines": [], "url": url, "code": code.group(0) if code else "",
            "paste": bool(_PASTE.search(said))}
