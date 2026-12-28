"""Uploads and downloads over SFTP: a file, or a folder with all that is in it (AsyncSshMaster._bridge_copy).

Links: this computer may not know links, and a link to /project/... means nothing here, so a link is followed and what
it points to is copied, wherever that is. One that led out of the folder is named in what copy() answers, with where it
led. Not copied, but named too, so the page never says all of it came over: a link that points to nothing, a link back
to a folder it is in (it would never end), and what is no file at all (a socket, a pipe). A file on the cluster that
can't be read doesn't stop the others either; it is in `failed`, and the download ends as an error that says which.

What comes down fills under a name that ends in .part and gets its own name when it is whole (take, settle), so a name
without .part is a whole file however the copy ended, a kill included. One that isn't finished when a copy ends in any
other way is taken away.

A download takes away only what it made itself (Part, Mine). Names don't tell: a person can put files into the folder,
rename it, or start the same download again while this one ends. So each file and folder is looked at again first."""

import asyncio
import contextlib
import errno
import hashlib
import itertools
import json
import os
import posixpath
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field

import asyncssh
from asyncssh import constants

from .file_names import here, raw, text
from .text import t

MARK = "HPCHUB-LEFT "  # starts the line on the copy program's stderr that says what stayed behind
NAMED = 20  # names of each kind that go over; the rest are counted
AT_ONCE = 4  # files copied at the same time
DEEP = 200  # folders in folders that are copied; each takes a level of Python's stack, which ends at 1000
GONE = (asyncssh.SFTPNoConnection, asyncssh.SFTPConnectionLost)  # the connection's end, not one file's trouble


@dataclass
class Left:
    """What a copy left out, by its path in what was copied."""
    links: list[str] = field(default_factory=list)  # to nothing, back to a folder around them, or no file at all
    failed: list[str] = field(default_factory=list)  # couldn't be read
    why: str = ""  # the first failure
    followed: list[str] = field(default_factory=list)  # "link → where it leads": out of the folder, and copied
    links_count: int = 0
    failed_count: int = 0
    followed_count: int = 0

    def follow(self, name: str, to: str) -> None:
        self.followed_count += 1
        if len(self.followed) < NAMED:
            self.followed.append(f"{name} → {to}")

    def link(self, name: str) -> None:
        self.links_count += 1
        if len(self.links) < NAMED:
            self.links.append(name)

    def fail(self, name: str, why: object) -> None:
        self.failed_count += 1
        self.why = self.why or str(why)
        if len(self.failed) < NAMED:
            self.failed.append(name)

    def line(self) -> str:
        """For stderr; "" when all came over."""
        return f"{MARK}{json.dumps(asdict(self))}\n" if (self.links_count or self.failed_count
                                                            or self.followed_count) else ""


def left_of(err: str) -> tuple[Left, str]:
    """(what stayed behind, the rest of the stderr) of a copy program."""
    left, rest = Left(), []
    for line in err.splitlines():
        if line.startswith(MARK):
            left = Left(**json.loads(line.removeprefix(MARK)))
        else:
            rest.append(line)
    return left, "\n".join(rest)


def _id(st: os.stat_result) -> tuple[int, int]:
    return st.st_dev, st.st_ino


def _stamp(st: os.stat_result) -> tuple[int, ...]:
    """Which file it is, and that nobody wrote to it since: a disk gives the number of a deleted file to a new one."""
    return *_id(st), st.st_size, st.st_mtime_ns


def _look(path: str, what: Callable) -> tuple[int, ...] | None:
    try:
        return what(os.lstat(path))
    except OSError:  # quiet: it isn't there, so it isn't ours
        return None


