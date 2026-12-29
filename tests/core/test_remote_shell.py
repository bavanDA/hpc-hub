"""Commands reach a server whatever its login shell is and whatever that shell prints (core/remote_shell.py), in the
real shells of this computer: tcsh couldn't read the bash HPC Hub sends (every check failed, and the server was saved
as one without Slurm), and a greeting printed by ~/.bashrc was read as data (the home folder's name)."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.core import remote_shell, ssh
from hpc_hub.core.remote_shell import Output, line, new_mark, word

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the login shells of a server")
SHELLS = [s for s in ("sh", "bash", "dash", "zsh", "ksh", "tcsh", "csh", "fish") if shutil.which(s)]
ODD = "it's \"q\" $HOME `id` \\ \\\\ ! !! %s * ? ~ {a,b} [x] # ; & | <x> é \t end\\"


def run(shell: str, command: str, mark: str = "", **kw) -> subprocess.CompletedProcess:
    return subprocess.run([shutil.which(shell), "-c", line(command, mark)], capture_output=True, timeout=30, **kw)


@pytest.mark.parametrize("shell", SHELLS)
def test_every_login_shell_runs_the_same_bash(shell):
    command = (f"set -o pipefail\nx={ssh.shlex.quote(ODD)}\nif [[ $x == *end* ]]; then\n  printf '%s' \"$x\"\nfi\n\n"
               "cat <<'E'\n line 1\n\nline 2 !\nE\necho bad >&2; exit 7")
    mark = new_mark()
    res = run(shell, command, mark)
    assert res.returncode == 7, res.stderr
    assert Output(mark).whole(res.stdout).decode() == ODD + " line 1\n\nline 2 !\n"
    assert Output(mark).whole(res.stderr) == b"bad\n"


@pytest.mark.parametrize("shell", SHELLS)
def test_stdin_reaches_the_command(shell):
    assert run(shell, "cat", input=b"a\0b\r\n").stdout == b"a\0b\r\n"


@pytest.mark.parametrize("shell", SHELLS)
def test_a_long_command_arrives_whole(shell):
    big = "a word, it's 5! \\ " * 4_000
    assert run(shell, f"printf %s {ssh.shlex.quote(big)} | wc -c").stdout.split() == [str(len(big)).encode()]


def test_a_command_that_only_fits_as_it_is_goes_as_it_is():
    """Linux takes 128 KiB for one argument, and the quoting makes a command longer."""
    command = "printf %s " + ssh.shlex.quote("'\\" * 15_000) + " | wc -c"
    assert line(command, new_mark()) == command
    mark = new_mark()
    assert Output(mark).whole(run("bash", command, mark).stdout).split() == [b"30000"]


def test_a_newline_is_no_word():
    with pytest.raises(ValueError):
        word("a\nb")


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("has", [True, False])
def test_the_slurm_check_answers_in_every_login_shell(shell, has, tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for tool in ("bash", "sh"):
        (bin_ / tool).symlink_to(shutil.which(tool))
    # PackageKit's answer to an unknown command (/etc/profile.d) asks gettext, and itself without end when there is none
    (bin_ / "gettext").symlink_to(shutil.which("true"))
    if has:
        (bin_ / "sinfo").write_text("#!/bin/sh\n")
        (bin_ / "sinfo").chmod(0o755)
    env = {"PATH": str(bin_), "HOME": str(tmp_path)}
    (tmp_path / ".bash_profile").write_text(f"PATH={bin_}\n")  # this computer's own profile may have a Slurm
    mark = new_mark()
    quiet = ["-f"] if shell in ("csh", "tcsh") else []  # without this computer's /etc/csh.cshrc, which adds to PATH
    res = subprocess.run([shutil.which(shell), *quiet, "-c", line(ssh.FIND_SLURM, mark)], capture_output=True, env=env,
                         timeout=30)
    out = Output(mark).whole(res.stdout).decode()
    assert out == ("@ok\n" if has else "@none\n")


@pytest.mark.parametrize("answer", [
    subprocess.CompletedProcess("", 1, "", "if: Expression Syntax."), subprocess.CompletedProcess("", 1, "Hello\n", ""),
    subprocess.CompletedProcess("", 0, "", ""), subprocess.CompletedProcess("", 0, "@path=\n", "")])
def test_a_slurm_check_that_failed_is_no_answer(answer, monkeypatch):
    m = ssh.SshMaster(ssh.ClusterConfig(id="t", name="T", host="h"), "jdoe", {}, lambda _line: None)
    monkeypatch.setattr(m, "_run_plain", lambda *_a: answer)
    assert not m.find_slurm(waits=()) and m.has_slurm is None  # not "no Slurm", which would be saved


# -- what comes before the output ------------------------------------------------------------------------------

@pytest.mark.parametrize("size", [1, 3, 7, 1000])
def test_a_greeting_is_dropped_however_it_arrives(size):
    mark = new_mark()
    data = f"Welcome! {mark} not yet\n{mark}:".encode() + b"\0data " + f"{mark}:".encode()
    o = Output(mark)
    got = b"".join(o.feed(data[i:i + size]) for i in range(0, len(data), size)) + o.end()
    assert got == b"\0data " + f"{mark}:".encode()  # only the first mark is ours


def test_without_the_mark_everything_said_is_kept():
    assert Output(new_mark()).whole(b"This account is not available.\n") == b"This account is not available.\n"
    o = Output(new_mark())
    big = b"x" * (remote_shell.LIMIT + 1)
    assert o.feed(big) == big and o.feed(b"y") == b"y" and o.end() == b""


# -- macOS and the BSDs ----------------------------------------------------------------------------------------

BSD_STAT = """#!/bin/bash
# stands in for macOS's stat: no -c; -f FORMAT with its own letters
l=; [ "$1" = -L ] && { l=-L; shift; }
[ "$1" = -f ] || { echo "stat: illegal option -- c" >&2; exit 1; }
f=$2; shift 2; [ "$1" = -- ] && shift
f=${f//%z/%s}; f=${f//%m/%Y}; f=${f//%Lp/%a}; f=${f//%Sg/%G}
exec /usr/bin/stat $l -c "$f" -- "$@"
"""
BSD_BASE64 = """#!/bin/bash
case "$*" in *-w*) echo "base64: invalid argument -w0" >&2; exit 64;; esac
exec /usr/bin/base64 -w 20 "$@"
"""


@pytest.fixture
def mac(tmp_path):
    """This computer with macOS's stat and base64 first on the PATH, saying it is a Mac."""
    if not os.path.exists("/usr/bin/base64"):
        pytest.skip("needs GNU's own tools to stand in with")
    bin_ = tmp_path / "macbin"
    bin_.mkdir()
    for name, text in (("stat", BSD_STAT), ("base64", BSD_BASE64)):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}:/usr/bin:/bin", "OSTYPE": "darwin23"}


