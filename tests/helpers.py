"""Shared test helpers."""

import errno
import itertools
import os
import random
import shlex
import shutil
import socket
import sys
import time
from pathlib import Path

import pytest

# The clusters run Linux: tests that use the local bash as one skip on Windows
on_linux_cluster = pytest.mark.skipif(sys.platform == "win32", reason="the local bash stands in for the cluster")

# macOS: Homebrew's GNU tools under their own names, which the stand-in cluster needs as a Linux cluster has them
# (tests/conftest.py GNU_TOOLS). A test that sets its own PATH keeps these in it.
GNU_PATH = [d for prefix in ("/opt/homebrew", "/usr/local") for d in (
    f"{prefix}/opt/coreutils/libexec/gnubin", f"{prefix}/opt/findutils/libexec/gnubin",
    f"{prefix}/opt/gnu-sed/libexec/gnubin", f"{prefix}/opt/grep/libexec/gnubin",
    f"{prefix}/opt/gnu-tar/libexec/gnubin", f"{prefix}/opt/util-linux/bin", f"{prefix}/opt/rsync/bin")
    if os.path.isdir(d)] if sys.platform == "darwin" else []


_sockets = itertools.count()


def tmux_socket() -> str:
    """A new one for each test, short enough for a Mac: tmux on the last test's could still reach its server, which was
    just told to end ("server exited unexpectedly")."""
    return f"/tmp/hk-{os.getpid()}-{next(_sockets)}.sock"


def closed_port() -> int:
    """A port of 127.0.0.1 that refuses. It is below the ones that systems give to port 0 (from 32768 on Linux, 49152 on
    macOS and Windows), so no other test's server gets it. Keeping its socket bound instead would not do: macOS then
    answers nothing."""
    while True:
        port = random.randrange(20000, 32000)
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:  # quiet: a program of this computer has it
                continue
        return port


def until(true, seconds: float = 20):
    """Waits for it instead of sleeping a fixed time: a busy computer may need far longer than this one. What it gave
    last, so assert until(...) says when it never came."""
    end = time.monotonic() + seconds
    while not (got := true()) and time.monotonic() < end:
        time.sleep(0.01)
    return got


def cpu_seconds() -> float:
    """The processor time that this process and the programs it has waited for have used. For how much work something
    is: a busy computer makes it wait longer for the processor, but it needs no more of it."""
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system


def counted_ps(folder, monkeypatch):
    """From now on every `ps` is noted: what comes back says how many there were. Some scripts must ask once for many
    programs, not once for each, and that number is the same on a busy computer."""
    real, bin_, noted = shutil.which("ps"), folder / "counted", folder / "counted.ps"
    bin_.mkdir()
    (bin_ / "ps").write_text(f'#!/bin/sh\necho >> "{noted}"\nexec {real} "$@"\n')
    (bin_ / "ps").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    return lambda: len(noted.read_text()) if noted.exists() else 0


def when_all_are_here(folder, n: int, i: int) -> str:
    """A shell line for the i-th of n commands, that ends once all n run at the same time, however slow they start."""
    folder = shlex.quote(folder.as_posix())  # on Windows the shell would take its backslashes away
    return f"touch {folder}/here{i}; while [ $(ls {folder} | grep -c here) -lt {n} ]; do sleep 0.05; done; echo {i}"


class LocalShell:
    """Stands in for SshMaster: runs the 'remote' commands locally."""

    def argv(self, command, tty=False):
        if sys.platform == "win32":
            pytest.skip("the local bash stands in for the cluster")
        return ["bash", "-c", command]
    node_argv = argv

    def run(self, command, timeout=60, fast=None):
        import subprocess
        return subprocess.run(self.argv(command), capture_output=True, text=True, timeout=timeout)
    on_login = run
    read = run

    def popen(self, command, **kwargs):
        import subprocess
        return subprocess.Popen(self.argv(command), stdin=subprocess.DEVNULL, text=True, **kwargs)

    def copy_argv(self, src, dst):
        return ["cp", "-r", src.lstrip(":"), dst.lstrip(":")]


