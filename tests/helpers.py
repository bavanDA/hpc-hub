"""Shared test helpers."""

import errno
import os
import shlex
import sys
import time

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


def until(true, seconds: float = 20):
    """Waits for it instead of sleeping a fixed time: a busy computer may need far longer than this one. What it gave
    last, so assert until(...) says when it never came."""
    end = time.monotonic() + seconds
    while not (got := true()) and time.monotonic() < end:
        time.sleep(0.01)
    return got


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
