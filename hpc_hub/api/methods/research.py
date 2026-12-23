"""The cluster card's Tools: what each cluster has for research (GitHub CLI, Git name and email, Lean, uv, Conda,
the AI agents), and installing, signing in and out, and uninstalling them. The check runs on your compute node
when you have one (home is shared), the rest on the login node, in your home folder. Chats are never removed
(agents/research.py)."""

import shlex
import subprocess
import time

from ...agents import newest, research
from ...core import applog, noted, ssh_bridge
from ...core.paths import no_window
from ...core.text import t
from ...terminals import tmux
from ..hub import hub
from ..server import method
from .latex.github import install_gh
from .tools import PATH_LINE, _agent, install_tab, installer_script

NEWEST_WAIT = 5  # seconds from the start of the check that the newest versions may take at the most


def _run(s, script: str, timeout: float = 60, run=None) -> str:
    """A script on the login node, in bash whatever your shell is. Its "error=" line becomes the error. run: how it
    gets there, when not s.ssh.run (your node when you have one)."""
    res = (run or s.ssh.run)(f"bash -c {shlex.quote(script)} </dev/null", timeout=timeout)
    out = res.stdout or ""
    for line in out.splitlines():
        if line.startswith("error="):
            raise RuntimeError(research.clean(line[6:]))
    return out


def _read(s, script: str, timeout: float = 90) -> str:
    """A read-only script on your compute node when you have one (the login node is shared and busy; your home is
    the same there), else on the login node (2026-12-01, the owner: "you just make it slow by choosing login")."""
    res = s.ssh.read(f"bash -c {shlex.quote(script)} </dev/null", timeout=timeout)
    out = res.stdout or ""
    for line in out.splitlines():
        if line.startswith("error="):
            raise RuntimeError(research.clean(line[6:]))
    return out


def _commands(s) -> dict[str, str]:
    return {a: getattr(s.cfg, a).command for a in research.LAYOUTS}


@method("tools.research", slow=True)
def check(cluster: str) -> dict:
    """One quick read-only look, on your compute node when you have one. Asked when you open the sheet. The newest
    version of each tool is asked from here meanwhile (agents/newest.py), so a row can offer its update."""
    s = hub().connected(cluster)
    commands = _commands(s)
    started, node = time.monotonic(), getattr(s.ssh, "work_node", "")  # asyncssh (Windows) has none
    lookup = newest.Lookup()
    raw = research.parse(_read(s, research.check_script(commands), timeout=90))
    found = research.summary(raw, commands, lookup.found(started + NEWEST_WAIT))
    # 2026-12-08: Tools felt slow, but the check itself took 0.3 to 2 s on a node: how long, and where, is logged
    s._log(f"Tools check took {time.monotonic() - started:.1f} s ({f'on {node}' if node else 'on the login node'})")
    return {**found, "cluster": cluster, "name": s.cfg.name, "checked": int(time.time())}


# -- GitHub CLI ------------------------------------------------------------------------------------------------------
@method("tools.gh_install", slow=True)
def gh_install(cluster: str) -> dict:
    """gh's official release for this machine into ~/.local/bin, checked against the checksum file GitHub publishes
    (the same install as the Papers' GitHub sign-in). Then ~/.local/bin goes on PATH in ~/.bashrc if a new shell
    can't find gh, as for the agents."""
    s = hub().connected(cluster)
    script = (f"set -o pipefail; if {install_gh()}; then echo \"version=$v\"; "
              f"if ! bash -ic 'type -t gh' >/dev/null 2>&1 </dev/null; then "
              f"printf '\\n%s\\n' {shlex.quote(PATH_LINE)} >> ~/.bashrc && echo path=added; fi; "
              "else echo \"error=gh did not install: ~/.local/bin/gh is a link or script of your own, "
              "or the download failed or did not match GitHub's checksum\"; fi")
    got = research.parse(_run(s, script, timeout=300))
    return {"version": got.get("version", ""), "path_added": got.get("path") == "added"}