class Without(LocalShell):
    """A system that doesn't have these commands."""

    def __init__(self, *names):
        self.gone = "".join(f"{n}() {{ return 127; }}; export -f {n}; " for n in names) + (
            'command() { case " %s " in *" ${2-} "*) return 1;; esac; builtin command "$@"; }; export -f command; '
            % " ".join(names))

    def argv(self, command, tty=False):
        return super().argv(self.gone + command)
    node_argv = argv


# Property tests: random cases from fixed seeds, the same on every run and system; each assert names its case
CASES = 300
SHELL_CHARS = " \t'\"$`\\;&|<>(){}[]*?!#~=%^,.:@+-_\naZ09\u00e9\u4e2d\U0001f642"


def random_text(rng, most: int = 20, chars: str = SHELL_CHARS, least: int = 1) -> str:
    return "".join(rng.choice(chars) for _ in range(rng.randint(least, most)))


def names_on(folder, names) -> list[str]:
    """Those of names that the disk holds beside each other, each as it is written, in their order. It is tried in
    folder, made here: a Mac's disk refuses bytes that are no UTF-8 and takes B for b, Windows' refuses a*."""
    folder.mkdir()
    made = []
    for name in names:
        try:
            (folder / name).mkdir()
        except FileExistsError:
            continue
        except OSError as e:
            if e.errno in (errno.EILSEQ, errno.EINVAL, errno.ENOENT):  # the last two are Windows'
                continue
            raise
        made.append(name)
    there = set(os.listdir(folder))
    return [name for name in made if name in there]


# macOS's own tools, for the local bash as a Mac: they refuse GNU's options and know the BSD ones that HPC Hub uses
_BSD = {
    "mv": r"""args=(); for a in "$@"; do case $a in --) args+=(--);; --*|-*T*) no "$a";; -fh) args+=(-fT);;
*) args+=("$a");; esac; done; exec REAL "${args[@]}" """,
    "stat": r"""f= l=
while :; do case $1 in -L) l=-L; shift;; -f) f=$2; shift 2;; --) shift; break;; -*) no "$1";; *) break;; esac; done
f=${f//%Mp%Lp/%04a}; exec REAL $l -c "${f//%l/%h}" -- "$@" """,
    "ls": r"""case $1 in -lde) shift; exec REAL -ld "$@";; --*) no "$1";; *) exec REAL "$@";; esac""",
    "cp": r"""for a in "$@"; do case $a in --) break;; --*) no "$a";; esac; done; exec REAL "$@" """,
    "readlink": r"""case $1 in -m*|--?*) no "$1";; -f) for a in "$@"; do :; done; [ -e "$a" ] || exit 1;; esac
exec REAL "$@" """,
    "realpath": r"""case $1 in -q|[!-]*) exec REAL "$@";; *) no "$1";; esac""",
    "find": r"""for a in "$@"; do [ "$a" != -printf ] || no "$a"; done; exec REAL "$@" """,
    "rsync": r"""for a in "$@"; do case $a in --chown*|--info*|--no-inc*|--from0) no "$a";; esac; done
exec REAL "$@" """,
    # its patterns: ^ for the start of a name, else after any /
    "tar": r"""[ "$1" != --version ] || { echo 'bsdtar 3.5.3 - libarchive 3.7.4'; exit; }
args=(); for a in "$@"; do case $a in -s) ;; ,^*) args+=("--transform=s$a");;
  --exclude=^*) args+=(--anchored "--exclude=${a#--exclude=^}" --no-anchored);;
  --exclude=*|--) args+=("$a");; --*) no "$a";; *) args+=("$a");; esac; done
exec REAL "${args[@]:0:2}" --wildcards "${args[@]:2}" """,
    "chmod": r"""case $1 in -*) ;; *) [ "$2" != -- ] || no "$1 --";; esac; exec REAL "$@" """,
}
_BSD["chgrp"] = _BSD["chmod"]


# what both have, for a PATH of a Mac's tools alone: without flock, timeout, setsid, sha256sum and the like
_BOTH = ("awk base64 bash cat cmp cut date diff dirname env grep head id mkdir mktemp python3 rm rmdir sed sh "
         "shasum sleep sort tail touch tr uname wc").split()


