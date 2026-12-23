"""Until an ask's folder exists on the cluster its state lives here; after that the cluster is the
truth, so asks survive the app."""

import json
import shlex
import threading
from dataclasses import asdict, dataclass

from ...agents import ask_all, catalog, permissions
from ...code import asks
from ...core import applog, noted, remote
from ...core.text import message, t
from ...files import remote_fs
from ...terminals import tmux
from ..hub import hub
from ..server import method
from .tools import _node


@dataclass
class _Pending:
    ask: asks.Ask
    cluster: str
    state: str = "starting"
    why: str = ""
    cancelled: bool = False


_pending: dict[str, _Pending] = {}
_lock = threading.Lock()


def _agent(agent: str) -> catalog.Agent:
    if agent not in catalog.BY_ID:
        raise ValueError(t("backend.agents.noAgent", agent=agent))
    return catalog.BY_ID[agent]


def agent_command(a: catalog.Agent, settings) -> str:
    """The agent once, headless, with the prompt run.sh wrote. Claude answers JSON, which carries its chat id."""
    line = ask_all.headless(a, settings, asks.PROMPT)
    if a is catalog.CLAUDE:  # the run itself, which comes after the question whether it loads your settings
        head, _, end = line.rpartition(" -p --setting-sources ")
        line = f"{head} -p --output-format json --setting-sources {end}"
    return line


def tmux_line(a: asks.Ask) -> str:
    """Start run.sh on the node in its own tmux session (a login shell, so the agent's PATH is there)."""
    run = f"bash -ic {shlex.quote(asks.run_line(a))}"
    line = (f"if command -v tmux >/dev/null 2>&1; then {tmux.new_session(a.session, run)}; "
            f"else nohup {run} >/dev/null 2>&1 & fi")
    return tmux.on(a.node, line)


def _status(p: _Pending) -> dict:
    a = p.ask
    detail = p.why if p.state == "failed" and p.why else asks.detail(p.state, a.agent_name, a.path)
    return asdict(asks.Status(a.id, p.state, a.kind, a.agent, a.path, a.started, detail))


def _launch(p: _Pending, node: str) -> None:
    a, agent = p.ask, catalog.BY_ID[p.ask.agent]
    try:
        # inside the try: disconnected meanwhile ended the thread, and the ask's card said Starting for good
        s = hub().connected(p.cluster)
        settings = getattr(s.cfg, agent.id)
        if not remote.command_type(s.ssh, settings.command or agent.id):
            raise RuntimeError(t("backend.code.notInstalled", agent=agent.name, cluster=s.cfg.name))
        if not node:
            alloc = s.allocation
            if not (alloc and alloc.node) and getattr(s, "runs_slurm", True):  # a server without Slurm: there
                p.state = "waiting_for_node"
            node = alloc.node if alloc and alloc.node else _node(s, None).node
        if p.cancelled:
            p.state = "cancelled"
            return
        a.node = node
        if agent is catalog.CLAUDE:  # headless: an older HPC Hub's broad allow list narrowed first
            permissions.migrate_quietly(s.ssh)
        try:  # run.sh holds the prompt: on stdin
            remote_fs.pipe(s.ssh, asks.start_command(a, tmux_line(a)), [],
                           asks.script(a, agent_command(agent, settings)).encode(), timeout=60)
        except remote_fs.FsError as e:
            raise RuntimeError(str(e) or t("backend.code.agentNotStarted")) from e
    except Exception as e:  # noqa: BLE001 - shown on the ask's card, and in HPC Hub's log for a bug report
        applog.note(f"code: {p.cluster}: ask {a.id} didn't start: {type(e).__name__}: {e}")
        p.state, p.why = "failed", t("backend.code.didntStart", error=message(e))
        return
    with _lock:
        _pending.pop(a.id, None)  # the cluster has it now


@method("code.ask_start")
def ask_start(cluster: str, path: str, agent: str, kind: str, question: str = "", error_text: str = "",
              from_line: int = 0, to_line: int = 0, node: str = "") -> dict:
    """Ask agent about path (from_line..to_line, or the whole file) on the cluster. Answers the ask's status;
    follow it with code.ask_status, then read code.ask_result."""
    s = hub().connected(cluster)
    a = _agent(agent)
    if kind not in asks.KINDS:
        raise ValueError(t("backend.code.noKind", kind=kind))
    if not path.strip():
        raise ValueError(t("backend.code.openFile"))
    if kind == "free" and not question.strip():
        raise ValueError(t("backend.code.writeQuestion"))
    if kind == "fix" and not (question.strip() or error_text.strip()):
        raise ValueError(t("backend.code.pasteError"))
    from_line, to_line = max(0, int(from_line or 0)), max(0, int(to_line or 0))
    if to_line and to_line < from_line:
        from_line, to_line = to_line, from_line
    ask = asks.Ask(asks.new_id(), a.id, a.name, kind, path.strip(), question, error_text, from_line, to_line,
                   node.strip())
    p = _Pending(ask, s.cfg.id)
    with _lock:
        _pending[ask.id] = p
    threading.Thread(target=_launch, args=(p, ask.node), daemon=True).start()
    return _status(p)


