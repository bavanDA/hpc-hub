"""Research tools on a cluster: what is there (GitHub CLI, Git name and email, Lean, uv, Conda, the AI agents), and
the scripts that install gh, sign in and out, and uninstall an agent. All of it runs on the login node, in your home
folder, with no root.

Uninstall removes only what surely belongs to an agent's program, or its sign-in when you ask. Never its chats or
history: PROTECTED lists them, and every script made here refuses a path that reaches one. The layouts come from each
agent's own installer and what it left on a real cluster (2026-12-01)."""

import re
import shlex
from dataclasses import dataclass

from ..core.text import t
from . import catalog
from .newest import newer


@dataclass(frozen=True)
class Layout:
    links: tuple[tuple[str, str], ...]  # (its command in ~/.local/bin, a piece its link target always has)
    program: tuple[str, ...]  # files and folders only the program uses
    signin: tuple[str, ...]  # its sign-in
    chats: str  # where its chats are: always kept
    stays: str  # what else is kept: its words' key
    count: str  # finds its chats, one line each
    version: str  # prints its version, cheaply
    plain: str = ""  # a command in ~/.local/bin that is the program itself (no link): removed when it's a program
    home: str = ""  # with plain: a folder only that agent makes, so the program file is surely its own
    logout: str = ""  # its own sign-out ("logout": `codex logout`)
    stop: str = ""  # stops its background server ("remote-control stop")
    signin_extra: tuple[str, ...] = ()  # auxiliary auth/daemon caches cleared quietly on sign-out
    update: str = "update"  # its own update to the newest version (`claude update`): all four have one
    channel: str = ""  # prints the release channel it updates from, when it has a choice of them
    # a piece of its command's link target once its maker moved the command to another program: that program has a
    # sign-in of its own, so the old one no longer counts (Cursor's CLI became Grok Build 2.0, 2026-12)
    moved: str = ""


def _target(name: str) -> str:
    return f'"$(readlink "$HOME/.local/bin/{name}" 2>/dev/null)"'


LAYOUTS = {
    "claude": Layout(
        links=(("claude", "share/claude/versions/"),),
        program=("~/.local/share/claude", "~/.cache/claude", "~/.local/state/claude", "~/.claude/downloads"),
        signin=("~/.claude/.credentials.json",),
        chats="~/.claude/projects",
        stays="backend.research.stays.claude",
        count="find \"$HOME/.claude/projects\" -mindepth 2 -maxdepth 2 -name '*.jsonl' 2>/dev/null",
        version=f"basename {_target('claude')}",
        channel="sed -n 's/.*\"autoUpdatesChannel\"[[:space:]]*:[[:space:]]*\"\\([a-z]*\\)\".*/\\1/p' "
                "\"$HOME/.claude/settings.json\" 2>/dev/null | head -n1"),
    "codex": Layout(
        links=(("codex", "packages/standalone/"),),
        program=("~/.codex/packages",),
        signin=("~/.codex/auth.json",),
        chats="~/.codex/sessions",
        stays="backend.research.stays.codex",
        count="find \"$CODEX/sessions\" \"$CODEX/archived_sessions\" -name 'rollout-*.jsonl' 2>/dev/null",
        version="basename \"$(readlink \"$CODEX/packages/standalone/current\" 2>/dev/null)\" | cut -d- -f1",
        logout="logout", stop="remote-control stop",
        signin_extra=("~/.codex/auth.json.lock", "~/.codex/auth.lock", "~/.codex/models_cache.json",
                      "~/.codex/app-server-daemon", "~/.codex/app-server-control", "~/.config/codex/auth.json")),
    "agy": Layout(
        links=(),
        plain="agy", home="~/.gemini/antigravity-cli",
        program=("~/.gemini/antigravity-cli/bin", "~/.gemini/antigravity-cli/updater", "~/.cache/antigravity"),
        signin=("~/.gemini/antigravity-cli/antigravity-oauth-token",),
        chats="~/.gemini/antigravity-cli/conversations",
        stays="backend.research.stays.agy",
        count="find \"$HOME/.gemini/antigravity-cli/conversations\" -maxdepth 1 -name '*.db' 2>/dev/null",
        version="t 15 \"$p\" --version 2>/dev/null | head -n1",
        stop="remote-control stop"),
    "cursor": Layout(
        links=(("cursor-agent", "share/cursor-agent/versions/"), ("agent", "share/cursor-agent/versions/")),
        program=("~/.local/share/cursor-agent",),
        signin=("~/.config/cursor/auth.json",),
        chats="~/.cursor",
        stays="backend.research.stays.cursor",
        count="find \"$HOME/.cursor/projects\" -mindepth 3 -maxdepth 3 -type d -path '*/agent-transcripts/*' "
              "2>/dev/null",
        # Cursor's own copy: versions/<version>-<build>/cursor-agent. Moved to Grok Build (`cursor-agent update
        # --channel grok`, or Cursor's own background switch): ~/.grok/bin/agent-host -> agent-host-<version>-<os>-<cpu>
        version=f'v={_target("cursor-agent")}; case "$v" in (*/.grok/*) basename "$(readlink "$HOME/.grok/bin/'
                f'agent-host" 2>/dev/null)" | sed -E "s/^agent-host-([0-9.]+).*/\\1/";; (*) basename "$(dirname '
                f'"$v")" | cut -d- -f1;; esac',
        logout="logout", moved="/.grok/"),
}

