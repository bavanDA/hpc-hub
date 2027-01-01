"""Installing, updating and signing in to a tool without a terminal tab: the maker's own command runs in a tmux session
of the app's on the login node, which the list of sessions leaves out, and the app reads how far it is from there
(api/methods/work.py). The command has a real terminal, so a sign-in that waits for a code works as it does in one."""

import re
import shlex
from urllib.parse import urlsplit

from ..terminals.tmux import HIDDEN
from . import catalog, research

SESSION = HIDDEN  # + the tool: one at a time for each (tmux.parse leaves them out)
MARK = "@@hpchub-work "  # then: run, login, done or fail
LONGEST = 1800  # seconds the whole may take, the wait for you to sign in included
AFTER = 120  # seconds the ended session stays, for the app to read how it ended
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
_LONG = re.compile(r"[\w#%+/=.~-]{40,}")  # a code, a token or a link's end: never shown


def command_of(tool: str, command: str = "") -> str:
    """The program a shell looks for: your own command from the settings, else the maker's."""
    if tool in research.INSTALLERS:
        return research.INSTALLERS[tool][2]
    return shlex.split(command)[0] if command.strip() else research.agent_bin(tool)


def how(tool: str, kind: str) -> str:
    """The shell line that installs or updates it, the maker's own."""
    if kind == "update":
        return "uv self update" if tool == "uv" else research.update_line(tool)
    return research.INSTALLERS[tool][1] if tool in research.INSTALLERS else catalog.INSTALL[tool]


def script(tool: str, kind: str, command: str = "") -> str:
    """What the session runs. An install goes on to the sign-in, unless you are signed in already."""
    exe = shlex.quote(command_of(tool, command))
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
            lines.append(f"if {signed}; then hh done; {end}; fi")
        # a program only ~/.bashrc knows the place of
        lines.append(f"command -v {exe} >/dev/null 2>&1 || {{ p=$(bash -ic {shlex.quote('type -P ' + exe)} 2>/dev/null "
                     "</dev/null | tail -n 1); [ -z \"$p\" ] || PATH=\"$PATH:${p%/*}\"; }")
        lines += ["export BROWSER=true", "hh login", f"if ! {{ {catalog.LOGIN[tool]}; }}; then hh fail; {end}; fi"]
    return "\n".join([*lines, "hh done", f"sleep {AFTER}"]) + "\n"


def start_line(tool: str, kind: str, command: str = "") -> str:
    """Wide, so a sign-in's long link stays in one row. One that still ran for this tool ends first."""
    name = SESSION + tool
    return (f"tmux kill-session -t {shlex.quote('=' + name)} 2>/dev/null; "
            f"tmux new-session -d -x 2000 -y 50 -s {shlex.quote(name)} "
            f"{shlex.quote('bash -c ' + shlex.quote(script(tool, kind, command)))}")


def read_line(tool: str) -> str:
    return f"tmux capture-pane -p -J -S - -t {shlex.quote('=' + SESSION + tool + ':')}"


def end_line(tool: str) -> str:
    return f"tmux kill-session -t {shlex.quote('=' + SESSION + tool)} 2>/dev/null || :"


def page(tool: str, text: str) -> str:
    """The sign-in page's address, when it is one of the maker's own."""
    for url in _URL.findall(text):
        host = (urlsplit(url).hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in PAGES.get(tool, ())):
            return url
    return ""


def shown(text: str) -> list[str]:
    """The last lines of what it said, without codes, tokens and long links."""
    lines = [_LONG.sub("…", research.clean(x.strip())) for x in text.splitlines() if x.strip()]
    return [x[:300] for x in lines if not x.startswith(MARK.strip())][-40:]


def read(tool: str, text: str) -> dict:
    """How far it is, from what the session shows: step (run, signin, done, fail), lines, url, code, paste."""
    at, step, rows = 0, "run", text.splitlines()
    for i, row in enumerate(rows):
        if row.startswith(MARK):
            at, step = i, row[len(MARK):].strip()
    got = {"step": step if step in ("done", "fail") else "run", "lines": shown(text), "url": "", "code": "",
           "paste": False}
    if step != "login":
        return got
    said = "\n".join(rows[at + 1:])
    url = page(tool, said)
    if not url:
        return got
    code = _CODE.search(_URL.sub("", said))
    # its words hold the link and what you type: none of them is shown
    return {**got, "step": "signin", "lines": [], "url": url, "code": code.group(0) if code else "",
            "paste": bool(_PASTE.search(said))}