@method("tools.gh_login_start", slow=True)
def gh_login_start(cluster: str) -> dict:
    """gh's sign-in in the browser: it runs on the login node and waits there; this answers its one-time code and the
    page to enter it on."""
    s = hub().connected(cluster)
    before = _ask_gh(s, research.gh_login_cancel_script())  # one that still waits, also on another login node
    if before.unreachable:  # its code is another one, and it ends by itself: it doesn't hold up this sign-in
        applog.note(f"{cluster}: the earlier GitHub sign-in on {before.host} couldn't be stopped")
    out = _run(s, research.gh_login_start_script(), timeout=60, run=s.ssh.on_login)
    code, url = research.device_code(out)
    if not code:
        last = [x for x in out.splitlines() if x.strip()][-1:]
        raise RuntimeError(research.clean(last[0]) if last else t("backend.research.noCode"))
    return {"code": code, "url": url}


@method("tools.gh_login_poll")
def gh_login_poll(cluster: str) -> dict:
    """waiting while gh waits for you on github.com; done with your GitHub user; failed with gh's last words."""
    s = hub().connected(cluster)
    answer = _ask_gh(s, research.gh_login_poll_script())
    got = research.parse(answer.out)
    if got.get("running") == "yes":
        return {"state": "waiting"}
    if got.get("token") == "yes":
        return {"state": "done", "user": got.get("user", "")}
    if answer.unreachable:
        return {"state": "failed", "message": t("backend.research.signInElsewhere", node=answer.host)}
    return {"state": "failed", "message": research.clean(got.get("last", "")) or t("backend.research.signInUnfinished")}


_still: dict[str, str] = {}  # cluster -> the note of a sign-in that was asked to stop and still waited


@method("tools.gh_login_cancel", slow=True)
def gh_login_cancel(cluster: str) -> dict:
    s = hub().connected(cluster)
    got = _ask_gh(s, research.gh_login_cancel_script())
    note = research.parse(got.out).get("note", "")
    if got.word == noted.NONE and cluster in _still:  # its note was dropped when it was asked before
        note = _still[cluster]
        got = _ask_gh(s, research.gh_login_again_script(note))
    if got.word == noted.RUNNING:
        _still[cluster] = note
    elif got.word in (noted.STOPPED, noted.GONE):
        _still.pop(cluster, None)
    if got.unreachable:
        raise RuntimeError(t("backend.research.signInElsewhere", node=got.host))
    if not got.word:
        raise RuntimeError(t("backend.research.signInNoAnswer"))
    if got.word == noted.RUNNING:
        raise RuntimeError(t("backend.research.signInStillRuns"))
    if got.word == noted.OLD:  # an earlier version's note: a number only, which could be any program's by now
        applog.note(f"{cluster}: a GitHub sign-in of an earlier version was left to end by itself")
    return {}


def _ask_gh(s, script: str) -> noted.Answer:
    return noted.ask(s.ssh, f"bash -c {shlex.quote(script)} </dev/null", timeout=30, login=True)


@method("tools.gh_token", slow=True)
def gh_token(cluster: str, token: str) -> dict:
    """Sign gh in with a token you made on github.com (only the repositories and permissions you picked). The token
    goes to gh on the login node through ssh's stdin, never in a command line, and HPC Hub doesn't save it."""
    s = hub().connected(cluster)
    token = (token or "").strip()
    if not research.PASTED_RE.fullmatch(token):
        raise ValueError(t("backend.research.notAToken"))
    script = research.gh_token_script()
    try:
        argv = s.ssh.argv(f"bash -c {shlex.quote(script)}")
        res = subprocess.run(argv, input=token + "\n", capture_output=True, text=True, timeout=120,
                             env=ssh_bridge.env_for(argv), **no_window())
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(t("backend.research.tokenTimeout")) from e
    got = research.parse(res.stdout or "")
    if got.get("error"):
        raise RuntimeError(research.token_error(got["error"]))
    if res.returncode != 0:
        last = [x for x in (res.stderr or "").splitlines() if x.strip()][-1:]
        raise RuntimeError(research.clean(last[0]) if last else t("backend.research.signInFailed", cluster=s.cfg.name))
    return {"user": got.get("user", "")}


@method("tools.gh_signout")
def gh_signout(cluster: str) -> dict:
    """gh's own sign-out for github.com. gh, your Git name and email and your repositories stay."""
    s = hub().connected(cluster)
    _run(s, research.gh_signout_script(), timeout=60)
    return {}


