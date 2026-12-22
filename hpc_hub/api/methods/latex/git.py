from dataclasses import asdict

from ....core import text
from ....core.text import t
from ....latex import git
from ...hub import hub
from ...server import method


@method("latex.git_info")
def git_info(cluster: str, folder: str) -> dict:
    """root "" when the folder is not in a repository."""
    i = git.info(hub().connected(cluster).ssh, folder)
    return {"root": i.root, "branch": i.branch, "remotes": [{"name": n, "url": u} for n, u in i.remotes.items()],
            "changes": [{"status": c.status.strip(), "path": c.path, **({"old_path": c.old_path} if c.old_path else {})}
                        for c in i.changes],
            "history": [asdict(c) for c in i.history]}


@method("latex.git_commit")
def git_commit(cluster: str, folder: str, message: str, main: str = "") -> dict:
    """{output: git's, left_out: the new files builds made, which stayed out (git.commit_all), committed: False when
    nothing else was left to commit}."""
    if not message.strip():
        raise ValueError(t("backend.latex.git.writeMessage"))
    out = git.commit_all(hub().connected(cluster).ssh, folder, message.strip(), main)
    return {"output": out, "left_out": git.left_out(out), "committed": git.committed(out)}


@method("latex.git_commit_split")
def git_commit_split(cluster: str, folder: str, commits: list[dict], main: str = "") -> dict:
    """[{message, files}] in order; the last one takes everything left, so nothing stays behind but the files builds
    made that no commit names (left_out). commits: how many were made (not the last when only such files are left)."""
    if len(commits) < 2:
        raise ValueError(t("backend.latex.git.twoCommits"))
    ssh = hub().connected(cluster).ssh
    left: list[str] = []
    made = len(commits)
    for done, c in enumerate(commits):
        message = str(c.get("message", "")).strip()
        if not message:
            raise ValueError(t("backend.latex.git.needsMessage"))
        files = [str(p) for p in c.get("files") or []]
        try:
            if done == len(commits) - 1:
                out = git.commit_all(ssh, folder, message, main, files)
                left = git.left_out(out)
                made = done + git.committed(out)
            else:
                git.commit_paths(ssh, folder, message, files)
        except git.GitError as e:
            raise git.GitError(t("backend.latex.git.partlyCommitted", done=done, total=len(commits),
                                   error=text.message(e))) from e
    return {"commits": made, "left_out": left}


@method("latex.git_pull", slow=True)
def git_pull(cluster: str, folder: str) -> str:
    return git.pull(hub().connected(cluster).ssh, folder)


@method("latex.git_push", slow=True)
def git_push(cluster: str, folder: str) -> str:
    return git.push(hub().connected(cluster).ssh, folder)


@method("latex.git_show")
def git_show(cluster: str, folder: str, commit: str) -> str:
    return git.show(hub().connected(cluster).ssh, folder, commit)
