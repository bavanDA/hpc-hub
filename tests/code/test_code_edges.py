"""Code page edge cases: files saved back unchanged keep their bytes, odd names, a full disk, and answers that are
junk. Expected behavior comes from hpc_hub/code/edit.py's promise ("Saving is compare and swap on the sha the file
was opened with") and plans/feature-test-plan.md A15 ("CRLF file stays CRLF", "a file with a BOM", "Disk quota full
while saving: nothing half written, the error says so")."""

import hashlib
import os
import random
import shutil
import subprocess
import sys

import pytest

from hpc_hub.code import edit
from hpc_hub.files.remote_fs import FsError
from tests.helpers import CASES, SHELL_CHARS, LocalShell, random_text

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the stand-in cluster needs GNU stat, sha256sum, "
                                                                "find and base64; clusters run Linux")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FullDisk(LocalShell):
    """The cluster's quota is full: any file write past 4 KB fails, as with ENOSPC or EDQUOT."""

    def argv(self, command, tty=False):
        return ["bash", "-c", "ulimit -f 4; " + command]
    node_argv = argv


class Answers:
    """A cluster whose commands all answer with the given stdout, stderr and exit code."""

    def __init__(self, out="", err="", code=0):
        self.out, self.err, self.code = out, err, code

    def run(self, command, timeout=60, fast=None):
        return subprocess.CompletedProcess(["ssh"], self.code, self.out, self.err)
    read = run

    def node_argv(self, command, tty=False):
        return [sys.executable, "-c", f"import sys; sys.stdin.read(); sys.stdout.write({self.out!r}); "
                f"sys.stderr.write({self.err!r}); sys.exit({self.code})"]


@pytest.mark.parametrize("data", [
    b"\xef\xbb\xbfimport os\n",  # a BOM (Windows editors write one)
    b"\xef\xbb\xbfa,b\r\n1,2\r\n",  # a BOM and CRLF
    b"no newline at the end",
    b"",
    b"\n\n\n",
    b"old mac\rline\r",  # lone CR, not CRLF
    "caf\u00e9 \u4e2d \U0001f642\n".encode(),
], ids=["bom", "bom-crlf", "no-final-newline", "empty", "only-newlines", "lone-cr", "unicode"])
def test_saving_an_unchanged_file_gives_back_the_same_bytes(tmp_path, data):
    """Open, then save with no edit: the file on the cluster is byte for byte what it was (A15: CRLF stays CRLF,
    a BOM stays)."""
    f = tmp_path / "file.txt"
    f.write_bytes(data)
    sh = LocalShell()
    o = edit.open_file(sh, str(f))
    assert o.writable, o.readonly_reason
    assert edit.save(sh, str(f), o.text, o.sha, o.eol)["saved"]
    assert f.read_bytes() == data


def test_saving_unchanged_crlf_texts_keeps_their_bytes():
    """The same promise as a property over random lines, all CRLF or all LF (decode then encode, no cluster)."""
    rng = random.Random(1501)
    for case in range(CASES):
        lines = [random_text(rng, 12, chars="ab \t\u00e9\U0001f642;\"'", least=0) for _ in range(rng.randint(1, 6))]
        nl = rng.choice(["\n", "\r\n"])
        data = (nl.join(lines) + rng.choice(["", nl])).encode()
        text, eol, lossy, reason = edit.decode(data, len(data), 1 << 20, True)
        assert not lossy and reason == "", case
        assert edit.encode(text, eol) == data, (case, data)


def test_a_cr_before_crlf_survives_an_unchanged_save():
    """CRLF files whose lines end in a stray CR (a tool that added CRLF to CRLF text) save back unchanged."""
    data = b"x = 1\r\r\ny = 2\r\n"
    text, eol, _, _ = edit.decode(data, len(data), 1 << 20, True)
    assert edit.encode(text, eol) == data