class Part(str):
    """The path of a .part file, made here for one download, that knows the file itself."""

    def __new__(cls, path: str):
        self = super().__new__(cls, path)
        open(path, "xb").close()
        self._made, self._fd, self._held, self.kept = _look(path, _stamp), None, False, False
        return self

    def hold(self) -> None:
        """Before it fills. It is kept open, so no new file can get its number. Not on Windows: there numbers aren't
        given again, and an open file couldn't get its name."""
        if not self.ours():
            raise FileNotFoundError(errno.ENOENT, t("backend.files.partGone"), str(self))
        if os.name != "nt":
            self._fd = os.open(self, os.O_RDWR)
            if _id(os.fstat(self._fd)) != self._made[:2]:  # another took its place just now
                self.close()
                self._made = None
                raise FileNotFoundError(errno.ENOENT, t("backend.files.partGone"), str(self))
        self._held = True

    def open_as(self) -> str:
        """The path to write it by: the open file itself, so nothing is made anew under its name when a person renamed
        the folder it is in."""
        path = f"/dev/fd/{self._fd}"
        return path if self._fd is not None and os.path.exists(path) else str(self)

    def ours(self) -> bool:
        """Whether that name is still this very file. Asked of the open file: a disk (FAT) may give a file another
        number once there is something in it."""
        if self._fd is not None:
            return _look(self, _id) == _id(os.fstat(self._fd))
        return self._made is not None and (_look(self, _id) == self._made[:2] if self._held
                                           else _look(self, _stamp) == self._made)

    def stamp(self) -> tuple[int, ...] | None:
        return _look(self, _stamp) if self._fd is None else _stamp(os.fstat(self._fd))

    def drop(self) -> None:
        if not self.kept and self.ours():
            _drop(self)

    def close(self) -> None:
        if self._fd is not None:
            self._made = _stamp(os.fstat(self._fd))
            os.close(self._fd)
        self._fd = None


class Mine:
    """The whole files and the folders one download made here."""

    def __init__(self):
        self.files: list[tuple[str, tuple | None]] = []
        self.folders: list[tuple[str, tuple | None]] = []

    def folder(self, path: str) -> None:
        self.folders.append((path, _look(path, _id)))

    def has(self, path: str) -> bool:
        """Whether the folder path is still the one made here."""
        return any(p == path and made and _look(p, _id) == made for p, made in self.folders)

    def undo(self) -> None:
        """Take them away, once nothing writes to them any more: files that nobody changed, then empty folders."""
        for path, made in self.files:
            if made and _look(path, _stamp) == made:
                _drop(path)
        for path, _ in reversed(self.folders):
            if self.has(path):
                with contextlib.suppress(OSError):  # something else is in it
                    os.rmdir(path)


KINDS = {constants.FILEXFER_TYPE_DIRECTORY: "d", constants.FILEXFER_TYPE_REGULAR: "f",
         constants.FILEXFER_TYPE_SYMLINK: "l", constants.FILEXFER_TYPE_UNKNOWN: "f"}


class _Cluster:
    """The cluster's files; paths are bytes."""

    def __init__(self, sftp):
        self.sftp = sftp

    async def list(self, path: bytes) -> list[tuple[bytes, str]]:
        return [(e.filename, KINDS.get(e.attrs.type, "")) async for e in self.sftp.scandir(path)
                if e.filename not in (b".", b"..")]

    async def kind(self, path: bytes) -> str:
        """What a path is, links followed."""
        return KINDS.get((await self.sftp.stat(path)).type, "")

    async def real(self, path: bytes) -> bytes:
        return await self.sftp.realpath(path)

    join = staticmethod(posixpath.join)
    sep = b"/"


class _Here:
    """This computer's files; paths are str."""

    async def list(self, path: str) -> list[tuple[str, str]]:
        with os.scandir(path) as found:
            return [(e.name, "l" if e.is_symlink() or getattr(e, "is_junction", bool)() else "d" if e.is_dir()
                     else "f" if e.is_file() else "") for e in found]

    async def kind(self, path: str) -> str:
        os.stat(path)
        return "d" if os.path.isdir(path) else "f" if os.path.isfile(path) else ""

    async def real(self, path: str) -> str:
        return os.path.realpath(path)

    join = staticmethod(os.path.join)
    sep = os.sep


