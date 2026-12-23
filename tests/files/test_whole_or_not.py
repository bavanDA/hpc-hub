"""A copy that breaks off changes nothing: no part of a file under its real name, no Done for what isn't there, and
nobody gets more access than before. Real files, the local bash stands in for the clusters."""

import io
import os
import re
import shutil
import stat
import subprocess
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_hub.agents import chat_copy
from hpc_hub.api.methods import files_copy, projects_local
from hpc_hub.core import noted, stall
from hpc_hub.files import place, transfer
from hpc_hub.projects import from_laptop
from tests.helpers import LocalShell, mac_tools, on_linux_cluster

pytestmark = on_linux_cluster


def seen(folder) -> dict:
    """What a person sees in folder: a file's bytes, None for a folder. A killed local bash can't clean its hidden
    folder up; over ssh the cluster's own shell does."""
    return {str(p.relative_to(folder)): None if p.is_dir() else p.read_bytes() for p in sorted(folder.rglob("*"))
            if ".hpchub-" not in str(p)}


def mode(p) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def between(src, dst, answer=""):
    transfer.copy(LocalShell(), str(src), LocalShell(), str(dst), transfer.Progress(), answer=answer)


def project(src, dst, answer=""):
    transfer.copy_here(LocalShell(), str(src), str(dst), transfer.Progress(), answer=answer)


def paste(src, dst, answer=""):
    t = files_copy.Transfer("1", src.name, "cluster")
    files_copy._on_cluster(t, LocalShell(), str(src), str(dst), src.name, src.is_dir(), answer)


ROADS = {"between clusters": between, "a project": project, "a paste": paste}
# a project goes to another group's folder with rsync --chown and stat -c, also on a Mac
gnu = pytest.mark.gnu
EACH_ROAD = [pytest.param(road, marks=gnu if road == "a project" else ()) for road in ROADS]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(files_copy, "emit", lambda t: None)


@pytest.fixture
def two(tmp_path):
    """The folder res in src and in dst, with other content."""
    src, dst = tmp_path / "src" / "res", tmp_path / "dst" / "res"
    for d, text in ((src, b"new" * 100_000), (dst, b"old")):
        (d / "sub").mkdir(parents=True)
        (d / "model.bin").write_bytes(text)
        (d / "sub" / "k").write_bytes(text)
    (src / "only-new").write_bytes(b"n" * 200_000)
    return src, dst


@pytest.mark.parametrize("answer", ["", "replace", "skip"])
@pytest.mark.parametrize("cut", ["part of a file", "between two files", "the end, and the source had failed"])
def test_a_copy_that_breaks_off_changes_nothing_and_the_next_one_is_whole(two, monkeypatch, answer, cut):
    src, dst = two
    if not answer:
        shutil.rmtree(dst)
    before, real = seen(dst.parent), transfer.pack_command
    if cut == "between two files":
        with io.BytesIO(subprocess.run(["tar", "cf", "-", "-C", str(src), "."], capture_output=True).stdout) as f:
            size = [m.offset for m in tarfile.open(fileobj=f) if m.isfile()][-1]
    else:
        size = 150_000 if cut == "part of a file" else 10**9
    with monkeypatch.context() as m:
        m.setattr(transfer, "pack_command", lambda *a: f"{{ {real(*a)}; }} | head -c {size}; echo gone >&2; exit 1")
        with pytest.raises(transfer.TransferError):
            between(src, dst.parent, answer)
    assert seen(dst.parent) == before
    between(src, dst.parent, answer)
    want = seen(src)
    if answer == "skip":
        want |= {"model.bin": b"old", "sub/k": b"old"}
    assert seen(dst) == want


def test_a_folder_copied_onto_itself_through_two_clusters_stays_as_it_is(two):
    """Two clusters can see one disk: what the copy unpacks aside isn't read again."""
    src, _ = two
    before = seen(src)
    aside = src / ".hpchub-new-abc123ABC456"  # another copy at work
    aside.mkdir()
    (aside / "x").write_text("x")
    between(src, src.parent, "replace")
    assert seen(src) == before
    between(src, src.parent.parent / "other")
    assert not list((src.parent.parent / "other").rglob(".hpchub*"))


@gnu
def test_a_file_that_cant_be_read_is_said_and_the_rest_arrives(two):
    if os.geteuid() == 0:
        pytest.skip("root reads everything")
    src, dst = two
    (src / "only-new").chmod(0)
    for road in ROADS.values():
        with pytest.raises((transfer.TransferError, RuntimeError)):
            road(src, dst.parent, "replace")
        assert (dst / "model.bin").read_bytes() == b"new" * 100_000 and not (dst / "only-new").exists()
        (dst / "model.bin").write_bytes(b"old")


@pytest.mark.parametrize("road", EACH_ROAD)
def test_replace_in_a_folder_leaves_who_may_open_what(two, road):
    src, dst = two
    (dst / "model.bin").chmod(0o600)
    for d in (dst, dst / "sub"):
        d.chmod(0o700)
    acl = shutil.which("setfacl") and subprocess.run(
        ["setfacl", "-m", "u:nobody:rw", str(dst / "sub" / "k")], capture_output=True).returncode == 0

    def who():
        return subprocess.run(["getfacl", "-cp", str(dst / "sub" / "k")], capture_output=True).stdout if acl else b""
    was = who()
    ROADS[road](src, dst.parent, "replace")
    assert seen(dst) == seen(src)
    assert [oct(mode(p)) for p in (dst, dst / "sub", dst / "model.bin")] == ["0o700", "0o700", "0o600"]
    assert who() == was


@pytest.mark.parametrize("road", EACH_ROAD)
@pytest.mark.parametrize("answer", ["", "replace", "skip"])
def test_a_private_folder_that_is_new_there_stays_private(tmp_path, road, answer):
    src = tmp_path / "id"
    src.mkdir(mode=0o700)
    (src / "tool.txt").write_text("x")
    ROADS[road](src, tmp_path / "there" if road != "a paste" else _made(tmp_path / "there"), answer)
    assert mode(tmp_path / "there" / "id") == 0o700 and (tmp_path / "there" / "id" / "tool.txt").read_text() == "x"


def _made(folder):
    folder.mkdir()
    return folder


@pytest.mark.parametrize("road", EACH_ROAD)
@pytest.mark.parametrize("answer", ["", "replace", "skip"])
def test_every_name_arrives_whatever_it_begins_with(two, road, answer):
    src, dst = two
    names = ["#a", ";b", "#dir/;x", ";dir/k", "-c", " d"]
    for name in names:
        (src / name).parent.mkdir(exist_ok=True)
        (src / name).write_text(name)
    for name in ("#link", ";link"):
        (src / name).symlink_to("model.bin")
    (src / "#empty").mkdir()
    if not answer:
        dst = _made(dst.parent / "other") / "res"
    ROADS[road](src, dst.parent, answer)
    old = {"model.bin": b"old", "sub/k": b"old", "#link": b"old", ";link": b"old"} if answer == "skip" else {}
    assert seen(dst) == seen(src) | old
    assert os.readlink(dst / "#link") == os.readlink(dst / ";link") == "model.bin"