def test_the_end_of_a_big_file_never_shows_a_broken_character(tmp_path):
    """A big file opens showing its end (en.json tooBig); the cut first line is dropped, so a cut in the middle of
    a multi-byte character never shows up as U+FFFD, at any limit."""
    f = tmp_path / "log.out"
    f.write_text("".join(f"\u4e2d\u6587 \U0001f642 step {i}\n" for i in range(40)), encoding="utf-8")
    full = f.read_text(encoding="utf-8")
    sh = LocalShell()
    for limit in range(60, 200, 7):
        o = edit.open_file(sh, str(f), limit=limit)
        assert "\ufffd" not in o.text and full.endswith(o.text), limit
        assert not o.writable and o.readonly_reason.startswith("Bigger than")


def test_files_with_shell_characters_in_their_names_open_and_save(tmp_path):
    """Remote commands quote every path (CONTRIBUTING.md); a name like '-n', '$(x)' or 'a b;c' is just a name."""
    rng = random.Random(1502)
    sh = LocalShell()
    chars = "".join(c for c in SHELL_CHARS if c != "/")  # a backslash or newline too
    for case in range(25):
        name = random_text(rng, 12, chars=chars)
        if name in (".", "..") or name.startswith("~"):
            continue
        d = tmp_path / str(case)
        d.mkdir()
        f = d / name
        f.write_bytes(b"one\n")
        o = edit.open_file(sh, str(f))
        assert o.text == "one\n", name
        assert edit.save(sh, str(f), "two\n", o.sha)["saved"], name
        assert f.read_bytes() == b"two\n" and sorted(p.name for p in d.iterdir()) == [name], name


@pytest.mark.parametrize("program", ["sha256sum", "cut"])
def test_a_check_that_fails_once_is_not_told_as_a_change_by_someone_else(tmp_path, monkeypatch, program):
    """On a busy server a program may not start. The file is saved, or it stays as it was and the reason is said."""
    real, calls, tools = shutil.which(program), tmp_path / "calls", tmp_path / "bin"
    if not real:
        pytest.skip(f"no {program} here")
    tools.mkdir()
    f, sh, said = tmp_path / "a.py", LocalShell(), []
    for nth in range(1, 30):
        f.write_bytes(b"one\n")
        base = edit.open_file(sh, str(f)).sha
        calls.write_text("")
        (tools / program).write_text(f"""#!/bin/bash
echo >> {calls}; n=0; while read -r _; do n=$((n + 1)); done < {calls}
[ $n != {nth} ] || exit 127
exec {real} "$@"
""")
        (tools / program).chmod(0o755)
        with monkeypatch.context() as m:
            m.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
            try:
                assert edit.save(sh, str(f), "two\n", base)["saved"], nth
                assert f.read_bytes() == b"two\n"
            except FsError as e:
                said.append(str(e))
                assert f.read_bytes() == b"one\n", nth
        if len(calls.read_text()) < nth:
            break
    assert nth < 29 and any("couldn't check the file" in x for x in said) and all("othing was saved" in x for x in said)


