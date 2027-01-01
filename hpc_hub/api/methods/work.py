"""The Tools window's Install, Update, Sign in and Sign out, all in the tool's row: tools.work_start begins one and
tools.work says how far it is. Agents, Lean and uv run in a hidden session on the login node (agents/work.py); GitHub's
CLI, and signing out, are the calls they always were (research.py), run here on a thread."""

import threading
import time
from dataclasses import asdict, dataclass, field

from ...agents import work
from ...core import applog
from ...core.text import t
from ...terminals import tmux
from ..hub import hub
from ..server import method
from . import research

GH_LOOK = 3  # seconds between two looks at GitHub's sign-in
PICKED = 4  # seconds a picked way to sign in may take before the choices come back
ARROW_WAIT = 3  # seconds its arrow may take to move before the pick is given up
SENT = 20  # seconds a pasted code may take before the box for it comes back
CODE_MAX = 4000


@dataclass
class Work:
    kind: str
    step: str = "run"  # run, signin, done, fail
    percent: int = -1  # no maker's installer tells
    lines: list[str] = field(default_factory=list)
    url: str = ""
    code: str = ""
    paste: bool = False
    choices: list[str] = field(default_factory=list)  # ways to sign in, one of which you pick
    waiting: bool = False
    error: str = ""


@dataclass
class Job:
    work: Work
    session: bool  # in a hidden session on the cluster, else on a thread here
    opened: bool = False
    picked: float = -1e9
    sent: float = -1e9
    looked: float = 0.0
    dropped: bool = False
    began: float = field(default_factory=time.monotonic)
    host: str = ""  # the login node its session is on


_jobs: dict[tuple[str, str], Job] = {}
_lock = threading.Lock()
# one thing at a time for each tool: a look never finds a session half started, nor ends a newer one
_busy: dict[tuple[str, str], threading.Lock] = {}


def _turn(cluster: str, tool: str) -> threading.Lock:
    with _lock:
        return _busy.setdefault((cluster, tool), threading.Lock())


def _host(s) -> str:
    res = s.ssh.on_login("hostname")
    return res.stdout.strip() if res.returncode == 0 else ""


def _fail(job: Job, why: str) -> None:
    job.work.step, job.work.error = "fail", why


def _gh_sign_in(cluster: str, job: Job) -> None:
    got = research.gh_login_start(cluster)
    w = job.work
    w.kind, w.url, w.code, w.step = "signin", got["url"], got["code"], "signin"


def _here(cluster: str, tool: str, kind: str, job: Job) -> None:
    try:
        if kind == "signout":
            if tool == "gh":
                research.gh_signout(cluster)
            else:
                research.agent_signout(cluster, tool)
        elif kind in ("install", "update"):
            research.gh_install(cluster)
        if kind in ("install", "signin") and not job.dropped:
            _gh_sign_in(cluster, job)
            if job.dropped:  # cancelled while GitHub was asked for the code
                with _turn(cluster, tool):
                    if (cluster, tool) not in _jobs:  # a newer sign-in is not this one's to end
                        research.gh_login_cancel(cluster)
        else:
            job.work.step = "done"
    except Exception as e:  # noqa: BLE001 - a thread's last net: the row says it
        applog.note(f"{cluster}: {kind} of {tool} failed: {type(e).__name__}")
        _fail(job, str(e))


@method("tools.work_start", slow=True)
def start(cluster: str, tool: str, kind: str) -> dict:
    """Begin it; one that still ran for this tool is given up first."""
    s = hub().connected(cluster)
    if kind not in work.KINDS or tool not in ("gh", *work.TOOLS) or \
            (tool in work.NO_LOGIN and kind in ("signin", "signout")) or (tool == "lean" and kind == "update"):
        raise ValueError(t("backend.research.notInstallable", tool=tool))
    in_session = tool != "gh" and kind != "signout"
    job = Job(Work(kind), in_session)
    with _turn(cluster, tool):
        old = _jobs.get((cluster, tool))
        if old:  # a stop that does not get through changes nothing: the old one is still what is known
            _drop(s, cluster, tool, old)
        _jobs[cluster, tool] = job
        if in_session:
            try:
                _begin(s, tool, kind, job)
            except BaseException:
                _jobs.pop((cluster, tool), None)
                raise
        else:
            threading.Thread(target=_here, args=(cluster, tool, kind, job), daemon=True).start()
    return {}


def _begin(s, tool: str, kind: str, job: Job) -> None:
    command = "" if tool in work.NO_LOGIN else getattr(s.cfg, tool).command
    try:
        tmux.run(s.ssh, work.start_line(tool, kind, command))
    except RuntimeError as e:
        if str(e) != t("backend.terminals.noTmux"):
            raise
        line = work.login(tool, command) if kind == "signin" else work.how(tool, kind)
        raise RuntimeError(t("backend.research.work.noTmux", command=line)) from e
    job.host = _host(s)


def _look_gh(cluster: str, job: Job) -> None:
    if job.work.step != "signin" or time.monotonic() - job.looked < GH_LOOK:
        return
    job.looked = time.monotonic()
    got = research.gh_login_poll(cluster)
    if got["state"] == "done":
        job.work.step = "done"
    elif got["state"] == "failed":
        _fail(job, got["message"])


