"""The agents and Ask all on a compute node. Starting one answers the argv of a terminal tab, like
terminals.command. Getting a node can take a while: the call waits for it and reports in `tools-progress` events."""

import posixpath
import re
import secrets
import shlex
import subprocess
import time
import uuid
from concurrent.futures import Future
from dataclasses import asdict, replace

from ...agents import ask_all, catalog, chat_agents, chat_agy, chat_cache, chat_view, notes, permissions
from ...agents import chats as chat_store
from ...compute import slurm
from ...compute.limits import slurm_time
from ...compute.slurm import Allocation
from ...connect import nodes
from ...connect.session import say
from ...core import hub_dir, remote
from ...core.text import t
from ...files import remote_fs
from ...terminals import tmux
from ..hub import hub
from ..server import method
from . import chat as chat_methods
from .clusters import _profile

CHAT_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
PROJECT_CHATS = 400  # a project's chats may be older than the newest few


def progress(cluster: str, text: str) -> None:
    hub().emit("tools-progress", {"cluster": cluster, "text": text})


def _agent(agent: str) -> catalog.Agent:
    if agent not in catalog.BY_ID:
        raise ValueError(f"No agent {agent}")
    return catalog.BY_ID[agent]


def _base_profile(cfg, c) -> dict:
    """The agent's own node choice, else the cluster's (older configs kept only minutes)."""
    if c.compute.cpus:
        return asdict(c.compute)
    return asdict(replace(cfg.profile, time=slurm_time(c.minutes)) if c.minutes else cfg.profile)


def _agent_json(cfg, a: catalog.Agent) -> dict:
    c = getattr(cfg, a.id)
    return {"id": a.id, "name": a.name, "remote_label": a.remote_label, "remote_hint": a.remote_hint,
            "options": [{"key": o.key, "label": o.label, "choices": [list(x) for x in o.choices]} for o in a.options],
            "settings": {"command": c.command, "workdir": c.workdir, "new_node": c.new_node, "remote": c.remote,
                         **{o.key: getattr(c, o.key) for o in a.options}},
            "profile": _base_profile(cfg, c)}


@method("tools.setup")
def setup(cluster: str) -> dict:
    """The node you have and your saved choices for VS Code and every agent."""
    s = hub().session(cluster)
    cfg, a = s.cfg, s.allocation
    v = cfg.vscode
    return {"id": cfg.id, "name": cfg.name, "connected": s.connected, "node": a.node if a else "",
            "job": a.job_id if a else "", "profile": asdict(cfg.profile),
            "vscode": {"workdir": v.workdir, "open_in": v.open_in, "open_links": v.open_links, "ask": v.ask,
                       "profile": asdict(v.compute)},
            "agents": [_agent_json(cfg, x) for x in catalog.AGENTS]}


def _real(s, folder: str) -> str:
    """The folder with links resolved (/scratch is a link to /mmfs1/scratch on Wulver)."""
    res = s.ssh.run(f"readlink -f {remote_fs.q(remote_fs.expand(s.ssh, folder))}", timeout=30)
    return res.stdout.strip().rstrip("/")


@method("tools.chats")
def chats(cluster: str, agent: str, folder: str = "") -> dict:
    """Past chats of the agent, newest first; with folder, only the ones that ran in it (or below)."""
    s = hub().connected(cluster)
    _agent(agent)
    found = chat_store.list_chats(s.ssh, agent, PROJECT_CHATS if folder else chat_store.LIMIT)
    home = remote_fs.home(s.ssh)
    if folder.strip():
        top = folder.strip().rstrip("/") or "/"
        roots = {remote_fs.expand(s.ssh, top), _real(s, top)} - {""}
        found = [c for c in found if any(c.cwd == r or c.cwd.startswith(r.rstrip("/") + "/") for r in roots)]
    chat_cache.remember(_chats_key(cluster, agent, folder), found, {"home": home})
    return {"home": home, "chats": [{**asdict(c), "name": c.name} for c in found]}


def _chats_key(cluster: str, agent: str, folder: str) -> str:
    return f"{cluster}\n{agent}\n{folder.strip()}"


@method("tools.chats_cached")
def chats_cached(cluster: str, agent: str, folder: str = "") -> dict | None:
    """The list tools.chats gave last time, at once (no cluster needed); None the first time."""
    kept = chat_cache.recall(_chats_key(cluster, agent, folder))
    if not kept:
        return None
    found, extra = kept
    return {"home": extra.get("home", ""), "chats": [{**asdict(c), "name": c.name} for c in found], "cached": True}