def _fetch(cluster: str, ask_id: str) -> asks.Status | None:
    res = hub().connected(cluster).ssh.run(asks.list_command(ask_id=ask_id), timeout=30)
    found = asks.parse_list(res.stdout)
    return found[0] if found else None


@method("code.ask_status")
def ask_status(cluster: str, id: str) -> dict:  # noqa: A002 - the contract's name
    asks.check_id(id)
    with _lock:
        p = _pending.get(id)
    if p and p.cluster == cluster:
        return _status(p)
    st = _fetch(cluster, id)
    if not st:
        raise ValueError(t("backend.code.askGone"))
    return asdict(st)


@method("code.asks")
def list_asks(cluster: str) -> list[dict]:
    with _lock:
        mine = [_status(p) for p in _pending.values() if p.cluster == cluster]
    res = hub().connected(cluster).ssh.run(asks.list_command(), timeout=30)
    seen = {x["id"] for x in mine}
    theirs = [asdict(s) for s in asks.parse_list(res.stdout) if s.id not in seen]
    return sorted(mine + theirs, key=lambda x: x["started"], reverse=True)


@method("code.ask_result")
def ask_result(cluster: str, id: str) -> dict:  # noqa: A002
    """The answer (Markdown), each proposed file as full text with its base, and Claude's chat id to keep talking.
    put_back: files the agent changed in place, put back as they were and shown as proposals instead. left: those
    that changed after it was asked to stop, while it still ran. notes: what HPC Hub couldn't do."""
    s = hub().connected(cluster)
    res = s.ssh.run(asks.fetch_command(id), timeout=120)
    if res.returncode != 0 or not res.stdout.strip():
        raise ValueError(t("backend.code.noAnswer"))
    try:
        r = asks.parse_result(id, res.stdout.strip())
    except (ValueError, OSError, EOFError) as e:
        raise ValueError(t("backend.code.answerUnread", error=message(e))) from e
    return {"id": r.id, "answer": r.answer, "chat_id": r.chat_id, "put_back": r.put_back, "state": r.state,
            "left": r.left, "notes": r.notes, "folder": f"~/{asks.ROOT}/{r.id}",
            "files": [asdict(f) for f in r.files]}


@method("code.ask_cancel", slow=True)
def ask_cancel(cluster: str, id: str) -> dict:  # noqa: A002
    """Stop it. Files the agent touched are put back once all of it has ended. An answer means that it is stopped, or
    had ended; otherwise the error says what became of it."""
    asks.check_id(id)
    with _lock:
        p = _pending.get(id)
    if p and p.cluster == cluster:
        p.cancelled = True
        if p.state in ("starting", "waiting_for_node"):
            p.state = "cancelled"
        return _status(p)
    st = _fetch(cluster, id)
    if not st:
        raise ValueError(t("backend.code.askGone"))
    if st.state in asks.ENDED:  # its answer stays
        return asdict(st)
    s = hub().connected(cluster)
    node = _node_of(s, id)
    got = noted.ask(s.ssh, asks.cancel_command(id, there=bool(node)), timeout=60, node=node)
    if got.unreachable:
        there = s.ssh.on_login(noted.job_there_command(got.host), timeout=30).stdout.strip()
        if there != "jobs=":  # your job is still there, or Slurm didn't say: the agent may run on
            raise RuntimeError(t("backend.code.notReached", node=got.host))
        s.ssh.run(asks.give_up_command(id), timeout=30)
        now = _fetch(cluster, id)
        if now and now.state in ("done", "failed"):  # it ended by itself meanwhile
            return asdict(now)
        raise RuntimeError(t("backend.code.nodeGone", node=got.host))
    if not got.word:
        raise RuntimeError(t("backend.code.stopNoAnswer"))
    if got.word == noted.RUNNING:
        raise RuntimeError(t("backend.code.stillRuns", node=node or s.cfg.name))
    if got.word == noted.OLD:
        number = next((x[7:] for x in got.out.splitlines() if x.startswith("number=")), "").strip()
        applog.note(f"code: {cluster}: ask {id} was started by an earlier version, and its agent ({number}) couldn't "
                    "be told for certain, so it wasn't stopped")
        raise RuntimeError(t("backend.code.stopByHand", node=node or s.cfg.name, number=number))
    return asdict(_fetch(cluster, id) or st)


def _node_of(s, ask_id: str) -> str:
    res = s.ssh.run(f'cat "$HOME"/{asks.ROOT}/{asks.check_id(ask_id)}/meta.json 2>/dev/null', timeout=20)
    try:
        return str(json.loads(res.stdout).get("node", ""))
    except (ValueError, AttributeError):  # quiet: none yet (or not a dict): unknown, which "" says
        return ""