@pytest.mark.skipif(sys.platform != "linux", reason="stands in for macOS with GNU's tools")
def test_gnu_options_work_with_macos_tools(mac, tmp_path):
    f = tmp_path / "a file"
    f.write_bytes(bytes(100))
    os.utime(f, (1_700_000_000, 1_700_000_000))
    f.chmod(0o640)
    q = ssh.shlex.quote(str(f))
    out = run("bash", f"stat -L -c '%s %Y' -- {q}; stat -c%s {q}; stat -c %a -- {q}; "
                      f"bash -c 'stat -c %s \"$1\"' _ {q}; base64 -w0 < {q} | wc -l; base64 < {q} | wc -l", env=mac)
    assert out.stdout.split() == [b"100", b"1700000000", b"100", b"640", b"100", b"0", b"7"], out.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="stands in for macOS with GNU's tools")
def test_files_list_and_save_on_a_mac(mac, tmp_path):
    from hpc_hub.files import remote_fs
    there = tmp_path / "there"
    (there / "data").mkdir(parents=True)
    (there / "a\nb.tex").write_text("hello")
    (there / "gone").symlink_to("nowhere")

    class Mac:
        def run(self, command, timeout=60, fast=None):
            res = run("bash", command, env=mac)
            return subprocess.CompletedProcess(command, res.returncode, res.stdout.decode(), res.stderr.decode())
    here = [(e.name, e.kind, e.size) for e in remote_fs.list_dir(Mac(), str(there)) if e.kind != "d"]
    assert here == [("a\nb.tex", "f", 5), ("gone", "N", 7)]
    assert [e.name for e in remote_fs.list_dir(Mac(), str(there)) if e.is_dir] == ["data"]
    with pytest.raises(remote_fs.FsError, match="No such file"):
        remote_fs.list_dir(Mac(), str(there / "missing"))
    saved = there / "a\nb.tex"
    saved.chmod(0o755)
    q = ssh.shlex.quote(str(saved))
    assert run("bash", f"{remote_fs.REPLACE_SH}\nreplace_file {q}", input=b"new", env=mac).returncode == 0
    assert saved.read_text() == "new" and saved.stat().st_mode & 0o777 == 0o755


def _without_substitutions(text: str) -> str:
    """text with each $(...) and $((...)) as one plain word, from the inside out."""
    before = None
    while before != text:
        before, text = text, re.sub(r"\$\(\([^()]*\)\)|\$\([^()]*\)", "SUB", text)
    return text


LATE_DASHES = re.compile(r"""\b(?:chmod|chgrp|chown)\s+(?:-\w+\s+)*(?!-)(?:"[^"]*"|'[^']*'|\S+)\s+--(?=\s|$)""")


@pytest.mark.parametrize("line, late", [
    ('chmod 700 -- "$dir"', True), ('chmod -R u+x -- "$dir"', True), ('chown "$me" -- x', True),
    ('chmod "$(printf %o $((0666 & ~$(umask))))" -- "$tmp"', True),
    ('chgrp "$(stat -c %g -- "$1")" -- "$2" 2>/dev/null', True),
    ('chmod -- "$(stat -c %a -- "$target")" "$tmp"', False), ('chmod 700 "$d" && ls -- "$d"', False),
    ('chmod -- 700 "$dir"', False), ('chmod 600 a; cat -- b', False),
])
def test_dashes_after_the_mode_are_found(line, late):
    assert bool(LATE_DASHES.search(_without_substitutions(line))) is late


def test_chmod_and_chgrp_take_their_dashes_first():
    """macOS and the BSDs take "--" after the mode for a file's name, so it comes before it in every shell line."""
    root = Path(remote_shell.__file__).parents[1]
    found = []
    for f in sorted(root.rglob("*")):
        if not f.is_file() or "__pycache__" in f.parts or f.suffix not in ("", ".py", ".sh"):
            continue
        for n, text in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if LATE_DASHES.search(_without_substitutions(text)):
                found.append(f"{f.relative_to(root)}:{n}: {text.strip()}")
    assert not found, "\n".join(found)