@pytest.mark.parametrize("road", EACH_ROAD)
def test_what_is_missing_leaves_the_folder_itself_as_it_is(two, road):
    src, dst = two
    src.chmod(0o777)
    dst.chmod(0o2750)
    was = dst.stat()
    ROADS[road](src, dst.parent, "skip")
    now = dst.stat()
    assert (dst / "only-new").exists() and (oct(now.st_mode), now.st_gid) == (oct(was.st_mode), was.st_gid)


@gnu
@pytest.mark.parametrize("road", ["a project", "a paste"])
def test_a_name_that_rsync_passes_over_is_told(two, tmp_path, monkeypatch, road):
    """rsync ends well, though a file of the list isn't there."""
    src, dst = two
    os.mkfifo(src / "pipe")  # no file: it is left out as before
    (src / "other").write_text("other")
    rsync = _made(tmp_path / "rsync-bin") / "rsync"
    rsync.write_text(f'#!/bin/bash\n{shutil.which("rsync")} "$@" && find "${{!#}}" -name only-new -delete\n')
    rsync.chmod(0o755)
    with monkeypatch.context() as m:
        m.setenv("PATH", f"{rsync.parent}:{os.environ['PATH']}")
        with pytest.raises((transfer.TransferError, RuntimeError), match="only-new: it did not arrive"):
            ROADS[road](src, dst.parent, "skip")
    assert (dst / "other").read_text() == "other" and not (dst / "only-new").exists()
    ROADS[road](src, dst.parent, "skip")
    assert (dst / "only-new").exists() and not (dst / "pipe").exists()


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_file_and_a_folder_of_one_name_inside_a_folder_both_stay(two, road):
    src, dst = two
    (src / "x").mkdir()
    (src / "x" / "in").write_text("new")
    (dst / "x").write_text("my notes")
    (src / "y").write_text("new")
    (dst / "y").mkdir()
    ROADS[road](src, dst.parent, "skip")
    assert (dst / "x").read_text() == "my notes" and (dst / "y").is_dir() and (dst / "only-new").exists()
    with pytest.raises((transfer.TransferError, RuntimeError), match="could not be put in place"):
        ROADS[road](src, dst.parent, "replace")
    assert (dst / "x").read_text() == "my notes" and (dst / "y").is_dir()
    assert (dst / "model.bin").read_bytes() == b"new" * 100_000


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_link_to_a_folder_inside_the_folder_stays_that_link(two, tmp_path, road):
    src, dst = two
    (dst / "sub").rename(tmp_path / "far")
    (dst / "sub").symlink_to(tmp_path / "far")
    (src / "sub" / "deep").mkdir()
    (src / "sub" / "deep" / "f").write_text("f")
    ROADS[road](src, dst.parent, "replace")
    assert (dst / "sub").is_symlink() and sorted(p.name for p in (tmp_path / "far").iterdir()) == ["deep", "k"]
    assert (tmp_path / "far" / "k").read_bytes() == b"new" * 100_000


def _many(tmp_path, n):
    src, dst = tmp_path / "src" / "res", tmp_path / "dst" / "res"
    for d, text in ((src, "new"), (dst, "old!")):
        d.mkdir(parents=True)
        for i in range(n):
            (d / str(i)).write_text(text)
    return src, dst, lambda: sum((dst / str(i)).read_text() == "new" for i in range(n))


def _program(tmp_path, monkeypatch, name, text):
    """A stand-in for one program that the copy runs; {real} in text is the real one."""
    real = shutil.which(name)
    at = _made(tmp_path / f"{name}-bin") / name
    at.write_text("#!/bin/bash\n" + text.replace("{real}", str(real)))
    at.chmod(0o755)
    monkeypatch.setenv("PATH", f"{at.parent}:{os.environ['PATH']}")


def _each_file_takes_a_moment(tmp_path, monkeypatch):
    """So the copy is never done before Stop comes, however late: it looks at each file with cmp first."""
    _program(tmp_path, monkeypatch, "cmp", 'sleep 0.05; exec {real} "$@"\n')


def _run(road, src, dst, p, ssh=None, said=lambda p: None):
    ssh = ssh or LocalShell()
    if road == "a paste":
        files_copy._on_cluster(files_copy.Transfer("1", "res", "cluster", progress=p), ssh, str(src),
                               str(dst.parent), "res", True, "replace")
    elif road == "a project":
        transfer.copy_here(ssh, str(src), str(dst.parent), p, said, answer="replace")
    else:
        transfer.copy(LocalShell(), str(src), ssh, str(dst.parent), p, said, answer="replace")


def test_putting_many_files_in_place_is_no_stall(tmp_path, monkeypatch):
    monkeypatch.setattr(stall, "STALL_LIMIT", 3)  # it says how far it is once a second
    src, dst, new = _many(tmp_path, 300)
    p, said = transfer.Progress(), []
    transfer.copy(LocalShell(), str(src), LocalShell(), str(dst.parent), p, lambda p: said.append(
        transfer.placing_line(p)), answer="replace")
    assert new() == 300 and p.end == "0 300 300 0 0 0 0 0"
    assert "Putting files in place: 100 of 300" in said


@pytest.mark.parametrize("road", EACH_ROAD)
def test_stop_while_files_go_to_their_places_stops_and_says_how_many(tmp_path, monkeypatch, road):
    _each_file_takes_a_moment(tmp_path, monkeypatch)
    src, dst, new = _many(tmp_path, 1500)
    p = transfer.Progress()

    def stop():
        while p.placed < 20 and not p.finished:
            time.sleep(0.02)
        p.cancelled.set()
    threading.Thread(target=stop, daemon=True).start()
    with pytest.raises((transfer.TransferError, RuntimeError), match="Cancelled. Already done before that") as e:
        _run(road, src, dst, p)
    n = new()  # it has really ended
    said = int(re.search(r"(\d+) replaced", str(e.value))[1])
    assert 20 <= n < 1500 and abs(said - n) <= 1
    time.sleep(1)
    assert new() == n and not list(dst.rglob(".*"))


class LosesStop(LocalShell):
    """The first asks to stop don't reach the script: each answers as answers says (0 told, 3 not told though it
    runs, else an exit code, or the connection breaks), and nothing is told."""

    def __init__(self, *answers):
        self.answers, self.asked, self.lines, self.on_ask = list(answers), 0, [], lambda: None
        self.log = self.lines.append

    def on_login(self, command, timeout=60, fast=None):
        if "kill" not in command:
            return self.run(command, timeout)
        self.asked += 1
        self.on_ask()
        if not self.answers:
            return self.run(command, timeout)
        if (code := self.answers.pop(0)) is None:
            raise subprocess.TimeoutExpired(command, timeout)
        said = {0: "hh=stopped\n", 3: "hh=running\n"}.get(code, "")
        return subprocess.CompletedProcess(command, 0 if said else code, said, "")