# Chats and history: never removed. A path to remove may not be one of these, inside one, or hold one.
PROTECTED = ("~/.claude/projects", "~/.claude/file-history", "~/.claude/history.jsonl", "~/.claude/sessions",
             "~/.claude.json", "~/.codex/sessions", "~/.codex/archived_sessions", "~/.codex/history.jsonl",
             "~/.codex/session_index.jsonl", "~/.gemini/antigravity-cli/conversations",
             "~/.gemini/antigravity-cli/conversation_summaries.db", "~/.gemini/antigravity-cli/brain",
             "~/.gemini/antigravity-cli/history.jsonl", "~/.gemini/antigravity", "~/.cursor", "~/.hpc-hub")


def protected(path: str) -> bool:
    a = path.rstrip("/")
    return a in ("~", "") or any(a == p or a.startswith(p + "/") or p.startswith(a + "/") for p in PROTECTED)


def sh(path: str) -> str:
    """~/x for the shell, where the agent itself looks ($CODEX_HOME, $XDG_CONFIG_HOME)."""
    for start, var in (("~/.codex/", '"$CODEX"/'), ("~/.config/", '"$CONF"/'), ("~/", '"$HOME"/')):
        if path.startswith(start):
            return var + shlex.quote(path[len(start):])
    raise ValueError(t("backend.research.notInHome", path=path))


# Every script starts with these. t: timeout where the system has it (macOS has none).
PRELUDE = r"""[ -n "$HOME" ] && [ "$HOME" != / ] || { echo 'error=No home folder'; exit 3; }
export PATH="$HOME/.local/bin:$HOME/.elan/bin:$HOME/.cargo/bin:$PATH"
CODEX="${CODEX_HOME:-$HOME/.codex}"; CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
t() { if command -v timeout >/dev/null 2>&1; then timeout "$@"; else shift; "$@"; fi; }
o() { printf '%s=%s\n' "$1" "$(printf '%s' "$2" | tr '\n' ' ')"; }
"""


def _cmd(a: catalog.Agent, command: str) -> str:
    """The program the agent's command line starts (its own installer's name when none is set)."""
    return shlex.split(command)[0] if command.strip() else agent_bin(a.id)


