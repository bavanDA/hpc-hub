from dataclasses import asdict

from ...code import edit
from ...core import applog
from ...core.text import t
from ...files import remote_fs
from ..hub import hub
from ..server import method


def _path(ssh, path: str) -> str:
    return remote_fs.expand(ssh, path.strip())


_told: set[str] = set()  # the files whose notice may still be on the screen


def tell_cut(cluster: str, ssh, opened: edit.Opened) -> None:
    """A save of the file was killed while it wrote: say once where the text from before it is."""
    if opened.cut:
        about = f"{cluster}:{opened.path}"
        _told.add(about)
        where = t("backend.code.cutOn", path=opened.cut, node=opened.cut_on) if opened.cut_on else opened.cut
        hub().emit("notice", {"about": about, "message": t(
            "backend.code.cutSave", name=opened.path.rsplit("/", 1)[-1], path=where)})
        try:
            edit.told(ssh, opened.cut)
        except Exception as e:  # the file is open all the same: the next open says it again
            applog.note(f"A stopped save could not be marked as told ({type(e).__name__}: {e})")


def saved_whole(cluster: str, path: str) -> None:
    """The file was saved: its notice goes."""
    about = f"{cluster}:{path}"
    if about in _told:
        _told.discard(about)
        hub().emit("notice-over", {"about": about})


@method("code.open")
def open_file(cluster: str, path: str) -> dict:
    """The text and what saving it back needs (sha, line endings); read-only when it isn't UTF-8 or is too big."""
    ssh = hub().connected(cluster).ssh
    opened = edit.open_file(ssh, _path(ssh, path))
    tell_cut(cluster, ssh, opened)
    return {**asdict(opened), "path": path}


@method("code.save")
def save(cluster: str, path: str, text: str, base_sha: str, eol: str = "lf", force: bool = False) -> dict:
    """Saves only if the file still has base_sha (unless force); else answers the conflict."""
    ssh = hub().connected(cluster).ssh
    full = _path(ssh, path)
    done = edit.save(ssh, full, text, base_sha, "crlf" if eol == "crlf" else "lf", force)
    if done["saved"]:
        saved_whole(cluster, full)
    return done


@method("code.stat")
def stat(cluster: str, paths: list[str]) -> list[dict]:
    ssh = hub().connected(cluster).ssh
    full = {_path(ssh, p): p for p in paths}
    return [{**asdict(s), "path": full.get(s.path, s.path)} for s in edit.stat(ssh, list(full))]


@method("code.new_file")
def new_file(cluster: str, path: str, text: str = "") -> dict:
    ssh = hub().connected(cluster).ssh
    full = _path(ssh, path)
    edit.new_file(ssh, full, text)
    return {**asdict(edit.open_file(ssh, full)), "path": path}


@method("code.find_files")
def find_files(cluster: str, root: str, query: str = "") -> list[dict]:
    ssh = hub().connected(cluster).ssh
    return edit.find_files(ssh, _path(ssh, root or "~"), query)