def _stop_after(p, n):
    threading.Thread(target=lambda: (_until(lambda: p.placed >= n or p.finished), p.cancelled.set()),
                     daemon=True).start()


@pytest.mark.parametrize("road", EACH_ROAD)
def test_stop_is_asked_again_until_the_script_has_heard_it(tmp_path, monkeypatch, road):
    _each_file_takes_a_moment(tmp_path, monkeypatch)
    monkeypatch.setattr(transfer, "STOP_AGAIN", 1)  # longer than the script needs to say that it heard
    src, dst, new = _many(tmp_path, 300)
    p, ssh = transfer.Progress(), LosesStop(0, 0)
    _stop_after(p, 10)
    with pytest.raises((transfer.TransferError, RuntimeError), match="Cancelled. Already done before that"):
        _run(road, src, dst, p, ssh)
    assert ssh.asked == 3 and p.heard and new() < 300 and not list(dst.rglob(".*"))
    assert [x.rsplit(") ", 1)[1] for x in ssh.lines] == ["told"] * 3


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_copy_that_ended_whole_before_it_heard_stop_says_so(tmp_path, monkeypatch, road):
    src, dst, new = _many(tmp_path, 60)
    asked = tmp_path / "asked"  # the last file, 9, waits until Stop was asked for once
    _program(tmp_path, monkeypatch, "cmp", f"""case "${{@: -1}}" in */9)
  for i in {{1..2400}}; do [ ! -e {asked} ] || break; sleep 0.05; done;; esac
exec {{real}} "$@"
""")
    p, ssh = transfer.Progress(), LosesStop(*[0] * 200)
    ssh.on_ask = asked.touch
    _stop_after(p, 10)
    with pytest.raises((transfer.TransferError, RuntimeError), match="Everything was copied before Stop could act"):
        _run(road, src, dst, p, ssh)
    assert new() == 60


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_stop_that_cant_be_sent_says_so_and_goes_on_trying(tmp_path, monkeypatch, road):
    _each_file_takes_a_moment(tmp_path, monkeypatch)
    src, dst, new = _many(tmp_path, 300)
    p, said = transfer.Progress(), []
    monkeypatch.setattr(transfer, "STOP_AGAIN", 0.2)
    monkeypatch.setattr(files_copy, "emit", lambda t: said.append(t.status))
    _stop_after(p, 10)
    with pytest.raises((transfer.TransferError, RuntimeError), match="Cancelled. Already done before that"):
        _run(road, src, dst, p, LosesStop(3, None), lambda p: said.append(transfer.placing_line(p)))
    assert "Stop could not be sent to the cluster yet. Trying again" in said and new() < 300 and not p.unsent


def test_stop_works_where_the_script_cant_hear_the_first_signal_at_all(tmp_path, monkeypatch):
    """A program started with TERM ignored keeps it so, whatever its trap says."""
    _each_file_takes_a_moment(tmp_path, monkeypatch)
    monkeypatch.setattr(transfer, "STOP_AGAIN", 0.2)
    monkeypatch.setattr(LocalShell, "argv", lambda self, command, tty=False: [
        "bash", "-c", 'trap "" TERM; exec bash -c "$1"', "_", command])
    monkeypatch.setattr(LocalShell, "node_argv", LocalShell.argv)
    src, dst, new = _many(tmp_path, 300)
    p = transfer.Progress()
    _stop_after(p, 10)
    with pytest.raises(RuntimeError, match="Cancelled. Already done before that"):
        _run("a paste", src, dst, p)
    assert new() < 300


def test_a_stop_whose_ssh_fails_twice_gives_up(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "STOP_AGAIN", 0.2)
    src, dst, _new = _many(tmp_path, 1500)
    p, ssh = transfer.Progress(), LosesStop(255, 255)
    _stop_after(p, 10)
    with pytest.raises(RuntimeError, match="may still go on"):
        _run("a paste", src, dst, p, ssh)
    assert ssh.asked == 2 and all(x.endswith("failed: no answer") for x in ssh.lines)


def test_stop_asked_many_times_does_no_harm(tmp_path):
    """While a file itself is written, its old text is put back and the hidden folder is cleaned up."""
    for i in range(12):
        src, dst, new = _many(tmp_path / str(i), 40)
        for n in range(40):  # each has a second name, so it is written itself
            os.link(dst / str(n), dst.parent / str(n))
        script = subprocess.Popen(["bash", "-c", files_copy._cp_command(str(src), str(dst.parent), "res", True,
                                                                        "replace")], stdout=subprocess.PIPE)
        p = transfer.Progress()
        for line in script.stdout:
            transfer.hear(p, line)
            if p.placed >= 10:
                break
        time.sleep(i * 0.007)
        drain, first = transfer.Drain(script.stdout, lambda line, p=p: transfer.hear(p, line)), True
        while script.poll() is None:
            subprocess.run(["bash", "-c", transfer.cancel_command(p.note, again=not first)])
            first = False
        drain.join(5)
        assert {(dst / str(n)).read_text() for n in range(40)} == {"new", "old!"}
        assert p.heard and p.end and not p.half and p.replaced == new() and not list(tmp_path.rglob("*hpchub*"))


@pytest.mark.parametrize("script", [transfer.FOLDER_SH, transfer.RECEIVE_SH, files_copy.REPLACE_ONE_SH,
                                    files_copy.NEW_FILE_SH], ids=["a folder", "what arrives", "one file", "a new file"])
def test_while_stop_can_come_the_script_itself_reads_no_dollar_bracket(script):
    """bash 5.2.21 (Ubuntu 24.04) breaks when a signal with a trap comes while it reads $(...) or <(...): about one
    Stop in a thousand, so no run of a copy shows it for sure. `...` is read in another way."""
    before, stop, after = script.partition("\ntrap stop ")
    assert stop
    # these run in a `...` of their own, which has no trap, or once the signals are off (finish)
    elsewhere = {"access_of", "passes_on", "over"}
    found, name = set(), ""
    for part, text in (("before", before), ("after", after)):
        for line in text.split("\n"):
            if start := re.match(r"(\w+)\(\) \{", line):
                name = start[1]
            if re.search(r"\$\((?!\()|<\(", re.sub(r"(^|\s)#.*", "", line)) and (name or part == "after"):
                found.add(name or line)
            if line == "}" or start and line.split("  #")[0].rstrip().endswith("}"):
                name = ""
    assert {n for n in found if not n.startswith("hh_")} == elsewhere


def _from_here(src, dst, p=None):
    def send(out):
        from_laptop.pack_paths([(str(src), ".")], out)
        out.write(transfer.WHOLE)
    projects_local._stream(SimpleNamespace(ssh=LocalShell()), transfer.receive_command(
        str(dst.parent), "res", True, "replace"), send, "res", p or transfer.Progress())