def check_script(commands: dict[str, str] | None = None) -> str:
    """One read-only look at everything (it writes nothing). Prints key=value lines. Tokens never leave the
    cluster: gh's is only asked whether it is there (gh auth token, its output thrown away). The slow parts (the
    module list, each agent's version) run at once, in the background, each line printed whole (2026-12-01: 15 s
    one after another on Wulver's login node)."""
    commands = commands or {}
    parts = [PRELUDE, r"""o arch "$(uname -m)"
{ o conda.modules "$(t 15 bash -lc 'module -t avail 2>&1' 2>/dev/null </dev/null \
  | grep -iE '^(anaconda|miniconda|miniforge|mambaforge|mamba|conda)' | head -n 3)"; } &
if p=$(command -v gh 2>/dev/null); then
  o gh.path "$p"; o gh.version "$(t 10 gh --version 2>/dev/null | head -n1)"
  o gh.user "$(t 10 gh config get user -h github.com 2>/dev/null)"
  if t 10 gh auth token -h github.com >/dev/null 2>&1; then o gh.token yes; fi
fi
if command -v git >/dev/null 2>&1; then
  o git.name "$(git config --global user.name 2>/dev/null)"; o git.email "$(git config --global user.email 2>/dev/null)"
fi
if command -v elan >/dev/null 2>&1; then
  o lean.elan "$(t 10 elan --version 2>/dev/null | head -n1)"
  l=$(t 10 elan toolchain list 2>/dev/null); d=$(printf '%s\n' "$l" | grep -m1 'default')
  o lean.toolchain "${d:-$(printf '%s\n' "$l" | head -n1)}"
elif command -v lean >/dev/null 2>&1; then
  o lean.version "$(t 10 lean --version 2>/dev/null | head -n1)"
fi
if command -v uv >/dev/null 2>&1; then o uv.version "$(t 10 uv --version 2>/dev/null | head -n1)"
  if [ -f "$CONF/uv/uv-receipt.json" ]; then o uv.self yes; fi
fi
for c in conda mamba micromamba; do
  if command -v "$c" >/dev/null 2>&1; then o "conda.$c" "$(t 10 "$c" --version 2>/dev/null | head -n1)"; fi
done
for d in miniforge3 miniconda3 anaconda3 mambaforge micromamba; do
  if [ -d "$HOME/$d" ]; then o conda.home "~/$d"; fi
done
"""]
    for a in catalog.AGENTS:
        lay, k = LAYOUTS[a.id], f"agent.{a.id}"
        cmd = shlex.quote(_cmd(a, commands.get(a.id, "")))
        lines = [f'p=$(command -v {cmd} 2>/dev/null); o {k}.path "$p"']
        for name, piece in lay.links:
            lines.append(f'case {_target(name)} in *{piece}*) o {k}.native yes;; esac')
        if lay.plain:
            lines.append(f'if [ -d {sh(lay.home)} ] && elf "$HOME/.local/bin/{lay.plain}"; then o {k}.native yes; fi')
        lines.append(f'if [ -n "$p" ]; then o {k}.version "$({lay.version})"; fi')
        lines.append(f'if [ -s {sh(lay.signin[0])} ]; then o {k}.signed yes; fi')
        if lay.channel:
            lines.append(f'o {k}.channel "$({lay.channel})"')
        if lay.moved:
            lines.append(f'case {_target(lay.links[0][0])} in *{lay.moved}*) o {k}.moved yes;; esac')
        lines.append(f'o {k}.chats "$({lay.count} | wc -l | tr -d " ")"')
        parts.append("{\n" + "\n".join(lines) + "\n} &\n")
    return ELF + "".join(parts) + "wait\n"


# A program file: not a link, and an ELF binary
ELF = r"""elf() { [ -f "$1" ] && [ ! -L "$1" ] \
  && [ "$(head -c 4 "$1" 2>/dev/null | od -An -c | tr -d ' \n')" = '177ELF' ]; }
"""


def parse(out: str) -> dict[str, str]:
    got: dict[str, str] = {}
    for line in out.splitlines():
        key, eq, value = line.partition("=")
        if eq and re.fullmatch(r"[a-z]+(\.[a-z_]+)*", key):
            got[key] = value.strip()
    return got