def _look(s, tool: str, job: Job) -> None:
    res = tmux.read_on(s.ssh, "", work.read_line(tool))
    w = job.work
    if res.returncode != 0:
        # a connection that broke says nothing about the session, which goes on: asked again at the next look
        if not tmux.ENDED.search(res.stderr) and time.monotonic() - job.began < work.LONGEST + 60:
            return
        now = _host(s) if job.host else ""
        elsewhere = now and now != job.host  # signing in again reached another login node
        _fail(job, t("backend.research.work.elsewhere", host=job.host) if elsewhere
              else t("backend.research.work.gone"))
        return
    got = work.read(tool, res.stdout)
    if got["step"] == "signin":
        w.kind = "signin"  # an install goes on to it
    w.step, w.lines, w.url, w.code, w.paste = got["step"], got["lines"], got["url"], got["code"], got["paste"]
    w.choices = [] if time.monotonic() - job.picked < PICKED else got["choices"]
    if w.paste and time.monotonic() - job.sent < SENT:
        w.paste = False
    if w.step == "fail":
        w.error = (t("backend.research.work.signInFailed") if w.kind == "signin"
                   else t("backend.research.work.offline", name=s.cfg.name) if work.offline(w.lines)
                   else t("backend.research.work.failed"))
    if w.step in ("done", "fail"):
        tmux.run(s.ssh, work.end_line(tool))


@method("tools.work")
def look(cluster: str, tool: str) -> dict:
    job = _jobs.get((cluster, tool))
    if not job:
        return asdict(Work("install", step="fail", error=t("backend.research.work.gone")))
    turn = _turn(cluster, tool)
    if turn.acquire(blocking=False):  # else another look, or its start, is on its way: what was known
        try:
            if job.work.step in ("run", "signin") and _jobs.get((cluster, tool)) is job:
                if job.session:
                    _look(hub().connected(cluster), tool, job)
                else:
                    _look_gh(cluster, job)
        finally:
            turn.release()
    return {**asdict(job.work), "waiting": job.opened or time.monotonic() - job.sent < SENT}


def _drop(s, cluster: str, tool: str, job: Job) -> None:
    job.dropped = True
    if job.work.step not in ("run", "signin"):
        return
    if job.session:
        tmux.run(s.ssh, work.end_line(tool))
    elif job.work.step == "signin":
        research.gh_login_cancel(cluster)


@method("tools.work_cancel", slow=True)
def cancel(cluster: str, tool: str) -> dict:
    s = hub().connected(cluster)
    with _turn(cluster, tool):
        job = _jobs.pop((cluster, tool), None)
        if job:
            _drop(s, cluster, tool, job)
    return {}


@method("tools.work_opened")
def opened(cluster: str, tool: str) -> dict:
    """You opened the sign-in page: the row then says that it waits for you there."""
    if job := _jobs.get((cluster, tool)):
        job.opened = True
    return {}


@method("tools.work_pick", slow=True)
def pick(cluster: str, tool: str, choice: str) -> dict:
    """The way to sign in you picked, in the menu that waits for it. Its screen is read again before each key: they go
    only to a menu that has this choice, and Enter only once the arrow stands on it."""
    s = hub().connected(cluster)
    with _turn(cluster, tool):
        job = _jobs.get((cluster, tool))
        if not job or not job.session:
            raise RuntimeError(t("backend.research.work.gone"))
        if time.monotonic() - job.picked < PICKED:  # a second click: the first one is on its way
            return {}
        before, job.picked, job.work.choices = job.work.choices, time.monotonic(), []
        try:
            again = True  # a key can get lost, once
            for _ in range(work.MENU_MAX + 2):
                names, at = work.menu(tmux.read_on(s.ssh, "", work.read_line(tool)).stdout)
                if choice not in names:
                    raise RuntimeError(t("backend.research.work.gone"))
                to = names.index(choice)
                if to == at:
                    tmux.run(s.ssh, work.key_line(tool, "Enter"))
                    job.picked = time.monotonic()
                    return {}
                tmux.run(s.ssh, work.key_line(tool, "Down" if to > at else "Up"))
                # a slow screen still shows the old place: another key now would go one line too far
                until = time.monotonic() + ARROW_WAIT
                while work.menu(tmux.read_on(s.ssh, "", work.read_line(tool)).stdout) in ((names, at), ([], 0)):
                    if time.monotonic() > until:
                        if not again:
                            raise RuntimeError(t("backend.research.work.gone"))
                        again = False
                        break
                    time.sleep(0.2)
            raise RuntimeError(t("backend.research.work.gone"))
        except RuntimeError:
            job.picked, job.work.choices = -1e9, before
            raise


@method("tools.work_code")
def code(cluster: str, tool: str, code: str) -> dict:
    """The code the browser gave, typed into the sign-in that waits for it: through ssh's stdin, in no command line,
    and not kept."""
    s = hub().connected(cluster)
    code = code.strip()
    if not code or len(code) > CODE_MAX or not code.isprintable() or " " in code:
        raise ValueError(t("backend.research.work.notACode"))
    job = _jobs.get((cluster, tool))
    if not job or not job.session or not job.work.paste:
        raise RuntimeError(t("backend.research.work.gone"))
    tmux.run(s.ssh, tmux.send_text(work.SESSION + tool, code))
    job.sent, job.work.paste = time.monotonic(), False
    return {}
