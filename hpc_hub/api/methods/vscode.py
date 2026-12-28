"""VS Code on a compute node: a batch job that runs a tunnel, opened in the app or the browser."""

import ntpath
import os
import re
import shutil
import subprocess
import sys
import threading

from ...compute import job_log, sbatch, slurm, vscode_job
from ...core import remote, ssh_bridge
from ...core.text import t
from ...files import remote_fs
from ...terminals import links, tmux
from ..hub import hub
from ..server import method
from .clusters import _profile
from .tools import progress

VSCODE_JOB = vscode_job.JOB_NAME
VSCODE_JOBS = [VSCODE_JOB, "vscode", "vs-code", "vscode_slurm.sh"]  # also your own scripts' jobs
TARGETS = ("desktop", "browser")
TUNNEL = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_submitting: dict[str, threading.Lock] = {}  # cluster -> held while a VS Code job is being submitted


@method("tools.vscode_find", slurm=True)
def vscode_find(cluster: str) -> dict:
    """Your VS Code job if one is pending or running, and its tunnel once it printed one."""
    s = hub().connected(cluster)
    job = slurm.find_job(s.ssh, VSCODE_JOBS)
    if not job:
        return {"job": None, "tunnel": ""}
    found = {"id": job.job_id, "node": job.node, "name": job.name, "resources": slurm.resources(s.ssh, job.job_id)}
    return {"job": found, "tunnel": links.tunnel_name(job_log.tunnel_link(s.ssh, job.job_id))}


def _follow(s, job_id: str) -> dict:
    return {"argv": s.ssh.argv(job_log.follow_log(job_id), tty=True), "job": job_id,
            "title": t("backend.vscode.tabTitle", cluster=s.cfg.name, job=job_id), "color": tmux.AGENT_COLORS["vscode"]}


@method("tools.vscode_start", slow=True, slurm=True)
def vscode_start(cluster: str, folder: str = "", target: str = "", job: str = "", replace_job: bool = False,
                 profile: dict | None = None, remember: bool = False, remember_folder: bool = False,
                 ask: bool | None = None) -> dict:
    """Open folder through the VS Code job's tunnel. job: the running one to use ({"open": ...} once its tunnel
    is known), or to stop first (replace_job). With none, submits one, unless you already have one (one VS Code
    job at a time). {"follow": ...} is the command line that shows the job's log; tools.vscode_status says how far
    it got. Every answer names the job."""
    s = hub().connected(cluster)
    v = s.cfg.vscode
    target = target or v.open_in
    if target not in TARGETS:
        raise ValueError(t("backend.vscode.openIn", target=target))
    if job and not job.isdigit():
        raise ValueError(t("backend.jobs.badIdWords"))
    picked = _profile(v.compute, profile) if profile else v.compute
    where = remote_fs.expand(s.ssh, folder.strip() or v.workdir)
    if ask is not None and ask != v.ask:
        v.ask = ask
        hub().save_clusters()
    if remember:
        v.open_in = target
        if not job or replace_job:
            v.compute = picked
        if remember_folder:
            v.workdir = folder.strip() or v.workdir
        hub().save_clusters()
    if job and not replace_job:
        tunnel = links.tunnel_name(job_log.tunnel_link(s.ssh, job))
        if tunnel:
            return {"open": vscode_open(tunnel, where, target), "folder": where, "target": target, "job": job}
        return {"follow": _follow(s, job), "folder": where, "target": target, "job": job}
    lock = _submitting.setdefault(cluster, threading.Lock())
    if not lock.acquire(blocking=False):
        raise RuntimeError(t("backend.vscode.submitting"))
    try:
        if job:
            progress(cluster, t("backend.vscode.stopping", job=job))
            slurm.cancel(s.ssh, job)
        elif running := slurm.find_job(s.ssh, VSCODE_JOBS):
            raise RuntimeError(t("backend.vscode.alreadyRunning", job=running.job_id))
        body = vscode_job.job_body(remote.cd_part(v.workdir), v.setup, v.command)
        job_id = sbatch.submit(s.ssh, s.fit(picked), VSCODE_JOB, body)
    finally:
        lock.release()
    s._log(f"Submitted VS Code job {job_id}")
    return {"follow": _follow(s, job_id), "folder": where, "target": target, "submitted": job_id, "job": job_id}


@method("tools.vscode_status", slurm=True)
def vscode_status(cluster: str, job: str) -> dict:
    """How far the VS Code job got (compute/vscode_job.py): phase queued, starting, login (with the GitHub code),
    ready (with its tunnel; installing while the VS Code server downloads on the node) or ended (problem says why).
    follow: the command line that shows its whole log."""
    if not job.isdigit():
        raise ValueError(t("backend.jobs.badIdWords"))
    s = hub().connected(cluster)
    got = vscode_job.status(job, s.ssh.run(vscode_job.status_command(job), timeout=30).stdout)
    return {**got, "follow": _follow(s, job)}


@method("tools.vscode_stop", slurm=True)
def vscode_stop(cluster: str, job: str) -> None:
    if not job.isdigit():
        raise ValueError(t("backend.jobs.badIdWords"))
    s = hub().connected(cluster)
    slurm.cancel(s.ssh, job)
    s._log(f"Stopped VS Code job {job}")


def _code_app() -> str:
    """The VS Code program to start here, or "". Windows: Code.exe itself (code.cmd can't be started by name, and
    cmd.exe would read & or % in a folder). macOS: the app's own code when "code" isn't on PATH."""
    found = shutil.which("code") or ""
    if sys.platform == "win32" or found.lower().endswith(".cmd"):
        places = [ntpath.join(ntpath.dirname(ntpath.dirname(found)), "Code.exe")] if found else []
        places += [ntpath.join(os.environ.get(var, ""), *rest, "Code.exe") for var, *rest in (
            ("LOCALAPPDATA", "Programs", "Microsoft VS Code"), ("ProgramFiles", "Microsoft VS Code"))
            if os.environ.get(var)]
        return next((p for p in places if os.path.isfile(p)), "")
    if not found and sys.platform == "darwin":
        app = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"
        found = app if os.path.isfile(app) else ""
    return found


@method("tools.vscode_open")
def vscode_open(tunnel: str, folder: str = "", target: str = "desktop") -> dict:
    """In the VS Code app when it is installed here, else in the browser."""
    if not TUNNEL.fullmatch(tunnel):
        raise ValueError(t("backend.vscode.badTunnel"))
    desktop, browser = links.tunnel_urls(tunnel, folder)
    app = _code_app() if target == "desktop" else ""
    if app:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([app, "--folder-uri", desktop], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, creationflags=flags,
                         env=ssh_bridge.clean_env())
        return {"app": True, "url": desktop, "missing": False}
    return {"app": False, "url": browser, "missing": target == "desktop"}


@method("tools.forward")
def forward(cluster: str, url: str, job: str = "", node: str = "") -> str:
    """A web server printed in a terminal or by the VS Code job (Jupyter, TensorBoard, a website's dev server...):
    forward its port to this computer, answer the local link (path and token kept). On the login node when there is
    no node. The forward listens on 127.0.0.1 here only, and lasts while the cluster is connected."""
    s = hub().connected(cluster)
    link = links.classify(url, node=node)
    if link.kind != links.LOCAL_WEB:
        raise ValueError(t("backend.vscode.notClusterLink"))
    if not node and job.isdigit():
        node = slurm.node_of(s.ssh, job)
    host = (node or "localhost") if link.host in links.LOCAL_HOSTS else link.host
    return links.local_url(link, s.ssh.forward(host, link.port))
