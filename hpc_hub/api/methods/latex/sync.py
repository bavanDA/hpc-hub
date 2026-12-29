from ....latex import sync
from ...hub import hub
from ...server import method
from . import jobs


@method("latex.git_sync")
def git_sync(cluster: str, folder: str, push: bool = True, to: str = "") -> dict:
    """Push, or Get the latest with push False; always pulls first. to (own or upstream): where a branch that
    follows one with another name goes; without it that push ends as a push-where error."""
    ssh = hub().connected(cluster).ssh
    return jobs.run("push" if push else "pull", cluster, folder,
                    lambda step: sync.start(ssh, folder, bool(push), step, str(to)))


@method("latex.git_sync_state")
def git_sync_state(cluster: str, folder: str) -> dict | None:
    """With running: the id of a push or update that still runs, whose events tell the rest."""
    st = sync.status(hub().connected(cluster).ssh, folder)
    return st and {**st, "running": jobs.running(cluster, folder)}


@method("latex.git_settle")
def git_settle(cluster: str, folder: str, path: str, picks: list[dict]) -> dict | None:
    with jobs.alone("push", cluster, folder):
        return sync.settle(hub().connected(cluster).ssh, folder, path, picks)


@method("latex.git_sync_continue")
def git_sync_continue(cluster: str, folder: str) -> dict:
    ssh = hub().connected(cluster).ssh
    st = sync.load(ssh, folder)
    kind = "push" if not st or st.get("push") else "pull"
    return jobs.run(kind, cluster, folder, lambda step: sync.go_on(ssh, folder, step))


@method("latex.git_sync_stop")
def git_sync_stop(cluster: str, folder: str) -> dict:
    with jobs.alone("push", cluster, folder):
        return sync.stop(hub().connected(cluster).ssh, folder)
