import base64
import posixpath
import shlex
from dataclasses import asdict

from ....code import edit
from ....core.text import t
from ....files import remote_fs
from ....latex import build as latexmk
from ....latex import saved
from ....pdf import cache as pdf_cache
from ...hub import hub
from ...server import method
from ..code import saved_whole, tell_cut

EDIT_LIMIT = 8 * 1024 * 1024
CHUNK = 4 * 1024 * 1024
BUILD_OUTPUT = (".aux", ".log", ".out", ".toc", ".fls", ".fdb_latexmk", ".synctex.gz", ".bbl", ".blg", ".lof",
                ".lot", ".nav", ".snm", ".bcf", ".run.xml", ".xdv")
# "d path" / "f path" for everything in the project, minus hidden folders and LaTeX's own output; each ends in NUL
# (a name can hold a newline) and the list comes back as base64 (so a CR in a name stays a CR)
TREE = ("find . -maxdepth 6 \\( -name '.?*' -o -name _minted\\* \\) -prune -o -mindepth 1 "
        "\\( -type d -printf 'd %P\\0' -o -type f " + " ".join(f"! -name '*{e}'" for e in BUILD_OUTPUT)
        + " -printf 'f %P\\0' \\) | sort -z -k2 | head -z -n 3000 | base64 -w0")


def inside(folder: str, path: str) -> str:
    """path, if it is in the project folder (never the folder itself)."""
    folder, path = posixpath.normpath(folder), posixpath.normpath(path)
    if not path.startswith(folder.rstrip("/") + "/"):
        raise ValueError(t("backend.latex.files.outsideProject"))
    return path


def _name(name: str) -> str:
    name = name.strip()
    if not name or "/" in name or name in (".", ".."):
        raise ValueError(t("backend.latex.files.nameWithoutSlash"))
    return name


def stat(ssh, path: str) -> tuple[int, str] | None:
    """(size, mtime) or None when there is no such file."""
    res = ssh.run(f"stat -L -c '%s %Y' -- {shlex.quote(path)}", timeout=30)
    parts = res.stdout.split()
    return (int(parts[0]), parts[1]) if res.returncode == 0 and len(parts) == 2 else None


def stamp(ssh, path: str) -> tuple[int, int, str] | None:
    """(size, mtime in seconds, version) or None when there is no such file. version is the exact mtime (%y has its
    fraction, which GNU stat on every Linux cluster prints) and the inode, so a file written again within the same
    second at the same size reads as changed."""
    res = ssh.run(f"stat -L -c '%s %Y %i %y' -- {shlex.quote(path)}", timeout=30)
    parts = res.stdout.split()
    if res.returncode != 0 or len(parts) < 5 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    fraction = parts[4].partition(".")[2]  # %y: 2026-12-14 10:00:00.123456789 -0500
    return int(parts[0]), int(parts[1]), f"{parts[1]}.{fraction}:{parts[2]}"


@method("latex.tree")
def tree(cluster: str, folder: str) -> list[dict]:
    res = hub().connected(cluster).ssh.run(f"cd {shlex.quote(folder)} && {TREE}", timeout=60)
    if res.returncode != 0:
        raise remote_fs.FsError(res.stderr.strip() or t("backend.latex.files.couldNotList", folder=folder))
    entries = base64.b64decode(res.stdout.strip()).decode("utf-8", "replace").split("\0")
    return [{"kind": e[0], "path": e[2:]} for e in entries if len(e) > 2 and e[1] == " " and e[0] in "df"]