def _version(text: str) -> str:
    m = re.search(r"\d+(\.\d+)+(-[\w.]+)?", text)
    return m.group(0) if m else ""


def _update(newest: str, have: str, ours: bool) -> str:
    """newest when it is a later release than have, of a copy HPC Hub can update; else ""."""
    return newest if ours and newer(newest, have) else ""


def summary(raw: dict[str, str], commands: dict[str, str] | None = None, newest: dict[str, str] | None = None) -> dict:
    """The check's lines as the sheet shows them. newest: the newest version of each tool (newest.SOURCES keys);
    a row's update is the newer version its Update button installs, or "" (none, or not a copy it can update)."""
    commands, newest = commands or {}, newest or {}
    gh_user = raw.get("gh.user", "")
    gh = {"installed": bool(raw.get("gh.path")), "path": raw.get("gh.path", ""),
          "version": _version(raw.get("gh.version", "")),
          "signed_in": bool(raw.get("gh.path")) and raw.get("gh.token") == "yes",
          "user": gh_user if raw.get("gh.token") == "yes" else "", "host": "github.com"}
    # gh's update is its install again, which writes ~/.local/bin/gh: only that copy
    gh["update"] = _update(newest.get("gh", ""), gh["version"], gh["path"].endswith("/.local/bin/gh"))
    toolchain = raw.get("lean.toolchain", "")
    toolchain = "" if "no installed" in toolchain.lower() else toolchain.replace("(default)", "").strip()
    lean_version = _version(toolchain.rsplit(":", 1)[-1]) if toolchain else _version(raw.get("lean.version", ""))
    lean = {"installed": bool(raw.get("lean.elan") or raw.get("lean.version")),
            "version": lean_version, "elan": _version(raw.get("lean.elan", "")), "toolchain": toolchain}
    found = [f"{c} {_version(raw[f'conda.{c}'])}".strip() for c in ("conda", "mamba", "micromamba")
             if f"conda.{c}" in raw]
    modules = sorted({m.strip().rstrip("/").split("/")[0] for m in raw.get("conda.modules", "").split() if m.strip()})
    conda = {"found": found, "home": raw.get("conda.home", ""), "modules": modules}
    agents = []
    for a in catalog.AGENTS:
        k = f"agent.{a.id}"
        installed = bool(raw.get(f"{k}.path"))
        native = raw.get(f"{k}.native") == "yes"
        version = raw.get(f"{k}.version", "").strip() if installed else ""
        # moved to another program (Grok Build): its sign-in isn't the one on disk, so it isn't signed in by that
        moved = installed and raw.get(f"{k}.moved") == "yes"
        signed = raw.get(f"{k}.signed") == "yes" and not moved
        if moved and version:
            version = t("backend.research.grokBuild", version=version)
        channel = raw.get(f"{k}.channel", "")
        latest = newest.get(f"{a.id}.{channel}", "") if f"{a.id}.{channel}" in newest else newest.get(a.id, "")
        agents.append({
            "id": a.id, "name": a.name, "command": _cmd(a, commands.get(a.id, "")), "installed": installed,
            "native": native, "version": version, "update": _update(latest, version, installed and native),
            "signed_in": signed,
            "chats": int(raw.get(f"{k}.chats") or 0) if (raw.get(f"{k}.chats") or "0").isdigit() else 0,
            "can_uninstall": native, "can_sign_out": signed,
            "layout": layout_json(a.id)})
    return {"arch": raw.get("arch", ""), "gh": gh,
            "git": {"name": raw.get("git.name", ""), "email": raw.get("git.email", ""), "installed": "git.name" in raw},
            "lean": lean, "uv": uv(raw, newest),
            "conda": conda, "agents": agents}


def uv(raw: dict[str, str], newest: dict[str, str]) -> dict:
    """uv updates itself (uv self update) when its own installer put it there: that leaves a receipt."""
    version = _version(raw.get("uv.version", ""))
    return {"installed": "uv.version" in raw, "version": version,
            "update": _update(newest.get("uv", ""), version, raw.get("uv.self") == "yes")}


