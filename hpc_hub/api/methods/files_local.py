"""Upload and download between this computer and a cluster, with scp over the open connection. They show in
the same transfer list as the copies of files_copy.py."""

import os
import posixpath
import shutil
import tempfile
import time
from pathlib import Path

from ...core import applog, config, downloads, stall, text
from ...core.file_names import BAD_IN_NAME, WINDOWS_DEVICES, here, own_name, shown_name  # noqa: F401 - own_name: tests
from ...core.ssh_copy import Left, left_of
from ...files import local_clipboard, place, remote_fs, transfer
from ...files.status import size_text
from ..hub import hub
from ..server import method
from .files_copy import Transfer, emit, start
from .preferences import profiles_on

LOCAL_EVERY = 0.5  # seconds between reads of a download's size on disk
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



def safe_name(name: str) -> str:
    """A name asked for, fit to be a file's name on Windows, macOS and Linux: no folder steps, no characters
    Windows refuses, no dots or spaces at either end (hidden, or cut by Windows); "" when nothing is left."""
    name = BAD_IN_NAME.sub("_", name).strip(". ")
    if name.split(".")[0].upper() in WINDOWS_DEVICES:  # Windows reads con.pdf as the console
        name = "_" + name
    return "" if name.strip("._ ") == "" else name


def _remove(folder: Path, seconds: float = 5) -> None:
    """Take a hidden folder away. A copy that was stopped may still be ending: until it has, look again."""
    end = time.monotonic() + seconds
    while folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
        if time.monotonic() > end:
            applog.note(f"files: {folder} couldn't be taken away")
            return
        time.sleep(0.1)


def _scp(t: Transfer, argv: list[str], measure, every: float, base: int = 0, upload: str = "", log=None) -> Left:
    """Run one scp; meanwhile done = base + measure(), every few seconds. upload: the name of what is uploaded,
    whose scp is stopped when no data moved for stall.STALL_LIMIT seconds (a dead connection never ends it). What it
    left out comes back."""
    p = t.progress

    def moved(n: int) -> None:
        p.done = min(p.total, base + n) if p.total else base + n
        emit(t)
    code, err = stall.run(argv, measure, f"the upload of {upload}", every=every, cancelled=p.cancelled,
                          on_progress=moved, watch=bool(upload), log=log)
    if code and p.cancelled.is_set():
        raise RuntimeError(text.t("backend.files.cancelled"))
    left, err = left_of(err)
    if code:
        raise remote_fs.FsError(err.strip() or text.t("backend.files.copyFailed"))
    return left


def _links(name: str, left: Left) -> str:
    """What to say about the links in a copied folder: what they brought along from elsewhere, and what they didn't."""
    name, said = shown_name(name), []
    if left.followed_count:
        said.append(text.tn("backend.files.followedLinks", left.followed_count, name=name,
                            links=place.listed(left.followed, left.followed_count)))
    if left.links_count:
        said.append(text.tn("backend.files.leftLinks", left.links_count, name=name,
                            links=place.listed(left.links, left.links_count)))
    return said[0] if len(said) == 1 else ". ".join(said)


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
                got = _scp(t, ssh.copy_argv(str(path), ":" + stage.path + "/"),
                     lambda target=target: transfer.arrived(ssh, target), REMOTE_EVERY, sum(sizes[:i]),
                     upload=path.name, log=getattr(ssh, "log", None))
                stage.place(path.name, answer)
                if said := _links(path.name, got):
                    t.note = ". ".join(x for x in (t.note, said) if x)
                p.done = sum(sizes[:i + 1])
                emit(t)
        t.status = t.note or text.t("backend.files.doneSize", size=size_text(p.total))

    title = text.t("backend.files.uploadTitle", what=what, cluster=s.cfg.short_name, folder=remote_dir)
    return {"id": start(title, "laptop", work, name=what, local="upload").id}


@method("files.download")
def download(cluster: str, remote_path: str, local_dir: str, name: str = "") -> dict:
    """Copy a file or folder into local_dir (made if needed) under a free name (its own, or name when given: a
    paper's PDF comes as thesis.pdf); answers the transfer's id and where it lands."""
    s = hub().connected(cluster)
    folder = Path(local_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    name = safe_name(name) or here(posixpath.basename(remote_path.rstrip("/")))
    if not name:
        raise ValueError(text.t("backend.files.pickToDownload"))
    target = free_name(folder, name)
    ssh = s.ssh

    def work(t: Transfer) -> None:
        t.progress.total = transfer.total_size(ssh, remote_path)
        t.status = ""
        emit(t)
        # it lands in a hidden folder first: nothing half-made ever has a real name
        aside = Path(tempfile.mkdtemp(prefix=".hpchub-new-", dir=folder))
        got = aside / name

        def finish() -> Path:
            to = free_name(folder, name)
            os.rename(got, to)
            return to
        try:
            try:
                left = _scp(t, ssh.copy_argv(":" + remote_path, str(got)), lambda: local_size(got), LOCAL_EVERY)
            except remote_fs.FsError as e:  # it broke off; its whole files are kept: it may be hours of copying
                if not getattr(ssh, "keeps_whole_files", False) or not got.is_dir() or not local_size(got):
                    raise
                raise remote_fs.FsError(text.t("backend.files.brokeOff", error=e, path=str(finish()))) from e
            t.progress.done = local_size(got)
            to = finish()
        finally:
            _remove(aside)
        t.note = _links(name, left)
        if left.failed_count:
            raise remote_fs.FsError(text.tn("backend.files.someNotRead", left.failed_count, error=left.why,
                                            names=place.listed(left.failed, left.failed_count), path=str(to)))
        t.status = t.note or text.t("backend.files.doneSizeWhere", size=size_text(t.progress.done), path=str(to))

    t = start(text.t("backend.files.downloadTitle", name=name, cluster=s.cfg.short_name), "laptop", work, name=name,
              local="download")
    return {"id": t.id, "path": str(target)}