@method("tools.installed")
def installed(cluster: str) -> list[str]:
    """The agents whose command an interactive shell on the cluster finds (PATH or ~/.bashrc)."""
    s = hub().connected(cluster)
    names = " ".join(shlex.quote(getattr(s.cfg, a.id).command or a.id) for a in catalog.AGENTS)
    line = f"for c in {names}; do type -t \"$c\" >/dev/null 2>&1 && echo \"$c\"; done"
    found = set(s.ssh.run(f"bash -ic {shlex.quote(line)} 2>/dev/null </dev/null", timeout=45).stdout.split())
    return [a.id for a in catalog.AGENTS if (getattr(s.cfg, a.id).command or a.id) in found]


def _slurm(s) -> bool:
    """False on a server without Slurm, where there is no node: everything runs on the server itself."""
    return getattr(s, "runs_slurm", True)


def _with_node(s, a: Allocation | None) -> Allocation | None:
    """Fill in the job's node (tmux runs there). A server without Slurm: the server itself (nodes.host())."""
    if not _slurm(s):
        return nodes.host()
    if a and not a.node:
        try:
            a.node = slurm.node_of(s.ssh, a.job_id)
        except (OSError, subprocess.SubprocessError, slurm.SlurmError) as e:  # no node: the caller says it failed
            say(s, f"The node of job {a.job_id} couldn't be read: {e}")
    return a


def _node(s, profile, new_job: str = ""):
    """Wait for the session's node (asked for with profile if there is none), or a new one named new_job. A server
    without Slurm has none: the server itself (nodes.host(), node "")."""
    if not _slurm(s):
        return nodes.host()
    done: Future = Future()
    if new_job:
        s.extra_node(new_job, lambda a, err: done.set_result((a, err)), profile)
    else:
        s.ensure_node(lambda a: done.set_result((a, "")), profile)
    a, err = done.result()
    a = _with_node(s, a)
    if not a or not a.node:
        raise RuntimeError(err or f"Could not get a compute node on {s.cfg.name}")
    return a


def _tab(s, a: Allocation, name: str, cmd: str, folder: str, title: str, color: str) -> dict:
    line = tmux.open_line(name, remote.node_shell(folder, cmd), title, color, node=a.node)
    return {"argv": s.ssh.argv(line, tty=True), "name": name, "node": a.node, "title": title, "color": color}


def _set_options(a: catalog.Agent, c, options: dict) -> None:
    for o in a.options:
        if o.key in options:
            value = str(options[o.key])
            value = "" if value == o.blank else value  # e.g. "auto", the first choice, kept as ""
            if not o.accepts(value):
                raise ValueError(f"{a.name} has no {o.label} {value}")
            setattr(c, o.key, value)


# A tab's first task, from stdin into ~/.hpc-hub/agent-tasks/<$1>, only yours to read; a month old ones go. Sent
# on stdin, not as a command-line argument.
TASK_WRITE = (f"umask 077 && {hub_dir.PRIVATE} && mkdir -p \"$HOME\"/{catalog.TASKS} && "
              f"{{ find \"$HOME\"/{catalog.TASKS} -name '*.md' -mtime +30 -delete 2>/dev/null; true; }} && "
              f"cat > \"$HOME\"/{catalog.TASKS}/\"$1\"")


def _task_file(s, task: str) -> str:
    """Puts task in a private file on the cluster; the shell word that names it ("" for no task)."""
    task = task.strip()
    if not task:
        return ""
    name = f"{secrets.token_hex(8)}.md"
    try:
        remote_fs.pipe(s.ssh, TASK_WRITE, [name], task.encode())
    except remote_fs.FsError as e:
        raise RuntimeError(t("backend.agents.taskNotSent", error=str(e))) from e
    return f'"$HOME"/{catalog.TASKS}/{name}'