def update_line(agent: str) -> str:
    """The agent's own update, run from its own installer's copy in ~/.local/bin."""
    return f'"$HOME/.local/bin/{agent_bin(agent)}" {LAYOUTS[agent].update}'


def layout_json(agent: str) -> dict:
    lay = LAYOUTS[agent]
    program = [f"~/.local/bin/{n}" for n, _ in lay.links] + ([f"~/.local/bin/{lay.plain}"] if lay.plain else [])
    return {"program": program + list(lay.program), "signin": list(lay.signin), "chats": lay.chats,
            "stays": t(lay.stays), "logout": f"{agent_bin(agent)} {lay.logout}" if lay.logout else ""}


def agent_bin(agent: str) -> str:
    lay = LAYOUTS[agent]
    return lay.links[0][0] if lay.links else lay.plain


def _guard(paths) -> None:
    for p in paths:
        if protected(p):
            raise ValueError(t("backend.research.neverRemoves", path=p))


def _remove(path: str) -> str:
    return f'if [ -e {sh(path)} ] || [ -L {sh(path)} ]; then rm -rf {sh(path)} && o removed {shlex.quote(path)}; fi'


def _remove_quiet(path: str) -> str:
    return f'if [ -e {sh(path)} ] || [ -L {sh(path)} ]; then rm -rf {sh(path)} || true; fi'


def _find_bin(agent: str) -> str:
    name = agent_bin(agent)
    return f'b="$HOME/.local/bin/{name}"; [ -x "$b" ] || b=$(command -v {shlex.quote(name)} 2>/dev/null || true)'


def _stop_lines(agent: str) -> list[str]:
    lay = LAYOUTS[agent]
    lines: list[str] = []
    if lay.stop:
        lines.append(_find_bin(agent))
        lines.append(f'if [ -n "$b" ] && [ -x "$b" ]; then t 30 "$b" {lay.stop} </dev/null >/dev/null 2>&1; fi')
    if agent == "codex":
        # Stop any lingering app-server daemon so it can't hold an in-memory session or rewrite auth.json
        lines.append('for pf in "$CODEX/app-server-daemon/daemon.pid" "$CODEX/app-server-daemon/daemon-updater.pid"; '
                     'do if [ -f "$pf" ]; then pid=$(grep -oE "[0-9]+" "$pf" | head -n1); '
                     '[ -n "$pid" ] && kill "$pid" 2>/dev/null || true; fi; done')
    return lines


def _signout_lines(agent: str, stop: bool = True) -> list[str]:
    lay = LAYOUTS[agent]
    _guard(lay.signin)
    _guard(lay.signin_extra)
    lines = _stop_lines(agent) if stop else []
    if lay.logout:  # its own sign-out first: it also clears what it keeps elsewhere (e.g. keyring)
        lines.append(_find_bin(agent))
        lines.append(f'if [ -n "$b" ] && [ -x "$b" ]; then t 30 "$b" {lay.logout} </dev/null >/dev/null 2>&1; fi')
    lines += [_remove(p) for p in lay.signin]
    if agent == "codex":
        # Also remove $HOME/.codex/auth.json if CODEX_HOME pointed elsewhere
        lines.append('if [ "$CODEX" != "$HOME/.codex" ] && [ -e "$HOME/.codex/auth.json" ]; then '
                     'rm -f "$HOME/.codex/auth.json" || true; fi')
    lines += [_remove_quiet(p) for p in lay.signin_extra]
    return lines


def signout_script(agent: str) -> str:
    """Sign out of the agent on this cluster: stops its background server and removes its sign-in. Chats stay."""
    return PRELUDE + "\n".join(_signout_lines(agent, stop=True)) + "\n"