async def copy(sftp, src: str, dst: str, upload: bool, moved: Callable, left: Left | None = None,
               mine: Mine | None = None) -> Left:
    """src into dst: with upload a path here into a folder on the cluster (dst ends with /) or to that path, else a path
    there to a path here. moved(source, target, done, total) as asyncssh's progress_handler. left: filled as it goes, so
    it can be read when the copy breaks off. mine: dst is there already, made for this download alone by the caller, who
    takes it away too: a folder to fill, or the empty .part file for a file. What is made in it is put into mine."""
    made, mine = mine is not None, mine or Mine()
    source = _Here() if upload else _Cluster(sftp)
    top = src if upload else raw(src)
    if upload:
        target = raw(dst)
        if dst.endswith("/") or await sftp.isdir(target):
            target = posixpath.join(target, raw(os.path.basename(src.rstrip("/\\"))))
    else:
        target = dst
        if not made and os.path.isdir(dst):
            target = os.path.join(dst, here(posixpath.basename(src.rstrip("/"))) or "_")
    left, room = left or Left(), asyncio.Semaphore(AT_ONCE)

    async def one(path, into, entry, name: str, others: Collection[str]) -> None:
        async with room:
            if upload:  # when the cluster takes no more it ends: nothing of an upload is kept
                await sftp.put(path, posixpath.join(into, raw(entry)), follow_symlinks=True, progress_handler=moved)
                return
            try:
                to, part = take(into, _name(entry), others)
            except OSError as e:
                if e.errno != errno.ENAMETOOLONG:
                    raise
                left.fail(_short(name), t("backend.files.tooDeep"))
                return
            try:
                part.hold()
                await sftp.get(path, part.open_as(), follow_symlinks=True, progress_handler=moved)
                where, whole = str(part), part.stamp()
                try:
                    await settle(part, to, WAITS if left.failed_count < NAMED else ())
                    where = to
                except OSError as e:  # it stays, whole, as .part
                    left.fail(name, t("backend.files.stillPart", part=os.path.basename(part), error=e) if part.ours()
                              else t("backend.files.wholeMoved", path=os.path.basename(part)))
                finally:
                    mine.files.append((where, whole))
            except BaseException as e:
                part.drop()
                if isinstance(e, GONE) or not isinstance(e, asyncssh.SFTPError):
                    raise
                left.fail(name, e)
            finally:
                part.close()

    async def folder(path, to, name: str, around: list) -> None:
        """around: the real path of each folder being copied, from the top to this one."""
        try:
            found = await source.list(path)
        except GONE:
            raise
        except (asyncssh.SFTPError, OSError) as e:
            if upload or not name:
                raise
            left.fail(name, e)
            return
        jobs, others = [], set() if upload else {_name(entry).casefold() for entry, _ in found}
        for entry, kind in found:
            inner = source.join(path, entry)
            shown = posixpath.join(name, entry if upload else text(entry))
            real = source.join(around[-1], entry)
            if kind == "l":
                try:
                    kind = await source.kind(inner)
                    real = await source.real(inner)
                except GONE:
                    raise
                except (asyncssh.SFTPError, OSError):  # quiet: a link to nothing (or in a circle), named in the answer
                    kind = ""
                if kind == "d" and any(_inside(a, real, source.sep) for a in around):
                    kind = ""
                if kind and not _inside(real, around[0], source.sep):
                    left.follow(shown, real if upload else text(real))
            if kind == "d":
                try:
                    inside = await make_folder(to, entry) if len(around) < DEEP else ""
                except OSError as e:
                    if upload or e.errno != errno.ENAMETOOLONG:
                        raise
                    inside = ""
                if inside:
                    await folder(inner, inside, shown, [*around, real])
                elif upload:
                    raise ValueError(f"{_short(shown)}: {t('backend.files.tooDeep')}")
                else:
                    left.fail(_short(shown), t("backend.files.tooDeep"))
            elif kind == "f":
                jobs.append((inner, to, entry, shown, others))
            else:
                left.link(shown)
        await _all([one(*j) for j in jobs])

    async def make_folder(into, entry):
        if upload:
            made = posixpath.join(into, raw(entry))
            await sftp.mkdir(made)
            return made
        for path in _names(into, _name(entry)):
            try:
                os.mkdir(path)
                mine.folder(path)
                return path
            except FileExistsError:  # quiet: the next name is tried
                pass

    if not (os.path.isdir(top) if upload else await source.kind(top) == "d"):
        part = None
        if not upload and not made:
            with contextlib.suppress(FileExistsError):  # it is written over, and stays
                part = Part(target)
                part.hold()
        try:
            await (sftp.put if upload else sftp.get)(top, target, follow_symlinks=True, progress_handler=moved)
        except BaseException:
            if part:
                part.drop()
            raise
        finally:
            if part:
                part.close()
        return left
    if not made:
        await sftp.mkdir(target) if upload else os.mkdir(target)
    await folder(top, target, "", [await source.real(top)])
    return left