def test_files_from_this_computer_go_to_their_places_without_a_stall_and_stop_when_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(stall, "STALL_LIMIT", 3)  # it says how far it is once a second
    src, dst, new = _many(tmp_path, 300)
    _from_here(src, dst)
    assert new() == 300
    _each_file_takes_a_moment(tmp_path, monkeypatch)
    src, dst, new = _many(tmp_path / "again", 1500)
    p = transfer.Progress()

    def stop():
        while new() < 20:
            time.sleep(0.05)
        p.cancelled.set()
    threading.Thread(target=stop, daemon=True).start()
    with pytest.raises(transfer.TransferError, match="Already done before that"):
        _from_here(src, dst, p)
    n = new()
    time.sleep(1)
    assert 20 <= n < 1500 and new() == n


def test_a_copy_whose_cluster_goes_silent_while_it_places_doesnt_say_cancelled(tmp_path, monkeypatch):
    """Nobody knows then what it still does."""
    src, dst, _new = _many(tmp_path, 3)

    class Silent(LocalShell):
        def on_login(self, command, timeout=60, fast=None):
            raise subprocess.TimeoutExpired(command, timeout)
    monkeypatch.setattr(transfer, "receive_command",
                        lambda *a: f'{noted.SH}\necho "PID:$(hh_note $$)"; echo AT:5 9 5 0; cat > /dev/null; sleep 30')
    p = transfer.Progress()
    threading.Timer(1, p.cancelled.set).start()
    with pytest.raises(transfer.TransferError, match="5 of 9 so far.*may still go on"):
        transfer.copy(LocalShell(), str(src), Silent(), str(dst.parent), p, answer="replace")


@gnu
@pytest.mark.parametrize("answer", ["skip", "replace"])
@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_new_folder_that_was_stopped_opens_when_a_copy_completes_it(tmp_path, monkeypatch, road, answer):
    src, dst = tmp_path / "res", _made(tmp_path / "dst")
    src.mkdir(mode=0o755)
    for i in range(3):
        (src / str(i)).write_text(str(i))
    if shutil.which("rsync") is None:
        pytest.skip("no rsync here")
    shim = _made(tmp_path / "bin") / "rsync"  # stopped after the first file
    shim.write_text(f"#!/bin/bash\n{shutil.which('rsync')} --exclude=1 --exclude=2 \"$@\" 2>&1; exit 20\n")
    shim.chmod(0o755)
    with monkeypatch.context() as m, pytest.raises(RuntimeError):
        m.setenv("PATH", f"{shim.parent}:{os.environ['PATH']}")
        paste(src, dst)
    assert mode(dst / "res") == 0o700 and (dst / "res" / "0").exists() and not (dst / "res" / "1").exists()
    ROADS[road](src, dst, answer)
    assert mode(dst / "res") == 0o755 and sorted(p.name for p in (dst / "res").iterdir()) == ["0", "1", "2"]
    (dst / "res").chmod(0o700)  # closed by its owner: no copy opens it
    ROADS[road](src, dst, answer)
    assert mode(dst / "res") == 0o700


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_new_file_gets_what_its_folder_gives(two, road):
    src, dst = two
    (src / "sub" / "new").write_text("new")
    (src / "sub" / "deep").mkdir()
    (src / "sub" / "deep" / "f").write_text("f")
    if not shutil.which("setfacl") or subprocess.run(["setfacl", "-d", "-m", "u:nobody:r", str(dst / "sub")],
                                                     capture_output=True).returncode:
        pytest.skip("no access lists here")
    groups = [g for g in os.getgroups() if g != os.getgid()]
    if groups:
        os.chown(dst / "sub", -1, groups[0])
        (dst / "sub").chmod(0o2770)
    ROADS[road](src, dst.parent, "skip")
    (dst / "sub" / "plain").write_text("made there")

    def who(p):
        return p.stat().st_gid, subprocess.run(["getfacl", "-cp", str(p)], capture_output=True).stdout
    assert who(dst / "sub" / "new") == who(dst / "sub" / "plain")
    assert (dst / "sub" / "deep" / "f").stat().st_gid == (dst / "sub" / "plain").stat().st_gid
    assert not list(dst.rglob(".*"))


@gnu
@pytest.mark.parametrize("road", EACH_ROAD[1:])
def test_add_what_is_missing_copies_only_that(two, tmp_path, monkeypatch, road):
    src, dst = two
    if shutil.which("rsync") is None:
        pytest.skip("no rsync here")
    shim, log = _made(tmp_path / "bin") / "rsync", tmp_path / "log"
    shim.write_text(f"#!/bin/bash\n{shutil.which('rsync')} --log-file={log} \"$@\"\n")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}:{os.environ['PATH']}")
    ROADS[road](src, dst.parent, "skip")
    assert (dst / "only-new").exists() and (dst / "model.bin").read_bytes() == b"old"
    assert "only-new" in log.read_text() and "model.bin" not in log.read_text()


# an end is proved, not assumed

SHIM = """#!/bin/bash
PATH=$SHIM_REAL
exec 9>> "$SHIM_LOG.lock"; flock 9; echo "$0 $*" | tr '\\n' ' ' >> "$SHIM_LOG"; echo >> "$SHIM_LOG"
n=$(wc -l < "$SHIM_LOG"); exec 9>&-
me=${0##*/}
if [ "$n" = "$SHIM_AT" ]; then
  [ -z "$SHIM_STOP" ] || kill -TERM "$(cat "$SHIM_LOG.pid")"
  # cut off part way, as a full disk or a signal does it
  if [ "$me" = cat ]; then cat "$@" | head -c 2; fi
  if [ "$me" = dd ]; then dd "$@" bs=1 count=2 2> /dev/null; fi
  echo "$me: planned failure" >&2; exit 1
fi
exec "$me" "$@"
"""
TOOLS = ("dd mktemp stat chmod chgrp mkdir mv cp cat rm cmp touch readlink getfattr find rsync tar tee tail tr base64 "
         "hostname").split()


def _shims(tmp_path):
    bin_ = _made(tmp_path / "shims")
    for name in TOOLS:
        if shutil.which(name):
            (bin_ / name).write_text(SHIM)
            (bin_ / name).chmod(0o755)
    return bin_


def _hard(tmp_path):
    """A folder in which each way of placing a file is needed: whole, in place, near its folder, new, the same."""
    src, dst = tmp_path / "src" / "res", tmp_path / "dst" / "res"
    for d, text in ((src, "new"), (dst, "old!")):
        (d / "sub").mkdir(parents=True)
        for name in ("a", "linked", "sub/k"):
            (d / name).write_text(text)
        (d / "same").write_text("same")
    (src / "fresh").write_text("new")
    (src / "newdir").mkdir()
    (src / "newdir" / "f").write_text("new")
    (src / "newdir").chmod(0o555)
    (src / "sub" / "fresh").write_text("new")
    os.link(dst / "linked", tmp_path / "other-name")
    if shutil.which("setfacl"):
        subprocess.run(["setfacl", "-d", "-m", "u:nobody:r", str(dst / "sub")], capture_output=True)
    return src, dst