def uninstall_script(agent: str, signin: bool = False) -> str:
    """Remove the agent's program (its own installer's copy only), and its sign-in if asked. Its background server
    stops first. Never its chats, settings or history."""
    lay = LAYOUTS[agent]
    _guard(lay.program)
    lines = _stop_lines(agent)
    if signin:
        lines += _signout_lines(agent, stop=False)
    for name, piece in lay.links:
        f = f'"$HOME/.local/bin/{name}"'
        lines.append(f'if [ -L {f} ]; then case {_target(name)} in *{piece}*) rm -f {f} && o removed '
                     f'"~/.local/bin/{name}";; *) o kept "~/.local/bin/{name}";; esac; fi')
    if lay.plain:
        f = f'"$HOME/.local/bin/{lay.plain}"'
        lines.append(f'if [ -d {sh(lay.home)} ] && elf {f}; then rm -f {f} && o removed "~/.local/bin/{lay.plain}"; '
                     f'elif [ -e {f} ]; then o kept "~/.local/bin/{lay.plain}"; fi')
    lines += [_remove(p) for p in lay.program]
    return PRELUDE + ELF + "\n".join(lines) + "\n"


def done_lists(out: str) -> dict:
    removed = [line[8:] for line in out.splitlines() if line.startswith("removed=")]
    kept = [line[5:] for line in out.splitlines() if line.startswith("kept=")]
    return {"removed": removed, "kept": kept}


# -- GitHub CLI ------------------------------------------------------------------------------------------------------
GH_DIR = "$HOME/.hpc-hub"  # the sign-in's log and process id, private (700)


def gh_login_start_script() -> str:
    """Start `gh auth login --web` in the background (it waits for you on github.com) and print its code and link.
    Its log is private and holds no token (gh never prints one)."""
    return PRELUDE + f"""D="{GH_DIR}"; mkdir -p "$D" && chmod 700 "$D"
command -v gh >/dev/null 2>&1 || {{ echo "error=gh is not installed"; exit 2; }}
if [ -f "$D/gh-login.pid" ]; then kill "$(cat "$D/gh-login.pid")" 2>/dev/null; fi
: > "$D/gh-login.log"; chmod 600 "$D/gh-login.log"
S=""; if command -v setsid >/dev/null 2>&1; then S=setsid; fi
GH_BROWSER=true BROWSER=true GH_PROMPT_DISABLED=1 nohup $S gh auth login -h github.com -p https -w \\
  </dev/null >"$D/gh-login.log" 2>&1 &
echo $! > "$D/gh-login.pid"
i=0; while [ $i -lt 40 ] && ! grep -q 'one-time code' "$D/gh-login.log"; do sleep 0.5; i=$((i+1)); done
cat "$D/gh-login.log"
"""


def gh_login_poll_script() -> str:
    return PRELUDE + f"""D="{GH_DIR}"
if [ -f "$D/gh-login.pid" ] && kill -0 "$(cat "$D/gh-login.pid")" 2>/dev/null; then o running yes; fi
o user "$(t 10 gh config get user -h github.com 2>/dev/null)"
if t 10 gh auth token -h github.com >/dev/null 2>&1; then o token yes; fi
o last "$(tail -n 3 "$D/gh-login.log" 2>/dev/null | grep -v '^$' | tail -n 1)"
"""


def gh_login_cancel_script() -> str:
    return f"""D="{GH_DIR}"; if [ -f "$D/gh-login.pid" ]; then kill "$(cat "$D/gh-login.pid")" 2>/dev/null; \
rm -f "$D/gh-login.pid"; fi; true
"""


