"""Upload and download between this computer and a cluster, with scp over the open connection. They show in
the same transfer list as the copies of files_copy.py."""

import os
import posixpath
import re
import shutil
import sys
from pathlib import Path

from ...core import config, downloads, stall, text
from ...files import local_clipboard, place, remote_fs, transfer
from ...files.status import size_text
from ..hub import hub
from ..server import method
from .files_copy import Transfer, emit, start
from .preferences import profiles_on

LOCAL_EVERY = 0.5  # seconds between reads of a download's size on disk
WINDOWS = sys.platform == "win32"
REMOTE_EVERY = 2.0  # seconds between asks for an upload's size on the cluster


def local_size(path: Path) -> int:
    """Bytes of a file, or of everything in a folder (links not followed); 0 if it is not there yet."""
    if not path.is_dir() or path.is_symlink():
        try:
            return path.lstat().st_size
        except OSError:  # quiet: not there yet, which 0 says
            return 0
    total = 0
    for root, _dirs, names in os.walk(path):
        for n in names:
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:  # quiet: gone meanwhile (a temp file); a progress count only
                pass
    return total


def free_name(folder: Path, name: str) -> Path:
    """folder/name, or "name (1).ext" and so on when that is taken: a download never overwrites."""
    target, n = folder / name, 1
    stem, ext = (name, "") if name.startswith(".") and name.count(".") == 1 else os.path.splitext(name)
    while target.exists() or target.is_symlink():
        target, n = folder / f"{stem} ({n}){ext}", n + 1
    return target


BAD_IN_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # not allowed in a file name on Windows, or a folder step
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str) -> str:
    """A name asked for, fit to be a file's name on Windows, macOS and Linux: no folder steps, no characters
    Windows refuses, no dots or spaces at either end (hidden, or cut by Windows); "" when nothing is left."""
    name = BAD_IN_NAME.sub("_", name).strip(". ")
    if name.split(".")[0].upper() in WINDOWS_DEVICES:  # Windows reads con.pdf as the console
        name = "_" + name
    return "" if name.strip("._ ") == "" else name


def own_name(name: str, windows: bool | None = None) -> str:
    """A file's name on the cluster as its name here, "" when it can't be one. On Windows a backslash, a colon or a
    device name in it would make the name a path out of the folder ("..\\..\\Startup\\x.bat", "C:x.bat"): anyone who
    can name a file in a shared folder chooses it, so there they become "_" (as safe_name does). Elsewhere a name
    from the cluster has no "/" and stays as it is (run_12:30.log), but never "." or ".."."""
    if WINDOWS if windows is None else windows:
        name = BAD_IN_NAME.sub("_", name).rstrip(". ")  # Windows cuts dots and spaces at the end itself
        if name.split(".")[0].upper() in WINDOWS_DEVICES:
            name = "_" + name
        return "" if name.strip(". ") == "" else name
    return "" if name in ("", ".", "..") or "/" in name or "\0" in name else name


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _scp(t: Transfer, argv: list[str], measure, every: float, base: int = 0, upload: str = "", log=None) -> None:
    """Run one scp; meanwhile done = base + measure(), every few seconds. upload: the name of what is uploaded,
    whose scp is stopped when no data moved for stall.STALL_LIMIT seconds (a dead connection never ends it)."""
    p = t.progress

    def moved(n: int) -> None:
        p.done = min(p.total, base + n) if p.total else base + n
        emit(t)
    code, err = stall.run(argv, measure, f"the upload of {upload}", every=every, cancelled=p.cancelled,
                          on_progress=moved, watch=bool(upload), log=log)
    if code and p.cancelled.is_set():
        raise RuntimeError(text.t("backend.files.cancelled"))
    if code:
        raise remote_fs.FsError(err.strip() or text.t("backend.files.copyFailed"))


@method("files.here_folder")
def here_folder(cluster: str) -> str:
    """Downloads/HPC Hub/<cluster>: where files land to be opened here."""
    return str(downloads.cluster_folder(cluster))


@method("files.open_here")
def open_here(path: str) -> str:
    """Open a file saved under Downloads/HPC Hub with this computer's app for it (or the default Chrome profile
    for an HTML page): "opened"; a file that can start a program is shown in its folder instead: "shown"."""
    app = config.load_app(config.APP_FILE)
    profile = app.browser_profile if profiles_on(app) else ""
    return downloads.open_here(path, profile=profile)


@method("files.open_page")
def open_page(path: str) -> None:
    """Open a page a terminal named (terminals.page fetched it under Downloads/HPC Hub/<cluster>/pages) in the
    browser: the default Chrome profile when one is set."""
    app = config.load_app(config.APP_FILE)
    downloads.open_page(path, profile=app.browser_profile if profiles_on(app) else "")


