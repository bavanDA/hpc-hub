"""Upload and download between this computer and a cluster, with scp over the open connection. They show in
the same transfer list as the copies of files_copy.py."""

import asyncio
import contextlib
import contextvars
import os
import posixpath
import secrets
import shutil
import threading
import time
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import TypeVar

from ...core import applog, config, downloads, stall, text
from ...core.file_names import BAD_IN_NAME, WINDOWS_DEVICES, here, own_name, shown_name  # noqa: F401 - own_name: tests
from ...core.ssh import REFUSED
from ...core.ssh_copy import Left, Mine, left_of, settle, take
from ...files import local_clipboard, place, remote_fs, transfer
from ...files.status import size_text
from ..hub import hub
from ..server import method
from .files_copy import Transfer, emit, start
from .preferences import profiles_on

T = TypeVar("T")
LOCAL_EVERY = 0.5  # seconds between reads of a download's size on disk
REMOTE_EVERY = 2.0  # seconds between asks for an upload's size on the cluster
NO_GET = "Unknown request get"  # an SSH keeper from before an update, which still holds the login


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


def safe_name(name: str) -> str:
    """A name asked for, fit to be a file's name on Windows, macOS and Linux: no folder steps, no characters
    Windows refuses, no dots or spaces at either end (hidden, or cut by Windows); "" when nothing is left."""
    name = BAD_IN_NAME.sub("_", name).strip(". ")
    if name.split(".")[0].upper() in WINDOWS_DEVICES:  # Windows reads con.pdf as the console
        name = "_" + name
    return "" if name.strip("._ ") == "" else name