@method("tools.git_suggest", slow=True)
def git_suggest(cluster: str) -> dict:
    """Your Git name and email as GitHub knows them: your name (or login) and GitHub's private noreply address."""
    s = hub().connected(cluster)
    got = research.parse(_run(s, research.gh_user_script(), timeout=40))
    login, uid = got.get("login", ""), got.get("id", "")
    if not login or not uid.isdigit():
        return {"name": "", "email": "", "login": ""}
    return {"name": got.get("name") or login, "email": research.noreply(login, uid), "login": login}


@method("tools.git_identity")
def git_identity(cluster: str, name: str, email: str) -> dict:
    """Set git's name and email for you on the cluster (git config --global)."""
    s = hub().connected(cluster)
    out = _run(s, research.git_identity_script(name, email), timeout=30)
    if "saved=yes" not in out:
        raise RuntimeError(t("backend.research.identityNotSaved"))
    return {"name": name.strip(), "email": email.strip()}


# -- Lean and uv -----------------------------------------------------------------------------------------------------
@method("tools.tool_install")
def tool_install(cluster: str, tool: str) -> dict:
    """Lean (with elan) or uv by its official installer, in a terminal on the login node, so you watch it."""
    s = hub().connected(cluster)
    if tool not in research.INSTALLERS:
        raise ValueError(t("backend.research.notInstallable", tool=tool))
    name, how, cmd = research.INSTALLERS[tool]
    done = f"{name} is installed. Open a new terminal to use it, and press Check again in HPC Hub's Tools."
    script = installer_script(name, how, cmd, done, path=tool != "lean")  # elan sets up its own PATH
    return install_tab(s, tool, t("backend.research.installTitle", name=name), script)


# -- Updates: in a terminal on the login node, like the installs, so you watch them -----------------------------------
def update_script(name: str, how: str, shown: str = "") -> str:
    """how (shown as shown), then a word on how it went. Ends in a shell, so the terminal stays open to read."""
    return "; ".join([
        "set -o pipefail", 'export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"',
        f"echo {shlex.quote(str(t('backend.research.update.running', name=name)))}",
        *([f"echo {shlex.quote('  ' + shown)}"] if shown else []), "echo",
        f"if {how}; then echo; echo {shlex.quote(str(t('backend.research.update.done', name=name)))}; "
        f"else echo; echo {shlex.quote(str(t('backend.research.update.failed', name=name)))}; fi",
        "exec bash -l",
    ])


@method("tools.tool_update")
def tool_update(cluster: str, tool: str) -> dict:
    """gh (its install again: the newest release, checked against GitHub's checksums) or uv (uv self update)."""
    s = hub().connected(cluster)
    if tool == "gh":
        script, name = update_script("GitHub CLI", f'{install_gh()} && echo "gh $v"'), "GitHub CLI"
    elif tool == "uv":
        script, name = update_script("uv", "uv self update", "uv self update"), "uv"
    else:
        raise ValueError(t("backend.research.notUpdatable", tool=tool))
    return install_tab(s, f"update-{tool}", t("backend.research.update.title", name=name), script)


@method("tools.agent_update")
def agent_update(cluster: str, agent: str) -> dict:
    """The agent's own update (`claude update`), from its own installer's copy in ~/.local/bin. Its chats and
    settings stay; tabs already open keep their version until they start again."""
    s = hub().connected(cluster)
    a = _agent(agent)
    line = research.update_line(a.id)
    script = update_script(a.name, line, f"{research.agent_bin(a.id)} {research.LAYOUTS[a.id].update}")
    return install_tab(s, f"update-{a.id}", t("backend.research.update.title", name=a.name), script,
                       tmux.AGENT_COLORS.get(a.id, ""))


# -- AI agents -------------------------------------------------------------------------------------------------------
@method("tools.agent_signout")
def agent_signout(cluster: str, agent: str) -> dict:
    """Only the agent's sign-in goes (its own logout where it has one). The program and all chats stay."""
    s = hub().connected(cluster)
    _agent(agent)
    return research.done_lists(_run(s, research.signout_script(agent), timeout=90))


@method("tools.agent_uninstall", slow=True)
def agent_uninstall(cluster: str, agent: str, signin: bool = False) -> dict:
    """Remove the agent's program (its own installer's copy only), and its sign-in when signin. Its background
    server stops first. Its chats, settings and history stay."""
    s = hub().connected(cluster)
    _agent(agent)
    return research.done_lists(_run(s, research.uninstall_script(agent, bool(signin)), timeout=120))
