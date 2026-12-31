"""Your open tabs kept on each cluster (terminals/workspace.py): every computer opens the same ones, and the
sessions that died with their compute node come back on a new one ("Bring back" in the Get a node window, Continue
on a dead tab). Bringing one back uses what Continue on an ended tab uses: chat.where finds the chat, and
tools.agent_start resumes it in its folder, with a first message only when you wrote one; a shell opens again in its
folder (terminals.command)."""

import json
import posixpath
import re
import subprocess
import threading

from ...agents import chat_view
from ...connect.session import say
from ...core.text import t
from ...files import remote_fs
from ...terminals import tmux
from ...terminals import workspace as ws
from ..hub import hub
from ..server import method
from . import chat as chat_methods
from . import terminals as terminal_methods
from . import tools as tool_methods

_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _lock(cluster: str) -> threading.Lock:
    """One change at a time to a cluster's file from this app (the app reads and saves it from several places)."""
    with _locks_lock:
        return _locks.setdefault(cluster, threading.Lock())


def _same(a: dict, b: dict) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _load(s) -> dict:
    """The tabs kept on the cluster. A file that can't be read is kept as a copy first, as the next change writes over
    it: no copy, RuntimeError (the file is left as it is). 2026-12-07: a torn file became an empty workspace and the
    next change saved only the new tab."""
    try:
        return ws.load(s.ssh)
    except ValueError as e:
        say(s, f"Terminals: your saved tabs couldn't be read: {e}")
        path = ws.FILE
        try:
            path = posixpath.join(remote_fs.home(s.ssh), ws.FILE.removeprefix("~/"))
            kept = remote_fs.keep_bad_copy(s.ssh, path)
        except (remote_fs.FsError, OSError, subprocess.SubprocessError) as why:
            raise RuntimeError(t("backend.sessions.tabsNoCopy", cluster=s.cfg.name, path=path,
                                 error=str(why))) from why
        say(s, t("backend.sessions.tabsKept", cluster=s.cfg.name, path=kept))
        return ws.empty()  # they start over


def look(ssh, data: dict, node: str = "") -> bool:
    """Look at each tab's session again (workspace.classify), and ask sacct about the jobs that just ended. node: the
    one in use, read too. Answers whether anything changed."""
    before = json.loads(json.dumps(data))
    places = sorted({x["node"] for x in data["tabs"] if x["state"] == ws.LIVE and x["node"]} - {node})
    listing = tmux.list_sessions(ssh, node, *places)
    alive = {x.name: {"node": x.node, "path": x.path} for x in listing.sessions}
    for job in ws.classify(data, alive, listing.read, listing.nodes):
        try:
            info = ws.job_info(ssh, job)
        except OSError:  # quiet: the job's facts are left out; asked again at the next look
            info = {}
        data["jobs"][job] = info or {"end": max((x["ended"] for x in data["tabs"] if x["job"] == job), default=0)}
    return not _same(before, data)


@method("workspace.read")
def read(cluster: str) -> dict:
    """The tabs kept on the cluster, each looked at again: live, ended (by itself) or gone (with its node). With what
    Bring back offers (the sessions that died with the last node) and the facts of the jobs that ended."""
    s = hub().connected(cluster)
    with _lock(cluster):
        data = _load(s)
        if data["tabs"] and look(s.ssh, data, s.allocation.node if s.allocation else ""):
            try:
                ws.save(s.ssh, data)
            except OSError:  # quiet: shown as it is; the next look saves it
                pass
    return ws.view(data)


@method("workspace.change")
def change(cluster: str, add: list[dict] | None = None, remove: list[str] | None = None, by: str = "") -> dict:
    """Tabs opened (or renamed) and closed on this computer: add [{session, kind, title, color, node, folder,
    replaces?}], remove [session]. Closing a tab takes it off every computer. by: this computer's own made-up id."""
    s = hub().connected(cluster)
    with _lock(cluster):
        data = ws.change(_load(s), add or [], remove or [], by)
        try:
            ws.save(s.ssh, data)
        except OSError as e:
            raise RuntimeError(t("backend.sessions.couldNotSave", error=str(e))) from e
    return ws.view(data)


def _label(title: str) -> str:
    """The tab's own name: "Claude · survey" gives "survey" (as app/src/components/terminals/continueChat.ts)."""
    return re.sub(r"^(Claude|ChatGPT|Antigravity|Cursor)\s*·\s*", "", title).strip()


@method("workspace.bring_back", slow=True)
def bring_back(cluster: str, session: str, message: str = "") -> dict:
    """One tab whose session died (or ended) as a new session: a Claude or ChatGPT chat resumed in its folder, then
    sent message (none when it is empty); a shell opened again in its folder, on a compute node if it had one. Both on
    the session's node, also a chat whose agent starts on a new node of its own: that node is the one you got for it.
    A tab whose agent saved no chat gets a new one there (new_chat: its folder), without the message. Answers the new
    session's command line, as terminals.command does. Waits for the node when there is none."""
    s = hub().connected(cluster)
    tab = next((x for x in _load(s)["tabs"] if x["session"] == session), None)
    if tab is None:
        raise RuntimeError(t("backend.sessions.notKept", title=session))
    if not ws.can_bring_back(session):
        raise RuntimeError(t("backend.sessions.cannotBringBack", title=tab["title"] or session))
    agent = ws.agent_of(session)
    message = " ".join(message.split())[:2000]
    if agent in ws.CONTINUE_AGENTS:
        try:
            at = chat_methods.where(cluster, session, tab["title"])
        except chat_view.NotSure:  # its chat may be there: the tab stays, to try again
            raise
        except chat_view.NotSaved:  # nothing said to it yet: the agent starts anew, and no "go on" is sent to it
            at = {"chat_id": "", "folder": ""}
        got = tool_methods.agent_start(cluster, agent, folder=at.get("folder") or tab["folder"],
                                       chat_id=at["chat_id"], label=_label(tab["title"]),
                                       task=message if at["chat_id"] else "", session_node=True)
        return got if at["chat_id"] else {**got, "new_chat": tab["folder"] or "~"}
    return terminal_methods.command(cluster, new={"name": tab["title"] or "Terminal", "color": tab["color"],
                                                  "folder": tab["folder"] or "~", "node": bool(tab["node"])})
