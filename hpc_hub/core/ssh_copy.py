"""Uploads and downloads over SFTP: a file, or a folder with all that is in it (AsyncSshMaster._bridge_copy).

Links: this computer may not know links, and a link to /project/... means nothing here, so a link is followed and what
it points to is copied, wherever that is. One that led out of the folder is named in what copy() answers, with where it
led. Not copied, but named too, so the page never says all of it came over: a link that points to nothing, a link back
to a folder it is in (it would never end), and what is no file at all (a socket, a pipe). A file on the cluster that
can't be read doesn't stop the others either; it is in `failed`, and the download ends as an error that says which.
Each file here gets its name when its turn comes, and one that isn't finished when a copy ends is taken away: what is
here is whole."""

import asyncio
import json
import os
import posixpath
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import asyncssh
from asyncssh import constants

from .file_names import here, raw, text

MARK = "HPCHUB-LEFT "  # starts the line on the copy program's stderr that says what stayed behind
NAMED = 20  # names of each kind that go over; the rest are counted
AT_ONCE = 4  # files copied at the same time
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


async def copy(sftp, src: str, dst: str, upload: bool, moved: Callable) -> Left:
    """src into dst: with upload a path here into a folder on the cluster (dst ends with /) or to that path, else a path
    there to a path here. moved(source, target, done, total) as asyncssh's progress_handler."""
    source = _Here() if upload else _Cluster(sftp)
    top = src if upload else raw(src)
    if upload:
        target = raw(dst)
        if dst.endswith("/") or await sftp.isdir(target):
            target = posixpath.join(target, raw(os.path.basename(src.rstrip("/\\"))))
    else:
        target = dst
        if os.path.isdir(dst):
            target = os.path.join(dst, here(posixpath.basename(src.rstrip("/"))) or "_")
    left, room = Left(), asyncio.Semaphore(AT_ONCE)

    async def one(path, into, entry, name: str) -> None:
        async with room:
            if upload:  # when the cluster takes no more it ends: nothing of an upload is kept
                await sftp.put(path, posixpath.join(into, raw(entry)), follow_symlinks=True, progress_handler=moved)
                return
            to = _free(into, entry, lambda p: open(p, "xb").close())
            try:
                await sftp.get(path, to, follow_symlinks=True, progress_handler=moved)
            except BaseException as e:
                _drop(to)
                if isinstance(e, GONE) or not isinstance(e, asyncssh.SFTPError):
                    raise
                left.fail(name, e)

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
        jobs = []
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
                await folder(inner, await make_folder(to, entry), shown, [*around, real])
            elif kind == "f":
                jobs.append((inner, to, entry, shown))
            else:
                left.link(shown)
        await _all([one(*j) for j in jobs])

    async def make_folder(into, entry):
        if upload:
            made = posixpath.join(into, raw(entry))
            await sftp.mkdir(made)
            return made
        return _free(into, entry, os.mkdir)

    if not (os.path.isdir(top) if upload else await source.kind(top) == "d"):
        new = not upload and not os.path.lexists(target)
        try:
            await (sftp.put if upload else sftp.get)(top, target, follow_symlinks=True, progress_handler=moved)
        except BaseException:
            if new:
                _drop(target)
            raise
        return left
    await sftp.mkdir(target) if upload else os.mkdir(target)
    await folder(top, target, "", [await source.real(top)])
    return left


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


def _free(into: str, entry: bytes, make: Callable[[str], None]) -> str:
    """entry made in the folder into here. Two names there can be one here (A.txt and a.txt on Windows and macOS): the
    second gets a free name, never the first one's place."""
    name = here(text(entry)) or "_"
    stem, ext = os.path.splitext(name)
    n, path = 0, os.path.join(into, name)
    while True:
        try:
            make(path)
            return path
        except FileExistsError:
            n += 1
            path = os.path.join(into, f"{stem} ({n}){ext}")


def _drop(path: str) -> None:
    """Take away the empty or half file of one that didn't come over whole."""
    try:
        os.remove(path)
    except OSError:  # quiet: it is said to have failed, whatever is left of it
        pass