CODE_RE = re.compile(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b")
DEVICE_RE = re.compile(r"https://[\w.-]+/login/device")
TOKEN_RE = re.compile(r"\b(gh[opsur]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)")


def device_code(log: str) -> tuple[str, str]:
    """gh's one-time code and the page to enter it on."""
    code, url = CODE_RE.search(log), DEVICE_RE.search(log)
    return (code.group(1) if code else ""), (url.group(0) if url else "https://github.com/login/device")


def clean(text: str) -> str:
    """Never pass a token on, should a line ever hold one."""
    return TOKEN_RE.sub("[hidden]", text)


# A token you make on github.com: fine-grained (github_pat_) or classic (ghp_)
PASTED_RE = re.compile(r"(github_pat_|ghp_)[A-Za-z0-9_]{20,250}")


def token_error(line: str) -> str:
    """gh's words when GitHub refused a token, said plainly (and never with a token in them)."""
    low = line.lower()
    if "401" in low or "bad credentials" in low:
        return t("backend.research.tokenRefused")
    if "missing required scope" in low:
        return t("backend.research.tokenScope")
    return clean(line)


def gh_token_script() -> str:
    """gh's sign-in with a token you made on github.com, so gh gets only the repositories and permissions you picked
    there. The token comes on stdin and only bash's own read and printf touch it: it is never in a command line, so
    `ps` on the shared login node can't show it. gh keeps it in its config (~/.config/gh), as with the code sign-in;
    then git uses gh for github.com."""
    return PRELUDE + r"""command -v gh >/dev/null 2>&1 || { echo "error=gh is not installed"; exit 2; }
IFS= read -r tok || true
if ! out=$(printf '%s\n' "$tok" | GH_PROMPT_DISABLED=1 t 60 gh auth login -h github.com -p https --with-token 2>&1)
then unset tok; o error "GitHub did not take the token: $(printf '%s' "$out" | grep -v '^$' | tail -n 1)"; exit 4; fi
unset tok
t 30 gh auth setup-git -h github.com </dev/null >/dev/null 2>&1
u=$(t 10 gh config get user -h github.com 2>/dev/null)
[ -n "$u" ] || u=$(t 20 gh api user --jq .login 2>/dev/null)
o user "$u"
"""


def gh_signout_script() -> str:
    """gh's own sign-out for github.com. It removes the sign-in from gh's config; gh and git stay."""
    return PRELUDE + r"""command -v gh >/dev/null 2>&1 || { echo "error=gh is not installed"; exit 2; }
u=$(t 10 gh config get user -h github.com 2>/dev/null)
if [ -n "$u" ] && t 30 gh auth logout -h github.com -u "$u" </dev/null >/dev/null 2>&1; then o done yes
elif t 30 gh auth logout -h github.com </dev/null >/dev/null 2>&1; then o done yes
elif ! t 10 gh auth token -h github.com >/dev/null 2>&1; then o done yes
else echo "error=gh could not sign out"; exit 4; fi
"""


def gh_user_script() -> str:
    """Your GitHub name, login and id, for Git's name and email."""
    jq = '"login=" + .login, "id=" + (.id|tostring), "name=" + (.name // "")'
    return PRELUDE + f"t 20 gh api user --jq {shlex.quote(jq)} 2>&1"


def noreply(login: str, user_id: str) -> str:
    """GitHub's private address for you: commits link to your account without showing your email."""
    return f"{user_id}+{login}@users.noreply.github.com"


def git_identity_script(name: str, email: str) -> str:
    name, email = name.strip(), email.strip()
    if not name or "\n" in name or len(name) > 200:
        raise ValueError(t("backend.research.typeName"))
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", email) or len(email) > 254:
        raise ValueError(t("backend.research.badEmail"))
    return (f"git config --global user.name {shlex.quote(name)} && "
            f"git config --global user.email {shlex.quote(email)} && echo saved=yes")


# -- Lean and uv: their official installers, in a terminal tab -------------------------------------------------------
INSTALLERS = {
    # lean-lang.org/install/manual: elan, Lean's version manager, in ~/.elan; it adds ~/.elan/bin to your PATH itself
    "lean": ("Lean", "curl -sSfL https://elan.lean-lang.org/elan-init.sh | sh -s -- -y", "elan"),
    # docs.astral.sh/uv/getting-started/installation: into ~/.local/bin. HPC Hub adds that to PATH if it isn't.
    "uv": ("uv", "curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh", "uv"),
}
