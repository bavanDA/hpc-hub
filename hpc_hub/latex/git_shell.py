"""Git on the cluster in shell scripts: one trip runs several commands, their outputs split by a fresh
marker (marks())."""

__all__ = ["EMPTY_TREE", "REV_RE", "SKIP", "LostConnection", "Marks", "feed", "g", "marks", "rev", "run"]

import re
import shlex
import subprocess

from ..core.ssh import SshMaster
from ..core.text import t
from ..files import remote_fs
from .git import BUILD_FILES, ENV, GitError, Marks, marks

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's tree with nothing in it: the root commit's parent
SKIP = " ".join(shlex.quote(f":(top,exclude)*.{e}") for e in BUILD_FILES)  # build files are left out everywhere
REV_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/@^~{}+-]*$")


def rev(name: str) -> str:
    """A branch, tag or commit as the app may pass it on to git."""
    if not REV_RE.fullmatch(name or "") or ".." in name:
        raise GitError(t("backend.latex.noVersion", name=repr(name)))
    return name


def g(folder: str) -> str:
    return f"{ENV} git -C {shlex.quote(folder)}"


def run(ssh: SshMaster, script: str, timeout: float = 120) -> str:
    res = ssh.run(script, timeout=timeout)
    if res.returncode != 0:
        said = res.stderr.strip() or res.stdout.strip() or t("backend.latex.gitFailed")
        raise LostConnection(said) if res.returncode == 255 else GitError(said)
    return res.stdout


class LostConnection(GitError):
    """The connection broke under a command: it may have run, half run, or still be running."""


# Runs the script that comes first on stdin, with the arguments; the rest of stdin is the script's
FIRST = ("IFS= LC_ALL=C read -r -d '' hb_script || { echo 'Only part of the script arrived' >&2; exit 1; }; "
         'eval "$hb_script"')


def feed(ssh: SshMaster, script: str, args: list[str], fields: list[str] | None = None,
         timeout: float = 300) -> list[str]:
    """Run a bash script with args and with fields on its stdin, each ended by a NUL (a file name can hold anything
    else, and a list of them can be too long for a command). The script goes there first, as Windows starts no program
    with a command line that long. Its output, split the same way."""
    data = b"".join(f.encode("utf-8", "surrogateescape") + b"\0" for f in [script, *(fields or [])])
    try:
        res = remote_fs.pipe_raw(ssh, FIRST, args, data, timeout)
    except subprocess.TimeoutExpired as e:
        raise LostConnection(t("backend.latex.gitFailed")) from e
    if res.returncode:
        said = res.stderr.decode("utf-8", "replace").strip() or t("backend.latex.gitFailed")
        raise LostConnection(said) if res.returncode == 255 else GitError(said)
    return res.stdout.decode("utf-8", "surrogateescape").split("\0")[:-1]