@method("files.show_here")
def show_here(path: str) -> None:
    """Show a file saved under Downloads/HPC Hub in this computer's file manager."""
    downloads.show_here(path)


@method("files.clipboard_text")
def clipboard_text() -> str:
    """The text on this computer's clipboard, for a paste the window could not read itself."""
    return local_clipboard.copied_text()


@method("files.copied_here")
def copied_here() -> list[str]:
    """Files and folders copied on this computer (in its file manager), to paste into a cluster folder."""
    return local_clipboard.copied_files()


@method("files.upload")
def upload(cluster: str, local_paths: list[str], remote_dir: str, answers: dict[str, str] | None = None) -> dict:
    """Copy files or folders from this computer into remote_dir; answers the transfer's id. answers: replace, keep
    (both) or skip for each name that is there already; one without an answer stops it before anything is sent."""
    s = hub().connected(cluster)
    paths = [Path(p) for p in local_paths]
    if not paths:
        raise ValueError(text.t("backend.files.pickSomethingToUpload"))
    missing = next((p for p in paths if not p.exists()), None)
    if missing:
        raise FileNotFoundError(text.t("backend.files.notThere", path=str(missing)))
    there = {x.name: x for x in place.taken(s.ssh, remote_fs.expand(s.ssh, remote_dir), [p.name for p in paths])}
    if open_ := [n for n in there if not (answers or {}).get(n)]:
        raise place.refused(open_)
    todo = []  # (path, what to do with what is there)
    for p in paths:
        answer = (answers or {}).get(p.name, "") if p.name in there else ""
        spot = place.decide(p.name, p.is_dir(), answer, there.get(p.name), lambda p=p: p.name)
        if not spot.skipped:
            todo.append((p, answer))
    left = [p.name for p in paths if p not in [q for q, _ in todo]]
    sizes = [local_size(p) for p, _ in todo]
    what = paths[0].name if len(paths) == 1 else text.tn("backend.files.items", len(paths))
    ssh = s.ssh

    def work(t: Transfer) -> None:
        p = t.progress
        p.total = sum(sizes)
        t.status = ""
        emit(t)
        t.note = text.t("backend.files.skipped", name=place.listed(left)) if left else ""
        if not todo:
            t.status = t.note
            return
        # each lands in a hidden folder first: a broken upload leaves no half file under a real name
        with place.Stage(ssh, remote_fs.expand(ssh, remote_dir)) as stage:
            for i, (path, answer) in enumerate(todo):
                if p.cancelled.is_set():
                    raise RuntimeError(text.t("backend.files.cancelled"))
                target = posixpath.join(stage.path, path.name)
                _scp(t, ssh.copy_argv(str(path), ":" + stage.path + "/"),
                     lambda target=target: transfer.arrived(ssh, target), REMOTE_EVERY, sum(sizes[:i]),
                     upload=path.name, log=getattr(ssh, "log", None))
                stage.place(path.name, answer)
                p.done = sum(sizes[:i + 1])
                emit(t)
        t.status = text.t("backend.files.doneSize", size=size_text(p.total))

    title = text.t("backend.files.uploadTitle", what=what, cluster=s.cfg.short_name, folder=remote_dir)
    return {"id": start(title, "laptop", work, name=what, local="upload").id}


@method("files.download")
def download(cluster: str, remote_path: str, local_dir: str, name: str = "") -> dict:
    """Copy a file or folder into local_dir (made if needed) under a free name (its own, or name when given: a
    paper's PDF comes as thesis.pdf); answers the transfer's id and where it lands."""
    s = hub().connected(cluster)
    folder = Path(local_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    name = safe_name(name) or own_name(posixpath.basename(remote_path.rstrip("/")))
    if not name:
        raise ValueError(text.t("backend.files.pickToDownload"))
    target = free_name(folder, name)
    ssh = s.ssh

    def work(t: Transfer) -> None:
        t.progress.total = transfer.total_size(ssh, remote_path)
        t.status = ""
        emit(t)
        try:
            _scp(t, ssh.copy_argv(":" + remote_path, str(target)), lambda: local_size(target), LOCAL_EVERY)
        except Exception:
            if t.progress.cancelled.is_set():  # no half files left behind
                _remove(target)
            raise
        t.progress.done = local_size(target)
        t.status = text.t("backend.files.doneSizeWhere", size=size_text(t.progress.done), path=str(target))

    t = start(text.t("backend.files.downloadTitle", name=name, cluster=s.cfg.short_name), "laptop", work, name=name,
              local="download")
    return {"id": t.id, "path": str(target)}