@method("latex.read")
def read(cluster: str, path: str) -> dict:
    """The text and what saving it back needs, as code.open answers it. A file in an older encoding is there to
    read (Windows' Latin-1, the usual one), not to edit: saving it as UTF-8 would change its letters."""
    ssh = hub().connected(cluster).ssh
    opened = edit.open_file(ssh, path, EDIT_LIMIT)
    tell_cut(cluster, ssh, opened)
    if opened.size > EDIT_LIMIT:
        raise remote_fs.FsError(t("backend.files.fileTooLarge", mb=EDIT_LIMIT // (1024 * 1024)))
    if not opened.lossy:
        return asdict(opened)
    data = remote_fs.read_bytes(ssh, path, EDIT_LIMIT)
    if b"\0" in data[:8192]:
        raise ValueError(t("backend.latex.files.notText"))
    return {**asdict(opened), "text": data.decode("cp1252", "replace"),
            "readonly_reason": t("backend.latex.files.notUtf8")}


@method("latex.write")
def write(cluster: str, path: str, text: str, base_sha: str | None = None, eol: str = "lf") -> dict:
    """code.save's check: saves only if the file still has base_sha ("" = there is none), else answers the conflict.
    There is no force: to write over a newer version, name that one's sha."""
    if base_sha is None:  # a page from before 2026-12-22 that is still open: it can't say what it started from
        raise ValueError(t("backend.latex.files.oldPage"))
    ssh = hub().connected(cluster).ssh
    done = edit.save(ssh, path, text, base_sha, "crlf" if eol == "crlf" else "lf")
    if done["saved"]:
        saved_whole(cluster, path)
        saved.auto(ssh, path, "Saved")
    return done


@method("latex.new_file")
def new_file(cluster: str, folder: str, into: str, name: str) -> str:
    target = inside(folder, posixpath.join(into or folder, _name(name)))
    q = shlex.quote(target)
    if hub().connected(cluster).ssh.run(f"test ! -e {q} && : > {q}", timeout=30).returncode != 0:
        raise FileExistsError(t("backend.latex.files.exists", name=name))
    return target


@method("latex.mkdir")
def mkdir(cluster: str, folder: str, into: str, name: str) -> str:
    target = inside(folder, posixpath.join(into or folder, _name(name)))
    remote_fs.mkdir(hub().connected(cluster).ssh, target)
    return target


@method("latex.move")
def move(cluster: str, folder: str, path: str, into: str) -> str:
    """into = folder for the project's top."""
    src = inside(folder, path)
    into = posixpath.normpath(into or folder)
    if into != posixpath.normpath(folder):
        inside(folder, into)
    if into == src or into.startswith(src + "/"):
        raise ValueError(t("backend.latex.files.insideItself"))
    dst = posixpath.join(into, posixpath.basename(src))
    if dst != src:
        remote_fs.rename(hub().connected(cluster).ssh, src, dst)
    return dst


@method("latex.rename")
def rename(cluster: str, folder: str, path: str, name: str) -> str:
    src = inside(folder, path)
    dst = inside(folder, posixpath.join(posixpath.dirname(src), _name(name)))
    remote_fs.rename(hub().connected(cluster).ssh, src, dst)
    return dst


@method("latex.delete")
def delete(cluster: str, folder: str, path: str) -> None:
    remote_fs.remove(hub().connected(cluster).ssh, inside(folder, path))


@method("latex.pdf")
def pdf(cluster: str, main: str) -> dict | None:
    """None before the first build."""
    path = latexmk.pdf_path(main)
    st = stat(hub().connected(cluster).ssh, path)
    return {"path": path, "size": st[0], "mtime": int(st[1])} if st else None


@method("latex.chunk")
def chunk(cluster: str, path: str, offset: int = 0, length: int = CHUNK) -> dict:
    """Part of any file as base64, so big PDFs come in pieces, and its whole size."""
    offset, length = max(0, int(offset)), max(1, min(int(length), CHUNK))
    q = shlex.quote(path)
    # head stops once it has enough, and tail may then die of SIGPIPE (141): that's fine, not a read error
    res = hub().connected(cluster).ssh.run(f"set -o pipefail; stat -L -c %s -- {q} && "
                            f"{{ tail -c +{offset + 1} -- {q} || [ $? -eq 141 ]; }} "
                            f"| head -c {length} | base64 -w0", timeout=300, fast=True)
    if res.returncode != 0:
        raise remote_fs.FsError(res.stderr.strip().splitlines()[-1] if res.stderr.strip()
                                else t("backend.latex.files.couldNotRead"))
    total, _, data = res.stdout.partition("\n")
    return {"data": data.strip(), "total": int(total)}


@method("latex.file_url", slow=True)
def file_url(cluster: str, path: str) -> dict:
    """Fast binary cached loopback URL for a remote file (avoids base64 and JSON-RPC overhead)."""
    ssh = hub().connected(cluster).ssh
    st = stamp(ssh, path)
    if not st:
        raise remote_fs.FsError(t("backend.latex.files.couldNotRead"))
    try:  # a file too big for the cache: url "", and the app reads it in chunks
        return pdf_cache.get(cluster, path, ssh, *st)
    except OSError as e:
        raise remote_fs.FsError(str(e) or t("backend.latex.files.couldNotRead")) from e