@method("tools.agent_start", slow=True)
def agent_start(cluster: str, agent: str, folder: str = "", chat_id: str = "", label: str = "", task: str = "",
                options: dict | None = None, new_node: bool | None = None, remote_control: bool | None = None,
                profile: dict | None = None, session_node: bool = False) -> dict:
    """Start (or resume chat_id) the agent in folder on a compute node; saves the choices first.
    profile: resources when a node gets requested. session_node: on the session's own node, whatever the agent's
    saved new-node choice (kept as it is): a session brought back comes back on the node you got for it."""
    s = hub().connected(cluster)
    a = _agent(agent)
    c = getattr(s.cfg, a.id)
    if chat_id and not CHAT_ID.fullmatch(chat_id):
        raise ValueError(t("backend.chat.badChatId"))
    folder = folder.strip() or "~"
    picked = _profile(c.compute if c.compute.cpus else s.cfg.profile, profile) if profile else None
    _set_options(a, c, options or {})
    if new_node is not None:
        c.new_node = bool(new_node)
    if remote_control is not None:
        c.remote = bool(remote_control)
    if picked:
        c.compute = picked
    if not chat_id:
        c.workdir = folder
    hub().save_clusters()

    progress(cluster, f"Checking {a.name} on {s.cfg.name}…")
    run_as = _runnable(s, a, c)
    # a server without Slurm: on the server itself (the choice stays saved)
    new_node = c.new_node and _slurm(s) and not session_node
    if new_node:
        progress(cluster, f"Requesting a new node for {a.name} ({(picked or s.cfg.profile).summary()})…")
    elif not s.allocation and _slurm(s):
        progress(cluster, f"Requesting a compute node for {a.name}…")
    node = _node(s, picked, f"hpc-hub-{a.id}" if new_node else "")
    notes.prepare(s.ssh)
    if a is catalog.CLAUDE:
        permissions.migrate_quietly(s.ssh)  # an older HPC Hub's broad suggestion, narrowed once
    if a.remote_setting:  # remote control comes from the agent's settings, not a flag: set it first
        try:
            permissions.set_remote(s.ssh, a.remote_setting, c.remote)
        except OSError as e:  # quiet: said in the progress the window shows
            progress(cluster, f"Could not set remote control: {e}")
    # a new Claude or Cursor chat gets its id now: the tmux name ends in its start, so the Chat view finds its file
    session_id = str(uuid.uuid4()) if a in (catalog.CLAUDE, catalog.CURSOR) and not chat_id else ""
    # agy picks its chat's id itself: its tab gets a tag of its own, which names its log (agents/chat_agy.py); a new
    # Codex chat too: random, not the clock, so two started in one second are two tmux sessions
    new = secrets.token_hex(4)
    tag = (chat_id or session_id)[:8] or new  # one tmux session per chat
    while label.strip().startswith(f"{a.name} · "):  # a chat saved under its tab's title: "Claude · Claude · survey"
        label = label.strip().removeprefix(f"{a.name} · ")
    title = f"{a.name} · {label.strip() or posixpath.basename(folder.rstrip('/')) or folder}"
    line = catalog.command(a, run_as, chat_id, _task_file(s, task), session_id, tag if a is catalog.AGY else "")
    return _tab(s, node, f"hpchub-{a.id}-{node.job_id}-{tag}", line, folder, title,
                tmux.AGENT_COLORS.get(a.id, ""))


def _runnable(s, a: catalog.Agent, c):
    """The settings the agent runs with: c, or c with the installed copy when an old npm copy that needs Node.js
    comes first on PATH. Raises when the agent isn't there or can't run."""
    found = remote.look(s.ssh, c.command or a.id)
    ours = (c.command or a.id) == _default_command(a) and a.id in catalog.INSTALL
    if not found.kind:
        if ours:
            raise catalog.NotInstalled(f"{a.name} isn't installed on {s.cfg.name}")
        raise RuntimeError(f"{a.name} not found: '{c.command}' is not on PATH or in ~/.bashrc on {s.cfg.name}")
    if found.needs and found.native:  # an old npm copy comes first on PATH: the installed one runs instead
        return replace(c, command=found.native)
    if found.needs and ours:
        raise catalog.NotInstalled(f"{a.name} on {s.cfg.name} is the Node.js version, and Node.js isn't there. "
                                   f"Install {a.name} on its own, which needs nothing else")
    if found.needs:
        raise RuntimeError(f"'{c.command}' needs Node.js, which isn't on {s.cfg.name}: load it in ~/.bashrc")
    return c


# an agent tab HPC Hub started: hpchub-<agent>-<job>-<tag> (host-<tag> on a server without Slurm), as the Chat view
# readers take them (chat_view.TAG, codex_where.TAB)
AGENT_TAB = re.compile(r"^hpchub-(claude|agy|cursor)-(?:host-|\d*-?)[0-9a-f]{8}$"
                       r"|^hpchub-(codex)-(?:\d+-|host-)?(?:[0-9a-f]{8}|\d{6})$")