@pytest.mark.parametrize("after", ["all is well", "no sums", "nothing starts"])
@pytest.mark.parametrize("there", [False, True], ids=["new", "someone else's"])
def test_a_new_file_that_came_in_is_said_whatever_ln_answers(tmp_path, monkeypatch, after, there):
    """Over NFS ln can make its link and still end with an error. What someone else made is not taken for ours."""
    tools, made, f, sh = tmp_path / "bin", tmp_path / "made", tmp_path / "d/a.py", LocalShell()
    tools.mkdir()
    f.parent.mkdir()
    sums = ["sha256sum", "shasum", "openssl"]
    most = [*sums, "cat", "cut", "stat", "chmod", "mv"]
    failing = {"all is well": [], "no sums": sums, "nothing starts": most}[after]
    lines = {name: f"[ ! -e {made} ] || exit 127" for name in failing}
    theirs = f"echo theirs > {f}; " if there else ""  # made between the look and the ln
    lines["ln"] = theirs + shutil.which("ln") + f' "$@"; echo > {made}; exit 1'
    for name, line in lines.items():
        if real := shutil.which(name):
            (tools / name).write_text(f'#!/bin/bash\n{line}\nexec {real} "$@"\n')
            (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    for save in (lambda: edit.save(sh, str(f), "mine\n", ""), lambda: edit.new_file(sh, str(f), "mine\n")):
        for old in (f, made):
            old.unlink(missing_ok=True)
        try:
            said = save()
        except FsError as e:
            said = str(e)
        assert made.exists()
        if there:
            assert f.read_bytes() == b"theirs\n" and (isinstance(said, str) or said["conflict"]), said
        else:
            assert f.read_bytes() == b"mine\n" and not isinstance(said, str) and (said is None or said["saved"]), said


def test_a_link_to_the_text_on_its_way_is_not_the_saved_file(tmp_path, monkeypatch):
    """Someone who may write in the folder makes it right before the ln: it would point nowhere once we are done."""
    tools, f, sh, real = tmp_path / "bin", tmp_path / "d/a.py", LocalShell(), shutil.which("ln")
    tools.mkdir()
    f.parent.mkdir()
    (tools / "ln").write_text(f'#!/bin/bash\n{real} -s -- "$2" "$3"\nexec {real} "$@"\n')
    (tools / "ln").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    got = edit.save(sh, str(f), "mine\n", "")
    assert f.is_symlink() and not f.exists() and not got["saved"] and got["conflict"], got
    f.unlink()
    with pytest.raises(FsError, match="exists"):
        edit.new_file(sh, str(f), "mine\n")
    assert [x.name for x in f.parent.iterdir()] == ["a.py"]


@pytest.mark.parametrize("line", ['{real} "$@"; exit 1', "exit 127"], ids=["after its answer", "at its start"])
@pytest.mark.parametrize("base", [b"one\n", b""], ids=["there already", "new"])
def test_a_save_that_cannot_tell_the_time_is_still_said(tmp_path, monkeypatch, line, base):
    """The text is in place by then: only the last look at the file's time fails."""
    tools, f, real = tmp_path / "bin", tmp_path / "a.py", shutil.which("stat")
    tools.mkdir()
    if base:
        f.write_bytes(base)
    (tools / "stat").write_text(f"""#!/bin/bash
read -r now 2> /dev/null < {f}
[ "$now" != two ] || {{ {line.format(real=real)}; }}
exec {real} "$@"
""")
    (tools / "stat").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    assert edit.save(LocalShell(), str(f), "two\n", sha(base) if base else "")["saved"]
    assert f.read_bytes() == b"two\n"


@pytest.mark.parametrize("name", ["-n", "--help", "-", "a b.py"])
def test_stat_reports_odd_names_as_they_are(tmp_path, name):
    """code.stat says whether each open file still exists (app/src/components/code/watch.ts watches open tabs with
    it): a name that starts with a dash is found, with its real sha."""
    f = tmp_path / name
    f.write_bytes(b"x\n")
    (st,) = edit.stat(LocalShell(), [str(f)])
    assert st.exists and st.sha == sha(b"x\n") and st.path == str(f)


@pytest.mark.parametrize("name", ["a\tb.py", "a\nb.py", "c\\d.py", "tab\tand\nnewline"])
def test_stat_reports_names_with_a_tab_or_newline(tmp_path, name):
    """code.stat answers for every open file, whatever its name holds, so the watch never takes a file with a
    tab in its name for one that was deleted."""
    f = tmp_path / name
    f.write_bytes(b"x\n")
    gone = tmp_path / ("gone " + name)
    got = edit.stat(LocalShell(), [str(f), str(gone)])
    assert [(s.path, s.exists, s.sha) for s in got] == [(str(f), True, sha(b"x\n")), (str(gone), False, "")], got


@pytest.mark.parametrize("data", [b"#!/bin/bash\necho one\r\necho two\n", b"a\r\nb\n", b"a\nb\r\n"])
def test_a_file_with_mixed_line_ends_saves_back_unchanged(data):
    """a script with one CRLF line pasted into an LF file saves back byte for byte."""
    text, eol, lossy, reason = edit.decode(data, len(data), 1 << 20, True)
    assert not lossy and reason == ""
    assert edit.encode(text, eol) == data


def test_saving_unchanged_texts_with_any_line_ends_keeps_their_bytes():
    """The round-trip property over random lines with any mix of LF, CRLF, lone CR and CR before CRLF (the
    property above makes files all CRLF or all LF, which is how mixed line ends got past it)."""
    rng = random.Random(1503)
    for case in range(CASES):
        parts = []
        for _ in range(rng.randint(1, 6)):
            parts.append(random_text(rng, 8, chars="ab \t\u00e9;", least=0))
            parts.append(rng.choice(["\n", "\r\n", "\r", "\r\r\n", "\n\r"]))
        data = "".join(parts[:rng.randint(1, len(parts))]).encode()
        text, eol, lossy, reason = edit.decode(data, len(data), 1 << 20, True)
        assert not lossy and edit.encode(text, eol) == data, (case, data)


@pytest.mark.parametrize("name", ["C:\\Users\\jdoe.txt", "a\\b.py"])
def test_a_file_with_a_backslash_in_its_name_opens(tmp_path, name):
    """Files copied from Windows keep backslashes in their names; Linux allows them, so Code opens them."""
    f = tmp_path / name
    f.write_bytes(b"x\n")
    assert edit.open_file(LocalShell(), str(f)).sha == sha(b"x\n")


def test_a_full_disk_leaves_the_file_as_it_was_and_says_so(tmp_path):
    """A15: disk quota full while saving: nothing half written, the error says so, no temporary file left."""
    f = tmp_path / "train.py"
    f.write_bytes(b"print('old')\n")
    o = edit.open_file(LocalShell(), str(f))
    with pytest.raises(FsError):
        edit.save(FullDisk(), str(f), "x = 1\n" * 4000, o.sha)
    assert f.read_bytes() == b"print('old')\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["train.py"]


def test_a_new_file_on_a_full_disk_is_an_error_not_a_half_file(tmp_path):
    """New file: on a full disk the call fails; it never reports a new file that holds only part of the text."""
    f = tmp_path / "new.py"
    with pytest.raises(FsError):
        edit.new_file(FullDisk(), str(f), "y = 2\n" * 4000)


@pytest.mark.parametrize("out", ["", "SAVED\n", "Welcome to the cluster\n", "SAVED abc\n", "CONFLICT\n",
                                 "\x00\xff junk\n"], ids=repr)
def test_a_save_answer_that_is_junk_is_a_save_error(out):
    """en.json backend.code.saveFailed: an answer that isn't SAVED/CONFLICT with sha and time is 'Could not save the
    file', never a traceback or a save that looks done."""
    with pytest.raises(FsError, match="Could not save the file"):
        edit.save(Answers(out), "/home/jdoe/a.py", "x\n", "0" * 64)


def test_a_save_the_cluster_refuses_shows_the_clusters_words():
    with pytest.raises(FsError, match="Disk quota exceeded"):
        edit.save(Answers("", "cat: write error: Disk quota exceeded\n", 1), "/home/jdoe/a.py", "x\n", "0" * 64)


@pytest.mark.parametrize("out", ["", "hello\n", "META 1 2 1\n", "META 3 4 1 abc extra\n"], ids=repr)
def test_an_open_answer_that_is_junk_is_an_open_error(out):
    """en.json backend.code.openFailed: a first line that isn't META with 4 fields is 'Could not open the file'."""
    with pytest.raises(FsError, match="Could not open the file"):
        edit.open_file(Answers(out), "/home/jdoe/a.py")


def test_bytes_that_do_not_match_their_sha_are_never_shown_as_the_file():
    """en.json changedWhileRead: the file changed between the sha and the read, so it must be opened again."""
    import base64
    out = f"META 3 1700000000 1 {sha(b'old')}\n{base64.b64encode(b'new').decode()}"
    with pytest.raises(FsError, match="changed while it was read"):
        edit.open_file(Answers(out), "/home/jdoe/a.py")
