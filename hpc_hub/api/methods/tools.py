"""The agents and Ask all on a compute node. Starting one answers the argv of a terminal tab, like
terminals.command. Getting a node can take a while: the call waits for it and reports in `tools-progress` events."""

import posixpath
import re
import secrets
import shlex
import subprocess
import uuid
from concurrent.futures import Future
from dataclasses import asdict, replace

from ...agents import ask_all, catalog, chat_agents, chat_agy, chat_cache, chat_view, key_relay, notes, permissions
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
from . import agent_keys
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
                         "key_here": c.key_here, "key_dollars": c.key_dollars, "key_hours": c.key_hours,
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
                profile: dict | None = None, session_node: bool = False, key: dict | None = None) -> dict:
    """Start (or resume chat_id) the agent in folder on a compute node; saves the choices first.
    key: Claude with the API key that stays on this computer (agent_keys.limits), None = as the chat had it, and
    never for a new chat.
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
    if key is not None and a is catalog.CLAUDE:
        agent_keys.limits(c, key)
    # only what you picked for this chat: the key is billed by use, so no other start may take it by itself
    key_here = a is catalog.CLAUDE and (c.key_here if key is not None else bool(chat_id) and agent_keys.had(s, chat_id))
    if key_here:
        agent_keys.check()
    if new_node is not None:
        c.new_node = bool(new_node)
    if remote_control is not None:
        c.remote = bool(remote_control)
    if picked:
        c.compute = picked
    if not chat_id and not session_node:  # the folder you chose, not one a session came back in
        c.workdir = folder
    hub().save_clusters()

    progress(cluster, f"Checking {a.name} on {s.cfg.name}…")
    run_as = _runnable(s, a, c)
    if key_here:  # remote control needs a claude.ai sign-in, which this start doesn't use
        run_as = replace(run_as, remote=False)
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
            permissions.set_remote(s.ssh, a.remote_setting, run_as.remote)
        except OSError as e:  # quiet: said in the progress the window shows
            progress(cluster, f"Could not set remote control: {e}")
    # a new Claude or Cursor chat gets its id now: the tmux name ends in its start, so the Chat view finds its file
    session_id = str(uuid.uuid4()) if a in (catalog.CLAUDE, catalog.CURSOR) and not chat_id else ""
    # agy picks its chat's id itself: its tab gets a tag of its own, which names its log (agents/chat_agy.py)
    new = secrets.token_hex(4) if a is catalog.AGY else tmux.stamp()
    tag = (chat_id or session_id)[:8] or new  # one tmux session per chat
    while label.strip().startswith(f"{a.name} · "):  # a chat saved under its tab's title: "Claude · Claude · survey"
        label = label.strip().removeprefix(f"{a.name} · ")
    title = f"{a.name} · {label.strip() or posixpath.basename(folder.rstrip('/')) or folder}"
    line = catalog.command(a, run_as, chat_id, _task_file(s, task), session_id, tag if a is catalog.AGY else "")
    name = f"hpchub-{a.id}-{node.job_id}-{tag}"
    if key_here:
        # the chat's tab still runs: this only opens it again, and its Claude keeps the pass it has
        if not (chat_id and tmux.runs(s.ssh, name, node.node)):
            progress(cluster, t("backend.agentKey.linking", cluster=s.cfg.name))
            agent_keys.give(s, cluster, node.node, name, title, c)
            line = key_relay.claude_env(name) + line
    elif a is catalog.CLAUDE and chat_id and not tmux.runs(s.ssh, name, node.node):
        agent_keys.not_here(s, chat_id)
    return _tab(s, node, name, line, folder, title,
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
                       r"|^hpchub-(codex)-(?:\d+-|host-)?(?:[0-9a-f]{8}|\d{6})(?:[0-9a-f]{4})?$")


def restart_line(a: catalog.Agent, run_as, session: str, node: str, chat_id: str, folder: str,
                 key_here: bool = False) -> str:
    """The shell line that starts the agent again in its tab's own tmux session (the pane's program, the agent, hung
    or not, or the shell it left, is ended and replaced): with chat_id, resumed in folder with its own resume option
    (catalog.command); without, the pane's first command again, so a chat nothing was saved in yet starts as it did."""
    target = shlex.quote(f"={session}:")
    if not chat_id:
        return tmux.on(node, f"tmux respawn-pane -k -t {target}")
    tag = chat_agy.tag_of(session) if a is catalog.AGY else ""  # agy logs to the same file the Chat view reads
    line = (key_relay.claude_env(session) if key_here else "") + catalog.command(a, run_as, chat_id, tag=tag)
    return tmux.on(node, f"tmux respawn-pane -k -t {target} {shlex.quote(remote.node_shell(folder or '~', line))}")


@method("tools.agent_restart", slow=True)
def agent_restart(cluster: str, session: str, node: str = "", title: str = "", force: bool = False) -> dict:
    """Restart: the agent of a tab started again in the tab's own session on its node, going on with the same chat
    (chat.where finds it; each agent's resume option takes it). For an agent that exited or hung as much as for one
    that runs. Only a tab HPC Hub started an agent in (its tmux name says so): no job and no other session is
    touched. While the agent replies, nothing happens unless force (you said the reply may stop): {busy: true}."""
    m = AGENT_TAB.fullmatch(session)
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
    key_here = a is catalog.CLAUDE and agent_keys.has(s, session)
    if key_here:  # a new pass: the old one may be used up, or went with an HPC Hub that closed
        run_as = replace(run_as, remote=False)
        agent_keys.give(s, cluster, node, session, title or session, run_as)
    tmux.run(s.ssh, restart_line(a, run_as, session, node, chat_id, folder, key_here))
    chat_methods.forget(session)
    chat_methods.no_key(session)
    hub().log(s, f"Restarted {a.name} in {session}" + (" (same chat)" if chat_id else " (new start)"))
    return {"restarted": True, "resumed": bool(chat_id)}


def _default_command(a: catalog.Agent) -> str:
    from ...core.cluster_settings import ClusterConfig
    return getattr(ClusterConfig(id="x", name="x"), a.id).command or a.id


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
        printed = remote_fs.pipe(s.ssh, ask_all.write_command(), [], ask_all.script(ask).encode())
    except remote_fs.FsError as e:
        raise RuntimeError(t("backend.agents.taskNotSent", error=str(e))) from e
    run_dir = ask_all.run_dir_in(printed)
    if not run_dir:
        raise RuntimeError(t("backend.agents.taskNotSent", error=printed.strip()[-200:] or "no folder"))
    tab = _tab(s, node, f"hpchub-ask-{node.job_id}-{tmux.stamp()}", ask_all.command(run_dir), folder, title,
               tmux.AGENT_COLORS["ask"])
    return {**tab, "out": out}