def restart_line(a: catalog.Agent, run_as, session: str, node: str, chat_id: str, folder: str) -> str:
    """The shell line that starts the agent again in its tab's own tmux session (the pane's program, the agent, hung
    or not, or the shell it left, is ended and replaced): with chat_id, resumed in folder with its own resume option
    (catalog.command); without, the pane's first command again, so a chat nothing was saved in yet starts as it did."""
    target = shlex.quote(f"={session}:")
    if not chat_id:
        return tmux.on(node, f"tmux respawn-pane -k -t {target}")
    tag = chat_agy.tag_of(session) if a is catalog.AGY else ""  # agy logs to the same file the Chat view reads
    line = catalog.command(a, run_as, chat_id, tag=tag)
    return tmux.on(node, f"tmux respawn-pane -k -t {target} {shlex.quote(remote.node_shell(folder or '~', line))}")


@method("tools.agent_restart", slow=True)
def agent_restart(cluster: str, session: str, node: str = "", title: str = "", force: bool = False) -> dict:
    """Restart: the agent of a tab started again in the tab's own session on its node, going on with the same chat
    (chat.where finds it; each agent's resume option takes it). For an agent that exited or hung as much as for one
    that runs. Only a tab HPC Hub started an agent in (its tmux name says so): no job and no other session is
    touched. While the agent replies, nothing happens unless force (you said the reply may stop): {busy: true}."""
    m = AGENT_TAB.match(session)
    if not m:
        raise ValueError(t("backend.chat.restartNotOurs"))
    a = _agent(m.group(1) or m.group(2))
    s = hub().connected(cluster)
    look = chat_agents.agent(session).module
    now = look.screen(s.ssh, session, node)
    if now.get("gone"):
        raise RuntimeError(t("backend.chat.ended", agent=a.name))
    if now.get("busy") and not force:
        return {"restarted": False, "busy": True}
    run_as = _runnable(s, a, getattr(s.cfg, a.id))
    try:
        found = chat_methods.where(cluster, session, title)
    except chat_view.NotSaved:  # nothing said to it yet: it starts as it first did
        found = {"chat_id": "", "folder": ""}
    chat_id = found["chat_id"]
    if chat_id and not CHAT_ID.fullmatch(chat_id):
        raise ValueError(t("backend.chat.badChatId"))
    folder = (found["folder"] or tmux.folder_of(s.ssh, session, node)) if chat_id else ""
    tmux.run(s.ssh, restart_line(a, run_as, session, node, chat_id, folder))
    hub().log(s, f"Restarted {a.name} in {session}" + (" (same chat)" if chat_id else " (new start)"))
    return {"restarted": True, "resumed": bool(chat_id)}


def _default_command(a: catalog.Agent) -> str:
    from ...core.cluster_settings import ClusterConfig
    return getattr(ClusterConfig(id="x", name="x"), a.id).command or a.id


# ~/.local/bin, where the installers put the agents, on the PATH of interactive shells when it isn't yet
PATH_LINE = 'export PATH="$HOME/.local/bin:$PATH"  # added by HPC Hub for its agents'


def install_script(a: catalog.Agent) -> str:
    """What the install terminal runs: the installer, then ~/.local/bin on PATH if a new shell can't find the
    agent, then sign in so the agent is ready right away. Ends in a shell, so the terminal stays open to read."""
    login = catalog.LOGIN.get(a.id, "")
    if login:
        done = str(t("backend.agents.install.signingIn", name=a.name))
        ok_msg = shlex.quote(str(t("backend.agents.install.ready", name=a.name)))
        retry_msg = shlex.quote(str(t("backend.agents.install.signInUnfinished", name=a.name)))
        after = (f'export PATH="$HOME/.local/bin:$PATH"; '
                 f"if {login}; then echo; echo {ok_msg}; else echo; echo {retry_msg}; fi; ")
    else:
        done = str(t("backend.agents.install.startAgain", name=a.name))
        after = ""
    return installer_script(a.name, catalog.INSTALL[a.id], _default_command(a), done, after=after)