def mac_alone(folder) -> str:
    """A PATH that has a Mac's tools and no others; on a Mac what the system came with."""
    if sys.platform == "darwin":
        return "/usr/bin:/bin:/usr/sbin:/sbin"
    mac_tools(folder)
    only_tools(folder, *_BOTH)
    return str(folder)


# shasum comes with Perl, which not every Linux has
_SHASUM = """#!SH
[ "$1 $2" = "-a 256" ] || [ "$1 $2" = "-a 1" ] || { echo "shasum: $*" >&2; exit 1; }
exec PYTHON -I -c 'import hashlib, sys
print(hashlib.new("sha" + sys.argv[1], sys.stdin.buffer.read()).hexdigest() + "  -")' "$2"
"""


def only_tools(folder, *names) -> str:
    """A PATH with these tools and no others, the same on every machine: where one is missing (shasum, on a Linux
    without Perl's) a stand-in takes its place, or says on use that this machine doesn't have it."""
    import shlex
    import shutil
    folder.mkdir(exist_ok=True)
    for name in names:
        f = folder / name
        if name == "shasum":
            f.write_text(_SHASUM.replace("SH", shutil.which("sh"), 1).replace("PYTHON", shlex.quote(sys.executable)))
        elif at := shutil.which(name):
            f.symlink_to(at)
            continue
        else:
            f.write_text(f"#!{shutil.which('sh')}\necho 'this machine has no {name}' >&2\nexit 127\n")
        f.chmod(0o755)
    return str(folder)


def mac_tools(folder) -> str:
    """A PATH that has those tools first, in folder, made there; on a Mac its own."""
    import shutil
    if sys.platform == "darwin":
        return os.environ["PATH"]
    folder.mkdir(parents=True)
    for name, script in _BSD.items():
        tool = folder / name
        tool.write_text(f"#!/bin/bash\nno() {{ echo \"{name}: illegal option $1\" >&2; exit 64; }}\n"
                        + script.replace("REAL", shutil.which(name) or "false") + "\n")
        tool.chmod(0o755)
    return f"{folder}{os.pathsep}{os.environ['PATH']}"


def python_named(path: Path) -> None:
    """A Python whose process is called path, as ps shows an agent's own program. The python3 of a Mac's framework
    starts another program, Python.app, and gives it that one's name: there the link leads to that program itself."""
    app = Path(sys.base_prefix, "Resources/Python.app/Contents/MacOS/Python")
    path.symlink_to(app if app.exists() else sys.executable)


# macOS's own bash writes three lines about zsh over an agent's last screen when it starts; a cluster's writes nothing
QUIET_BASH = {"BASH_SILENCE_DEPRECATION_WARNING": "1"}


def macs_python_and_bash(folder: Path, monkeypatch) -> None:
    """This machine's Python and bash with both of these ways of a Mac's, made in folder; bash comes first in PATH."""
    import shutil
    real, bash, base = shlex.quote(sys.executable), shutil.which("bash"), folder / "Python.framework/Versions/3.12"
    app, python3, bash_here = base / "Resources/Python.app/Contents/MacOS/Python", base / "bin/python3", folder / "bash"
    app.parent.mkdir(parents=True)
    python_named(app)  # on a real Mac the one inside its own
    python3.parent.mkdir()
    monkeypatch.setenv("PYTHONHOME", sys.base_prefix)  # it can't find its own files under another name
    python3.write_text(f'#!{bash}\nexec -a {shlex.quote(str(app))} {real} "$@"\n')
    bash_here.write_text(f"""#!{bash}
case " $* " in *" -i "*|*" -ic "*)
  [ -n "$BASH_SILENCE_DEPRECATION_WARNING" ] || printf '\\nThe default interactive shell is now zsh.\\n%s\\n%s\\n' \\
    'To update your account to use zsh, please run `chsh -s /bin/zsh`.' 'For more details, please visit ...' >&2;;
esac
exec -a bash {bash} "$@"
""")
    for program in (python3, bash_here):
        program.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python3))
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