SCRIPTS = {
    "between clusters": lambda src, dst: (
        f"{{ {transfer.pack_command(str(src))}; printf whole.; }} > {dst.parent}/tar",
        f"{transfer.receive_command(str(dst.parent), 'res', True, 'replace')} < {dst.parent}/tar"),
    "one cluster": lambda src, dst: ("true", transfer.folder_script(str(src), str(dst.parent), "res", "replace")),
    "add what is missing": lambda src, dst: (
        "true", transfer.folder_script(str(src), str(dst.parent), "res", "skip")),
}
REPLACED, ADDED = {"a", "linked", "sub/k"}, {"fresh", "newdir/f", "sub/fresh"}


@gnu
@pytest.mark.parametrize("stop", [False, True], ids=["", "and Stop"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_whichever_command_fails_the_last_line_says_what_is_on_the_disk(tmp_path, script, stop):
    """Each program the script starts fails once, one run for each. The end is only "all done" when all is there,
    its numbers are what is on the disk, and what was there is there in its old or its new form."""
    bin_ = _shims(tmp_path)

    def go(at):
        top = _made(tmp_path / f"run{at}")
        src, dst = _hard(top)
        before, run = SCRIPTS[script](src, dst)
        same = (dst / "same").stat().st_ino
        subprocess.run(["bash", "-c", before], check=True)
        env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "SHIM_REAL": os.environ["PATH"],
               "SHIM_LOG": str(top / "log"), "SHIM_AT": str(at), "SHIM_STOP": "1" if stop else ""}
        got = subprocess.run(["bash", "-c", f"echo $$ > {top}/log.pid; exec {run}"], env=env, capture_output=True,
                             text=True, errors="replace", timeout=60)
        calls = (top / "log").read_text().splitlines()
        p = transfer.Progress()
        for line in got.stdout.splitlines():
            transfer.hear(p, line.encode())
        case = (at, calls[at - 1] if 0 < at <= len(calls) else "", got.stdout[-300:], got.stderr[-600:])
        now = {n: (dst / n).read_text() for n in REPLACED | ADDED if (dst / n).exists()}
        done = {n for n in REPLACED if now[n] == "new"}, {n for n in ADDED if n in now}
        want = (set() if script == "add what is missing" else REPLACED), ADDED
        if not p.begun:  # it ended before it looked at anything, and may not say that all is done
            assert got.returncode and not p.end and done == (set(), set()) and not list(dst.rglob(".*")), case
            return calls, False, got
        assert p.end, case
        assert {now[n] for n in REPLACED if not (p.half and p.half[0].endswith(n))} <= {"new", "old!"}, (now, case)
        assert all(now[n] == "new" for n in done[1]) and (dst / "same").read_text() == "same", (now, case)
        assert p.half is None or Path(p.half[1]).read_text() == "old!", case
        again = (dst / "same").stat().st_ino != same  # replaced by the same, when they couldn't be compared
        assert (p.replaced, p.added) == (len(done[0]) + again, len(done[1])), (done, case)
        proved = place.account(p.end)
        assert not proved or done == want, (done, case)
        assert proved == (got.returncode == 0), case
        left = [x for x in dst.rglob(".*") if not (p.half and str(x) == p.half[1])]
        assert not left or (not proved and "remove" in got.stderr or "rm" in case[1]), (left, case)
        subprocess.run(["chmod", "-R", "u+rwX", str(top)], check=True)
        return calls, proved, got
    calls, proved, got = go(0)
    assert proved, got.stderr
    with ThreadPoolExecutor(8) as pool:
        ends = list(pool.map(go, range(1, len(calls) + 1)))
    ran = {Path(c.split()[0]).name for c in calls}  # how many depends on the machine: getfattr isn't everywhere
    assert {"stat", "mkdir", "mv", "chmod", "rm"} <= ran and any(not proved for _, proved, _ in ends)


FAKE_SRUN = """#!/usr/bin/python3
# as the real one: TERM and HUP, or no one to write to, kill every program of the step; USR1 goes to the first of them
import os, signal, subprocess, sys
args = [a for a in sys.argv[1:] if not a.startswith("--")]
p = subprocess.Popen(args, start_new_session=True, stdout=subprocess.PIPE)
def kill(*_):
    os.killpg(p.pid, signal.SIGKILL); os._exit(143)
signal.signal(signal.SIGTERM, kill); signal.signal(signal.SIGHUP, kill)
def tell(*_):
    p.send_signal(signal.SIGUSR1); open(__file__ + "-asked", "w").close()
signal.signal(signal.SIGUSR1, tell)
while data := os.read(p.stdout.fileno(), 65536):
    try:
        os.write(1, data)
    except OSError:
        kill()
sys.exit(p.wait())
"""


@pytest.fixture
def srun(tmp_path, monkeypatch):
    bin_ = _made(tmp_path / "srun-bin")
    (bin_ / "srun").write_text(FAKE_SRUN)
    (bin_ / "srun").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    return bin_ / "srun-asked"  # there once Stop has reached the step


def _on_node(src, dst, p, answer="replace"):
    transfer.copy_here(LocalShell(), str(src), str(dst.parent), p, job="7", answer=answer)


def _until(f, secs=120):  # long: in a thread of its own its end means that Stop is never asked for
    end = time.monotonic() + secs
    while not f() and time.monotonic() < end:
        time.sleep(0.01)
    assert f()


@gnu
def test_stop_on_a_jobs_node_stops_after_a_file_and_leaves_nothing_hidden(tmp_path, monkeypatch, srun):
    _each_file_takes_a_moment(tmp_path, monkeypatch)
    src, dst, new = _many(tmp_path, 1000)
    p = transfer.Progress()
    threading.Thread(target=lambda: (_until(lambda: p.placed >= 20), p.cancelled.set()), daemon=True).start()
    with pytest.raises(transfer.TransferError, match="Already done before that") as e:
        _on_node(src, dst, p)
    assert int(re.search(r"(\d+) replaced", str(e.value))[1]) == new() < 1000 and not list(dst.rglob(".*"))


def _in_place(tmp_path, mb=200):
    src, dst = _made(tmp_path / "src") / "res", _made(tmp_path / "dst") / "res"
    for d, byte in ((src, b"N"), (dst, b"O")):
        d.mkdir()
        (d / "f").write_bytes(byte * mb * 1024 * 1024)
    os.utime(dst / "f", (1, 1))  # rsync takes the same size and time for the same file
    os.link(dst / "f", dst / "g")
    return src, dst


@gnu
@pytest.mark.parametrize("closed", [False, True], ids=["Stop", "the app closed"])
def test_a_file_written_in_place_on_a_jobs_node_ends_whole(tmp_path, monkeypatch, srun, closed):
    src, dst = _in_place(tmp_path)
    size = (dst / "f").stat().st_size
    p, started = transfer.Progress(), []

    class Shell(LocalShell):
        def argv(self, command, tty=False):
            started.append(command)
            return super().argv(command)
    got = []

    def go():
        try:
            transfer.copy_here(Shell(), str(src), str(dst.parent), p, job="7", answer="replace")
        except transfer.TransferError as e:
            got.append(str(e))
    if closed:  # nobody reads what it says any more
        line = transfer.rsync_command(str(src), str(dst.parent), job="7", answer="replace")
        app = subprocess.Popen(["bash", "-c", line], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _until(lambda: (dst / "f").open("rb").read(1) == b"N")
        app.stdout.close()
        app.stderr.close()
        app.wait(60)
    else:
        # the new text waits half way until Stop has reached the step, so the copy is never whole before Stop comes
        _program(tmp_path, monkeypatch, "dd", f"""from=${{1#if=}}
if [ "$from" != "$1" ] && [ "$(head -c 1 -- "$from" 2> /dev/null)" = N ]; then
  exec > "${{2#of=}}"
  head -c {size // 2} -- "$from"; touch {tmp_path}/half
  for i in {{1..2400}}; do [ ! -e {srun} ] || break; sleep 0.05; done
  exec tail -c {size - size // 2} -- "$from"
fi
exec {{real}} "$@"
""")
        t = threading.Thread(target=go)
        t.start()
        _until((tmp_path / "half").exists)
        p.cancelled.set()
        t.join(180)
        assert srun.exists() and got and got[0].startswith("Everything was copied before Stop")
    raw = (dst / "f").read_bytes()
    assert len(raw) == size and raw.count(raw[:1]) == size
    if not closed:
        assert raw[:1] == b"N"
    _until(lambda: not list(dst.rglob(".*")), 10)


@gnu
def test_a_new_folder_stopped_on_a_jobs_node_holds_no_half_file(tmp_path, monkeypatch, srun):
    if shutil.which("rsync") is None:
        pytest.skip("no rsync here")
    src, dst = _made(tmp_path / "src") / "res", _made(tmp_path / "dst") / "res"
    src.mkdir()
    for i in range(6):
        (src / str(i)).write_bytes(b"\1" * 20 * 1024 * 1024)
    os.truncate(src / "5", 2 * 1024 ** 3)  # minutes for the last one: it is never done before Stop comes
    slow = tmp_path / "slow"  # two seconds for each of the others, until Stop has come
    slow.touch()
    _program(tmp_path, monkeypatch, "rsync", f'[ ! -e {slow} ] || set -- --bwlimit=10m "$@"\nexec {{real}} "$@"\n')
    p = transfer.Progress()
    threading.Thread(target=lambda: (_until(lambda: (dst / "1").exists()), p.cancelled.set()), daemon=True).start()
    with pytest.raises(transfer.TransferError, match="Cancelled"):
        _on_node(src, dst, p, "")
    names = sorted(x.name for x in dst.iterdir())
    assert names[0].startswith(".hpchub-filling-") and set(names[1:]) < set("012345"), names
    assert {(dst / n).stat().st_size for n in names[1:]} == {20 * 1024 * 1024}
    slow.unlink()
    os.truncate(src / "5", 1)
    _on_node(src, dst, transfer.Progress(), "skip")
    assert sorted(x.name for x in dst.iterdir()) == list("012345")


@gnu
@pytest.mark.parametrize("answer", ["", "replace", "skip"])
@pytest.mark.parametrize("job", ["", "7"])
def test_stop_ends_rsync_in_the_middle_of_its_line(two, tmp_path, monkeypatch, srun, job, answer):
    """The last word of the script came on the same line as rsync's progress, and nobody read it."""
    src, dst = two
    rsync = _made(tmp_path / "rsync-bin") / "rsync"
    rsync.write_text(f"#!/bin/bash\nprintf '\\r  1,000  45%%'; touch {tmp_path}/started; exec sleep 60\n")
    rsync.chmod(0o755)
    monkeypatch.setenv("PATH", f"{rsync.parent}:{os.environ['PATH']}")
    to = dst.parent if answer else _made(tmp_path / "other")
    p = transfer.Progress()
    threading.Thread(target=lambda: (_until((tmp_path / "started").exists), p.cancelled.set()), daemon=True).start()
    start = time.monotonic()
    with pytest.raises(transfer.TransferError) as e:
        transfer.copy_here(LocalShell(), str(src), str(to), p, job=job, answer=answer)
    assert str(e.value) == "Cancelled" and time.monotonic() - start < 20
    assert not list(to.rglob(".hpchub-new-*"))


@gnu
def test_what_a_killed_copy_left_goes_when_the_folder_is_completed(tmp_path):
    src, dst = _made(tmp_path / "res"), _made(tmp_path / "dst") / "res"
    (src / "x").write_text("x")
    dst.mkdir(mode=0o700)
    hidden = _made(dst / ".hpchub-new-abcdefABCDEF")
    (hidden / ".x.half").write_text("ha")
    (dst / ".hpchub-filling-abcdefABCDEF").write_text(hidden.name + "\n")
    for f in (hidden / ".x.half", hidden):
        os.utime(f, (1, 1))
    _made(dst / ".hpchub-new-of-another")  # not named there: whoever made it takes it away
    project(src, dst.parent, "skip")
    assert sorted(x.name for x in dst.iterdir()) == [".hpchub-new-of-another", "x"]


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_persons_own_file_with_such_a_name_is_copied_and_opens_nothing(two, road):
    src, dst = two
    for name in (".hpchub-new-folder", ".hpchub-new-abc123", ".hpchub-filling-x"):
        (src / name).write_text("mine")
    (dst / ".hpchub-new-folder").write_text("")
    dst.chmod(0o700)
    ROADS[road](src, dst.parent, "replace")
    assert all((dst / n).read_text() == "mine" for n in (".hpchub-new-folder", ".hpchub-new-abc123"))
    assert mode(dst) == 0o700


@pytest.mark.parametrize("road", EACH_ROAD)
def test_a_pipe_where_a_file_goes_is_named_and_the_rest_arrives(two, road):
    src, dst = two
    (dst / "sub" / "k").unlink()
    os.mkfifo(dst / "sub" / "k")
    with pytest.raises((transfer.TransferError, RuntimeError), match="res/sub/k: "):
        ROADS[road](src, dst.parent, "replace")
    assert (dst / "sub" / "k").is_fifo() and (dst / "only-new").exists()
    assert (dst / "model.bin").read_bytes() == b"new" * 100_000 and not list(dst.rglob(".*"))


def test_a_file_that_replaces_one_says_what_it_did(tmp_path):
    f, dst = tmp_path / "f", _made(tmp_path / "dst")
    f.write_text("new")
    (dst / "f").write_text("old")
    paste(f, dst, "replace")
    assert (dst / "f").read_text() == "new"
    (dst / "f").unlink()
    os.mkfifo(dst / "f")
    with pytest.raises(RuntimeError, match="a pipe or a device"):
        paste(f, dst, "replace")


def test_an_end_that_wasnt_said_is_not_done(tmp_path, monkeypatch):
    """Exit code 0 is no proof: the numbers have to add up to all that was asked for."""
    src = _made(tmp_path / "res")
    (src / "x").write_text("x")
    for said, told in (("", "didn't say how the copy ended"), ("BEGIN:; echo END:0 3 1 1 0 0 0 0", "failed"),
                       ("BEGIN:; echo WRITE:L2EvZgAvYS8uZi5vbGQA", "/a/f was being written.*in /a/.f.old")):
        monkeypatch.setattr(transfer, "receive_command", lambda *a, said=said: f"cat > /dev/null; echo {said}")
        with pytest.raises(transfer.TransferError, match=told):
            between(src, tmp_path / "dst", "replace")


def test_a_row_says_when_no_file_was_done_for_long():
    p = transfer.Progress(to_place=400, placed=40, moved=time.monotonic() - 200)
    assert transfer.placing_line(p) == "Putting files in place: 40 of 400. No file done for 3 minutes"
    p = transfer.Progress(sent=True, moved=time.monotonic() - 250)
    assert transfer.placing_line(p) == "Putting files in place. No file done for 4 minutes"


def test_stop_never_reaches_a_process_that_took_the_number():
    other = subprocess.Popen(["sleep", "30"])

    def stop(note, srun=False):
        return subprocess.run(["bash", "-c", transfer.cancel_command(note, srun)], capture_output=True, text=True,
                              check=True).stdout.strip()
    try:
        note = subprocess.run(["bash", "-c", f"{noted.SH}\nhh_note {other.pid}"], capture_output=True,
                              text=True).stdout.strip()
        machine, number, start = note.split()
        for srun in (False, True):
            assert stop(f"{machine} {number} 12345", srun) == "hh=gone"  # the one it was meant for has ended
            assert stop(f"another {number} {start}", srun) == "hh=elsewhere:another"
        time.sleep(0.2)
        assert other.poll() is None
        assert stop(note) == "hh=stopped" and other.wait(5) == -15
        assert stop(note) == stop(note, True) == "hh=gone"  # it has ended: that is fine
    finally:
        other.kill()


def test_a_stop_that_the_running_script_doesnt_get_says_so():
    """kill can be refused: then nothing was told, and that is what it answers."""
    other = subprocess.Popen(["sleep", "30"])
    try:
        for srun in (False, True):
            note = subprocess.run(["bash", "-c", f"{noted.SH}\nhh_note {other.pid}"], capture_output=True,
                                  text=True).stdout.strip()
            got = subprocess.run(["bash", "-c", f"kill() {{ return 1; }}; {transfer.cancel_command(note, srun)}"],
                                 capture_output=True, text=True)
            assert got.stdout.strip() == "hh=running" and other.poll() is None
    finally:
        other.kill()


@pytest.mark.parametrize("answer", ["", "replace", "skip"])
@pytest.mark.parametrize("road", ["between clusters", "a paste"])
def test_a_mac_as_the_cluster_does_the_same(two, tmp_path, monkeypatch, road, answer):
    src, dst = two
    (src / "to").symlink_to("sub")
    (src / "sub").chmod(0o750)
    src.chmod(0o700)
    if not answer:
        shutil.rmtree(dst)
    monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    ROADS[road](src, dst.parent, answer)
    was = b"old" if answer == "skip" else b"new" * 100_000
    assert (dst / "model.bin").read_bytes() == (dst / "sub" / "k").read_bytes() == was
    assert (dst / "only-new").exists() and os.readlink(dst / "to") == "sub"
    assert not list(dst.parent.rglob(".*")) and (answer or (mode(dst), mode(dst / "sub")) == (0o700, 0o750))


@pytest.mark.parametrize("tools", ["linux", "mac"])
@pytest.mark.parametrize("entries, folder, there", [
    (["proj", "proj/.hid"], False, ["proj", "proj/.hid"]),  # a project from this computer: its own name comes first
    (["in", "in/in", "in/in/.hid", "in/out.hid"], False, ["in", "in/in", "in/in/.hid", "in/out.hid"]),
    ([".", "./.hid"], True, ["proj", "proj/.hid"]),
    (["./.hid"], True, ["proj", "proj/.hid"]),  # no word about the folder itself
    ([], True, ["proj"]),
    ([".hid"], False, [".hid"]),  # one file whose name starts with a dot
])
def test_what_arrives_is_whole_whatever_the_tar_says_of_its_folder(tmp_path, monkeypatch, tools, entries, folder,
                                                                   there):
    if tools == "mac":
        monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    tar = tmp_path / "own" / "tar"  # says who may open the hidden folder while it fills
    tar.parent.mkdir()
    tar.write_text(f'#!/bin/bash\n[ "$1" != xf ] || ls -ld "{tmp_path}"/dst/.hpchub-new-* > "{tmp_path}/filling"\n'
                   f'exec {shutil.which("tar")} "$@"\n')
    tar.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tar.parent}{os.pathsep}{os.environ['PATH']}")
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as t:
        for name in entries:
            m = tarfile.TarInfo(name)
            is_file = name.endswith(".hid")
            m.type, m.mode, m.size = (tarfile.REGTYPE, 0o640, 3) if is_file else (tarfile.DIRTYPE, 0o750, 0)
            t.addfile(m, io.BytesIO(b"new") if is_file else None)
    dst = _made(tmp_path / "dst")
    got = subprocess.run(["bash", "-c", transfer.receive_command(str(dst), there[0], folder)],
                         input=data.getvalue() + transfer.WHOLE, capture_output=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert [str(f.relative_to(dst)) for f in sorted(dst.rglob("*"))] == there
    assert (tmp_path / "filling").read_text().startswith("drwx------")
    if {".", "proj"} & set(entries):
        assert mode(dst / "proj") == 0o750
    if entries:
        assert mode(dst / there[-1]) == 0o640 and (dst / there[-1]).read_bytes() == b"new"


@pytest.mark.parametrize("name", ["a\\1b", "\\n", "\\\\"])
def test_one_file_whose_name_holds_a_backslash_arrives(tmp_path, name):
    f, dst = tmp_path / name, _made(tmp_path / "dst")
    f.write_bytes(b"new")
    between(f, dst)
    assert seen(dst) == {name: b"new"}


def test_a_closed_folder_whose_files_come_later_in_the_tar_is_whole(tmp_path):
    """A Mac's tar sends them so."""
    _tar(tmp_path / "a.tar", [(".", tarfile.DIRTYPE, 0o755), ("./shut", tarfile.DIRTYPE, 0o500),
                              ("./b", tarfile.REGTYPE, 0o644), ("./shut/f", tarfile.REGTYPE, 0o644)])
    dst = _made(tmp_path / "dst")
    got = subprocess.run(["bash", "-c", transfer.receive_command(str(dst), "res", True)],
                         input=(tmp_path / "a.tar").read_bytes() + transfer.WHOLE, capture_output=True, timeout=60)
    try:
        assert got.returncode == 0, got.stderr
        assert (dst / "res" / "shut" / "f").read_bytes() == b"new" and mode(dst / "res" / "shut") == 0o500
    finally:
        if (dst / "res" / "shut").exists():
            (dst / "res" / "shut").chmod(0o700)


def test_a_mac_leaves_out_only_the_names_you_skip(tmp_path, monkeypatch):
    src = _made(tmp_path / "res")
    for name in ("run[1]", "run1", "a*", "ab", "c$", "in"):
        _made(src / name)
        (src / name / "f").write_text(name)
    (_made(src / "in" / "run1") / "f").write_text("deeper")
    monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    transfer.copy(LocalShell(), str(src), LocalShell(), str(tmp_path / "dst"), transfer.Progress(),
                  skip=["run[1]", "a*", "c$"])
    assert sorted(str(f.relative_to(tmp_path / "dst" / "res")) for f in (tmp_path / "dst").rglob("f")) == [
        "ab/f", "in/f", "in/run1/f", "run1/f"]


def test_a_copy_that_needs_gnu_tools_says_so_on_a_mac(two, tmp_path, monkeypatch):
    src, dst = two
    monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    before = seen(dst)
    with pytest.raises(transfer.TransferError, match="needs GNU's tools"):
        project(src, dst.parent, "replace")
    assert seen(dst) == before


def test_the_mode_comes_after_the_dashes():
    """macOS and the BSDs take a -- after the mode for a file's name."""
    for script in (place.PLACE_SH, transfer.RECEIVE_SH, transfer.FOLDER_SH, files_copy.NEW_FILE_SH,
                   place.extract_script("a.tar")):
        assert not re.findall(r"\bch(?:mod|grp|own) (?:-R )?(?!-R|-- )[^\n]*", script)


def test_an_upload_into_a_folder_with_its_own_access_leaves_nothing_hidden(two):
    src, dst = two
    if not shutil.which("setfacl") or subprocess.run(["setfacl", "-d", "-m", "u:nobody:r", str(dst / "sub")],
                                                     capture_output=True).returncode:
        pytest.skip("no access lists here")
    (src / "sub" / "new").write_text("new")
    with place.Stage(LocalShell(), str(dst.parent)) as stage:
        shutil.copytree(src, f"{stage.path}/res")
        stage.place("res", "skip")
    assert (dst / "sub" / "new").read_text() == "new" and not list(dst.parent.rglob(".*"))


def test_stop_while_a_chats_files_are_placed_says_what_was_done(monkeypatch):
    from hpc_hub.api.methods import projects_copy
    told = []
    monkeypatch.setattr(projects_copy, "hub", lambda: SimpleNamespace(emit=lambda n, d: told.append(d)))

    def work(p, report):
        p.cancelled.set()
        raise transfer.TransferError("Cancelled. Already done before that: 69 replaced, 0 added")
    projects_copy._start("chats", work)
    _until(lambda: told and told[-1]["finished"])
    assert "69 replaced" in told[-1]["error"] and told[-1]["cancelled"]


def test_a_paste_whose_name_was_taken_meanwhile_is_no_done(tmp_path):
    (tmp_path / "f").write_text("new")
    dst = _made(tmp_path / "dst")
    (dst / "f").write_text("old")
    with pytest.raises(RuntimeError, match="f: already there"):
        paste(tmp_path / "f", dst)
    assert seen(dst) == {"f": b"old"}


def test_of_two_files_of_one_name_pasted_at_once_one_is_refused(tmp_path):
    dst, said = _made(tmp_path / "dst"), []
    for d in ("one", "two"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "r").write_bytes(d.encode() * 20_000_000)

    def go(d):
        try:
            paste(tmp_path / d / "r", dst)
            said.append(d)
        except RuntimeError as e:
            assert "already there" in str(e)
    both = [threading.Thread(target=go, args=(d,)) for d in ("one", "two")]
    for x in both:
        x.start()
    for x in both:
        x.join()
    assert len(said) == 1 and (dst / "r").read_bytes()[:3] == said[0].encode()


def test_not_being_able_to_look_where_a_copy_goes_stops_it():
    class Gone(LocalShell):
        def run(self, command, timeout=60, fast=None):
            return subprocess.CompletedProcess(command, 255, "", "Not connected to the cluster")
    with pytest.raises(RuntimeError, match="Not connected"):
        files_copy._where(Gone(), "/a/b", "/c")


def test_part_of_a_chat_never_takes_the_place_of_the_whole(tmp_path):
    folder = tmp_path / "chats"

    def write(data, size):
        return subprocess.run(["bash", "-c", chat_copy.write_command(str(folder), "c1", size)], input=data).returncode
    assert write(b"whole chat\n", 11) == 0 and mode(folder) == 0o700 and mode(folder / "c1.jsonl") == 0o600
    assert write(b"whole ch", 20) != 0 and (folder / "c1.jsonl").read_bytes() == b"whole chat\n"


def test_a_project_from_this_computer_that_breaks_off_isnt_there(tmp_path, monkeypatch):
    path, there = _made(tmp_path / "proj"), _made(tmp_path / "there")
    (path / "a.bin").write_bytes(b"a" * 300_000)
    real = projects_local.from_laptop.pack
    monkeypatch.setattr(projects_local, "_add", lambda p: None)
    dst = SimpleNamespace(ssh=LocalShell(), cfg=SimpleNamespace(id="a"))

    def broken(folder, out, *a):
        whole = io.BytesIO()
        real(folder, whole, *a)
        out.write(whole.getvalue()[:100_000])
        raise OSError("gone")
    work = projects_local._files(str(path), dst, str(there), str(there / "proj"), [], 1)
    with monkeypatch.context() as m, pytest.raises(transfer.TransferError):
        m.setattr(projects_local.from_laptop, "pack", broken)
        work(transfer.Progress(), lambda *a, **k: None)
    assert seen(there) == {}
    work(transfer.Progress(), lambda *a, **k: None)
    assert seen(there / "proj") == {"a.bin": b"a" * 300_000}


# archives

def _tar(path, members):
    with tarfile.open(path, "w") as t:
        for name, kind, perms in members:
            m = tarfile.TarInfo(name)
            m.type, m.mode, m.size = kind, perms, 3 if kind == tarfile.REGTYPE else 0
            t.addfile(m, io.BytesIO(b"new") if m.size else None)


def test_the_question_names_a_file_that_a_folder_would_take_the_place_of(tmp_path):
    _tar(tmp_path / "a.tar", [("x/", tarfile.DIRTYPE, 0o755), ("x/in", tarfile.REGTYPE, 0o644),
                              ("x/in2", tarfile.REGTYPE, 0o644), ("d/f", tarfile.REGTYPE, 0o644)])
    (tmp_path / "x").write_text("my notes")
    (tmp_path / "d").mkdir()
    assert place.taken_inside(LocalShell(), str(tmp_path / "a.tar")) == (["x"], 1)
    place.extract(LocalShell(), str(tmp_path / "a.tar"), {"x": "keep"})
    assert (tmp_path / "x").read_text() == "my notes" and (tmp_path / "x (1)" / "in").read_text() == "new"


def test_an_archive_of_a_read_only_folder_unpacks(tmp_path):
    _tar(tmp_path / "a.tar", [("./", tarfile.DIRTYPE, 0o555), ("./f", tarfile.REGTYPE, 0o644)])
    place.extract(LocalShell(), str(tmp_path / "a.tar"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.tar", "f"]