def installer_script(name: str, how: str, cmd: str, done: str, path: bool = True, after: str = "") -> str:
    """A maker's own installer in a terminal (agents, Lean, uv). path: ~/.local/bin goes on PATH in ~/.bashrc when a
    new shell can't find cmd (off when the installer sets PATH up itself). after: shell commands run right after a
    successful install (e.g. agent sign-in)."""
    fix = (f"if ! bash -ic {shlex.quote(f'type -t {cmd}')} >/dev/null 2>&1 </dev/null; then "
           f"printf '\\n%s\\n' {shlex.quote(PATH_LINE)} >> ~/.bashrc && "
           "echo && echo 'Added ~/.local/bin to your PATH in ~/.bashrc.'; fi; ") if path else ""
    return "; ".join([
        "set -o pipefail",  # a download that fails is a failed install, not bash happily running nothing
        f"echo {shlex.quote(f'Installing {name} with its official installer, in your home folder:')}",
        f"echo {shlex.quote('  ' + how)}", "echo",
        f"if {how}; then {fix}"
        f"echo; echo {shlex.quote(done)}; {after}"
        f"else echo; echo {shlex.quote(f'{name} did not install. The lines above say why.')}; fi",
        "exec bash -l",
    ])


def stamp() -> str:
    """A tab name's end: the time, for people, and 4 random hex digits, so two tabs started in one second (two clicks,
    or the laptop and the phone, which share the cluster's tmux) are two sessions."""
    return time.strftime("%H%M%S") + secrets.token_hex(2)


def install_tab(s, key: str, title: str, script: str, color: str = "") -> dict:
    """A terminal tab on the login node that runs script, so you watch it."""
    name = f"hpchub-install-{key}-{stamp()}"
    line = tmux.open_line(name, f"bash -c {shlex.quote(script)}", title, color)
    return {"argv": s.ssh.argv(line, tty=True), "name": name, "node": "", "title": title, "color": color}


@method("tools.agent_install")
def agent_install(cluster: str, agent: str) -> dict:
    """Install the agent with its maker's own installer, in a terminal on the login node, so you watch it. Only
    in your home folder (~/.local/bin): no root. Then ~/.local/bin goes on your PATH in ~/.bashrc if it isn't."""
    s = hub().connected(cluster)
    a = _agent(agent)
    how = catalog.INSTALL.get(a.id)
    if not how:
        raise ValueError(f"HPC Hub doesn't know how to install {a.name}")
    return install_tab(s, a.id, f"Install {a.name}", install_script(a), tmux.AGENT_COLORS.get(a.id, ""))


@method("tools.ask_start", slow=True)
def ask_start(cluster: str, folder: str, out: str, prompt: str, agents: list[str], discuss: bool = False,
              profile: dict | None = None, remember: bool = False) -> dict:
    """One prompt to every agent picked (agents: ids); answers go to out. Waits for the node."""
    s = hub().connected(cluster)
    if not prompt.strip():
        raise ValueError("Write a prompt first")
    picked_agents = [_agent(x) for x in agents]
    if not picked_agents:
        raise ValueError("Pick at least one agent")
    folder, out = folder.strip() or "~", out.strip()
    if not out:
        raise ValueError("Say where the answers go")
    picked = _profile(s.cfg.profile, profile) if profile else None
    if picked and remember:
        s.cfg.profile = picked
        hub().save_clusters()
    if not s.allocation and _slurm(s):
        progress(cluster, f"Requesting a compute node for Ask all ({(picked or s.cfg.profile).summary()})…")
    node = _node(s, picked)
    if catalog.CLAUDE in picked_agents:  # nobody watches these runs: an older HPC Hub's broad list narrowed
        permissions.migrate_quietly(s.ssh)
    ask = ask_all.Ask(folder, out, prompt, [(a, getattr(s.cfg, a.id)) for a in picked_agents], bool(discuss))
    # named by its folder, not the prompt's first line: the title is on the tab's command line
    title = f"Ask all · {posixpath.basename(folder.rstrip('/')) or folder}"
    try:  # run.sh holds the prompt: on stdin, not on a command line, into a new private folder it names
        run_dir = remote_fs.pipe(s.ssh, ask_all.write_command(), [], ask_all.script(ask).encode()).strip()
    except remote_fs.FsError as e:
        raise RuntimeError(t("backend.agents.taskNotSent", error=str(e))) from e
    if not re.fullmatch(ask_all.RUN_DIR, run_dir):
        raise RuntimeError(t("backend.agents.taskNotSent", error=run_dir[-200:] or "no folder"))
    tab = _tab(s, node, f"hpchub-ask-{node.job_id}-{stamp()}", ask_all.command(run_dir), folder, title,
               tmux.AGENT_COLORS["ask"])
    return {**tab, "out": out}