def _remove(made: str, seconds: float = 5) -> None:
    """Take away a folder of a random name, which only this download knows, or a file. A copy that was stopped may still
    be ending: until it has, look again."""
    end = time.monotonic() + seconds
    while os.path.lexists(made):
        if os.path.isdir(made):
            shutil.rmtree(made, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.remove(made)
        if time.monotonic() > end:
            applog.note(f"files: {made} couldn't be taken away")
            return
        time.sleep(0.1)


AT_ONCE = 4  # downloads at the same time on one connection: a server allows about ten sessions, and the rest of the app
# needs some of them
_turns: "weakref.WeakKeyDictionary[object, threading.Semaphore]" = weakref.WeakKeyDictionary()
_turns_lock = threading.Lock()


@contextlib.contextmanager
def _turn(t: Transfer, ssh):
    """Wait until fewer than AT_ONCE downloads run on this connection."""
    with _turns_lock:
        turns = _turns.setdefault(ssh, threading.Semaphore(AT_ONCE))
    if not turns.acquire(blocking=False):
        t.status = text.t("backend.files.waitsForOthers")
        emit(t)
        while not turns.acquire(timeout=0.2):
            if t.progress.cancelled.is_set():
                raise RuntimeError(text.t("backend.files.cancelled"))
    try:
        yield
    finally:
        turns.release()


def _waits(t: Transfer, waits: bool) -> None:
    """Shows that it waits for a session on the cluster, or that it goes on; "Cancelling…" stays."""
    if t.progress.cancelled.is_set():
        return
    status = text.t("backend.files.waitsForSession") if waits else ""
    if t.status != status:
        t.status = status
        emit(t)


def _asked(t: Transfer, look: Callable[[], T]) -> T:
    """What look (which only reads on the cluster) answers. A cancel doesn't wait for it: the answer is dropped then."""
    answer: Future[T] = Future()

    def ask() -> None:
        try:
            answer.set_result(look())
        except BaseException as e:  # noqa: BLE001 - raised below, where it is waited for
            answer.set_exception(e)
    threading.Thread(target=contextvars.copy_context().run, args=(ask,), daemon=True, name=f"asks-{t.id}").start()
    while not t.progress.cancelled.is_set():
        with contextlib.suppress(FutureTimeout):
            answer.exception(0.1)
            return answer.result()
    raise RuntimeError(text.t("backend.files.cancelled"))


SESSION_WAIT = 600  # seconds a download waits for the server to take one more session, as the copy itself does


def _kind(t: Transfer, ssh, path: str) -> str:
    """transfer.kind, waiting while terminals and chats hold all the sessions the server allows."""
    end = time.monotonic() + SESSION_WAIT
    while True:
        try:
            return _asked(t, lambda: transfer.kind(ssh, path))
        except transfer.TransferError as e:
            if REFUSED not in str(e):
                raise
            if time.monotonic() > end:
                raise remote_fs.FsError(text.t("backend.files.noSession")) from e
        _waits(t, True)
        if t.progress.cancelled.wait(3):
            raise RuntimeError(text.t("backend.files.cancelled"))


class BrokeOff(remote_fs.FsError):
    """A copy program that ended with an error; left: what it had left out until then."""

    def __init__(self, why: str, left: Left):
        super().__init__(why)
        self.left = left


def _scp(t: Transfer, argv: list[str], measure, every: float, base: int = 0, upload: str = "", log=None,
         ask: bool = False) -> Left:
    """Run one scp; meanwhile done = base + measure(), every few seconds. upload: the name of what is uploaded,
    whose scp is stopped when no data moved for stall.STALL_LIMIT seconds (a dead connection never ends it). What it
    left out comes back."""
    p = t.progress

    def moved(n: int) -> None:
        p.done = min(p.total, base + n) if p.total else base + n
        emit(t)
    code, err = stall.run(argv, measure, f"the upload of {upload}", every=every, cancelled=p.cancelled,
                          on_progress=moved, watch=bool(upload), log=log, ask=ask,
                          on_wait=lambda waits: _waits(t, waits))
    if code and p.cancelled.is_set():
        raise RuntimeError(text.t("backend.files.cancelled"))
    left, err = left_of(err)
    if code:
        raise BrokeOff(err.strip() or text.t("backend.files.copyFailed"), left)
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


def _also(error: str, left: Left) -> str:
    """The error of a folder's download, and what became of the links in it: the page shows only the error."""
    said = [error]
    if left.followed_count:
        said.append(text.t("backend.files.alsoFollowed", links=place.listed(left.followed, left.followed_count)))
    if left.links_count:
        said.append(text.t("backend.files.alsoLeft", links=place.listed(left.links, left.links_count)))
    return ". ".join(said)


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
    ssh = s.ssh
    # the name is taken now, for this download alone, so the answer is true from here on. Until all of it is there
    # name.part is too: for a file it is what fills, beside a folder it is empty and says that the folder isn't finished
    target, part = take(str(folder), name)
    mine = Mine()  # the folder target; the copy itself takes away what it put into that

    def get(t: Transfer, is_folder: bool) -> Left:
        def run(argv: list[str], into: str, ask: bool = False) -> Left:
            return _scp(t, argv, lambda: local_size(Path(into)), LOCAL_EVERY, ask=ask)
        if hasattr(ssh, "get_argv"):
            into = target if is_folder else str(part)
            try:
                return run(ssh.get_argv(":" + remote_path, into), into, ask=True)
            except BrokeOff as e:
                if NO_GET not in str(e):
                    raise
        if not is_folder:
            return run(ssh.copy_argv(":" + remote_path, str(part)), part)
        # these don't tell what they made, and can leave half files: so into a folder of their own first
        own = str(folder / f"hpchub-{secrets.token_hex(6)}.part")
        try:
            left = run(ssh.copy_argv(":" + remote_path, own), own)
        except BaseException:
            _remove(own)
            raise
        try:
            os.rmdir(target)
            os.rename(own, target)
        except OSError as e:
            raise remote_fs.FsError(text.t("backend.files.wholeAsPart", path=own, error=e)) from e
        return left

    def fill(t: Transfer) -> Left:
        is_folder = _kind(t, ssh, remote_path) == "d"
        t.progress.total = _asked(t, lambda: transfer.total_size(ssh, remote_path))
        t.status = ""
        emit(t)
        if is_folder:
            try:
                os.mkdir(target)
            except FileExistsError as e:
                raise remote_fs.FsError(text.t("backend.files.cameMeanwhile", path=target)) from e
            mine.folder(target)
        else:
            part.hold()
        try:
            left = get(t, is_folder)
        except BrokeOff as e:  # the whole files are kept: it may be hours of copying
            if not is_folder or not any(names for _, _, names in os.walk(target)):
                raise
            raise remote_fs.FsError(_also(text.t("backend.files.brokeOff", error=e, path=target), e.left)) from e
        t.progress.done = local_size(Path(target if is_folder else part))
        if is_folder:
            mine.folders.clear()  # it stays, also when it is empty
            return left
        try:
            asyncio.run(settle(part, target))
        except OSError as e:
            part.kept = True
            raise remote_fs.FsError(text.t("backend.files.wholeAsPart", path=part, error=e) if part.ours()
                                    else text.t("backend.files.wholeMoved", path=part)) from e
        return left

    def clean() -> str:
        """Take away what is this download's own, once nothing fills it any more. What to say after Cancel when
        something stays."""
        what = target if mine.folders else part
        moved = not (mine.has(target) if mine.folders else part.ours())
        part.drop()
        part.close()
        mine.undo()
        if moved:
            return text.t("backend.files.cancelledMoved", path=what)
        return text.t("backend.files.cancelledKept", path=what) if mine.has(target) else ""

    def work(t: Transfer) -> None:
        try:
            with _turn(t, ssh):
                left = fill(t)
        except stall.StillEnding as e:
            late = e.proc
            threading.Thread(target=lambda: (late.wait(), clean()), daemon=True, name="download-ending").start()
            raise RuntimeError(text.t("backend.files.cancelled")) from e
        except BaseException as e:
            said = clean()
            if said and t.progress.cancelled.is_set() and not isinstance(e, remote_fs.FsError):
                raise RuntimeError(said) from e
            raise
        clean()
        t.note = _links(name, left)
        if left.failed_count:
            raise remote_fs.FsError(_also(text.tn(
                "backend.files.someNotRead", left.failed_count, error=left.why,
                names=place.listed(left.failed, left.failed_count), path=target), left))
        t.status = t.note or text.t("backend.files.doneSizeWhere", size=size_text(t.progress.done), path=target)

    t = start(text.t("backend.files.downloadTitle", name=name, cluster=s.cfg.short_name), "laptop", work, name=name,
              local="download")
    return {"id": t.id, "path": target}