def _short(name: str) -> str:
    """A path too deep to be shown whole: its first folder and its own name."""
    parts = name.split("/")
    return name if len(parts) < 4 else f"{parts[0]}/…/{parts[-1]}"


def _inside(path, folder, sep) -> bool:
    return (path.rstrip(sep) + sep).startswith(folder.rstrip(sep) + sep)


async def _all(jobs: list) -> None:
    """All of them; at the first error, or when this is stopped, the others are stopped and have ended too."""
    tasks = [asyncio.ensure_future(j) for j in jobs]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for x in tasks:
            x.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _name(entry: bytes) -> str:
    return here(text(entry)) or "_"


def _names(folder: str, name: str):
    """name in folder, then "name (1).ext" and so on."""
    stem, ext = os.path.splitext(name)
    yield os.path.join(folder, name)
    for n in itertools.count(1):
        yield os.path.join(folder, f"{stem} ({n}){ext}")


def _part(path: str, others: Collection[str]) -> str:
    """Where the file path fills: path.part, or path.1.part and so on when a file that comes to the same folder has that
    name (others, casefolded). A long name is cut, with a hash of all of it, to leave room."""
    folder, name = os.path.split(path)
    if len(raw(name)) > 240:
        name = raw(name)[:180].decode("utf-8", "ignore") + "-" + hashlib.sha256(raw(name)).hexdigest()[:8]
    ends = itertools.chain([".part"], (f".{n}.part" for n in itertools.count(1)))
    return os.path.join(folder, next(name + e for e in ends if (name + e).casefold() not in others))


def take(folder: str, name: str, others: Collection[str] = ()) -> tuple[str, Part]:
    """(path, part): name in folder for one download alone, or "name (1).ext" and so on when it is taken, and the empty
    file path.part, made now. Two names on the cluster can be one here too (A.txt and a.txt on Windows and macOS).

    Making the .part file is what takes the name: only one can (O_EXCL), whoever else asks for path meanwhile gets the
    next name, and path itself isn't there before all of it is, so nobody takes it for a finished file."""
    for path in _names(folder, name):
        try:
            part = Part(_part(path, others))
        except FileExistsError:  # quiet: another download has this name
            continue
        if not os.path.lexists(path):
            return path, part
        part.drop()


WAITS = (0.1, 0.4, 1, 2)  # seconds between tries to give a whole file its name: on Windows a virus scanner may hold it


async def settle(part: Part, path: str, waits: tuple[float, ...] | None = None) -> None:
    """Give the whole file part its name path, never over something there. When that fails the file stays as part."""
    for wait in (*(WAITS if waits is None else waits), None):
        if not part.ours():
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(part))
        try:
            return _move(part, path)
        except FileExistsError:
            raise
        except OSError:
            if wait is None:
                raise
            await asyncio.sleep(wait)


def _move(part: Part, path: str) -> None:
    if os.name != "nt":  # there a rename replaces; on Windows it doesn't
        try:
            os.link(part, path)
        except FileExistsError:
            raise
        except OSError as e:  # quiet: a disk without hard links
            if os.path.lexists(path):
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), path) from e
        else:
            return part.drop()  # not a file someone put there since
    os.rename(part, path)


def _drop(path: str) -> None:
    """Take a file away that is no longer needed."""
    try:
        os.remove(path)
    except OSError:  # quiet: it is said to have failed, whatever is left of it
        pass
