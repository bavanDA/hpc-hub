import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import files_copy, files_local
from hpc_hub.core import file_names, ssh_copy, stall
from hpc_hub.core.ssh_copy import Left
from tests.helpers import LocalShell


class FakeHub:
    """One 'cluster' that runs commands and copies locally; events are kept."""

    def __init__(self):
        self.events: list[tuple[str, dict]] = []
        cfg = SimpleNamespace(id="wulver", name="Wulver", short_name="Wulver")
        self.s = SimpleNamespace(cfg=cfg, ssh=LocalShell(), connected=True)

    def connected(self, cluster):
        if cluster != "wulver" or not self.s.connected:
            raise RuntimeError("Connect to Wulver first")
        return self.s

    def emit(self, name, data):
        self.events.append((name, data))


@pytest.fixture
def h(monkeypatch):
    fake = FakeHub()
    monkeypatch.setattr(hub_module, "_hub", fake)
    monkeypatch.setattr(files_copy, "_transfers", {})
    return fake


def _wait(h, tid, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        done = [d for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
        if done:
            return done[-1]
        time.sleep(0.02)
    raise AssertionError("transfer did not finish")


def test_upload_files_and_folders(h, tmp_path):
    (tmp_path / "a.txt").write_text("hello")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "b.csv").write_text("1,2,3")
    remote = tmp_path / "remote"
    remote.mkdir()
    tid = files_local.upload("wulver", [str(tmp_path / "a.txt"), str(tmp_path / "data")], str(remote))["id"]
    t = _wait(h, tid)
    assert (t["error"], t["done"], t["total"], t["how"]) == ("", 10, 10, "laptop")
    assert t["title"] == f"2 items: this computer → Wulver:{remote}"
    assert t["name"] == "2 items"  # what the app names in "Uploaded 2 items"
    assert (remote / "a.txt").read_text() == "hello" and (remote / "data" / "b.csv").read_text() == "1,2,3"
    assert any(x["id"] == tid for x in files_copy.transfers())


def test_upload_needs_something_that_is_there(h, tmp_path):
    with pytest.raises(ValueError):
        files_local.upload("wulver", [], str(tmp_path))
    with pytest.raises(FileNotFoundError):
        files_local.upload("wulver", [str(tmp_path / "nope")], str(tmp_path))
    h.s.connected = False
    with pytest.raises(RuntimeError, match="Connect"):
        files_local.upload("wulver", [str(tmp_path)], str(tmp_path))


def test_download_never_overwrites(h, tmp_path):
    src = tmp_path / "remote" / "run.out"
    src.parent.mkdir()
    src.write_text("done")
    local = tmp_path / "Downloads" / "HPC Hub"
    first = files_local.download("wulver", str(src), str(local))
    assert first["path"] == str(local / "run.out")
    assert _wait(h, first["id"])["error"] == ""
    second = files_local.download("wulver", str(src), str(local))
    t = _wait(h, second["id"])
    assert second["path"] == str(local / "run (1).out")
    assert (local / "run (1).out").read_text() == "done" and t["done"] == t["total"] == 4


def test_download_under_a_name_asked_for(h, tmp_path):
    """A paper's PDF: /home/jdoe/thesis/main.pdf comes as thesis.pdf, and never over one already there."""
    src = tmp_path / "home" / "jdoe" / "thesis" / "main.pdf"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"%PDF-1.5")
    local = tmp_path / "Downloads" / "HPC Hub" / "wulver"
    first = files_local.download("wulver", str(src), str(local), name="thesis.pdf")
    assert first["path"] == str(local / "thesis.pdf") and _wait(h, first["id"])["error"] == ""
    second = files_local.download("wulver", str(src), str(local), name="thesis.pdf")
    assert second["path"] == str(local / "thesis (1).pdf") and _wait(h, second["id"])["error"] == ""
    assert (local / "thesis (1).pdf").read_bytes() == b"%PDF-1.5"
    for asked, lands in (("../a:b.pdf", "_a_b.pdf"), ("..", "main.pdf")):  # no folder steps; nothing left: its own
        got = files_local.download("wulver", str(src), str(local), name=asked)
        assert got["path"] == str(local / lands) and _wait(h, got["id"])["error"] == ""


@pytest.mark.parametrize(("asked", "got"), [
    ("thesis.pdf", "thesis.pdf"), ("my paper.pdf", "my paper.pdf"), ("a/b.pdf", "a_b.pdf"), ("a\\b.pdf", "a_b.pdf"),
    ('re: "draft"?.pdf', "re_ _draft__.pdf"), ("notes. ", "notes"), ("con.pdf", "_con.pdf"), ("NUL", "_NUL"),
    ("console.pdf", "console.pdf"), ("..", ""), ("", ""), ("  ", ""), ("ünï.pdf", "ünï.pdf"),
])
def test_safe_name(asked, got):
    assert files_local.safe_name(asked) == got


def test_a_cluster_file_name_never_leads_out_of_the_folder_on_windows(h, tmp_path, monkeypatch):
    """Anyone in a shared group folder names its files: on Windows "..\\..\\Startup\\run.bat" (a fine name on Linux)
    or "C:run.bat" saved as is would land outside the folder Download was given (Startup: it runs at sign-in)."""
    from pathlib import PureWindowsPath
    monkeypatch.setattr(file_names, "WINDOWS", True)
    remote = tmp_path / "scratch" / "groupA"
    remote.mkdir(parents=True)
    local = tmp_path / "Downloads" / "HPC Hub" / "wulver"
    for name in ("..\\..\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\run.bat",
                 "C:run.bat", "con.txt"):
        (remote / name).write_text("x")
        got = files_local.download("wulver", str(remote / name), str(local))
        assert PureWindowsPath(got["path"]).parent == PureWindowsPath(str(local)), got["path"]
        assert not set(PureWindowsPath(got["path"]).name) & set(':\\/'), got["path"]
        assert PureWindowsPath(got["path"]).name.split(".")[0].upper() != "CON"
        assert _wait(h, got["id"])["error"] == ""


@pytest.mark.parametrize(("name", "windows", "got"), [
    ("run_12:30.log", False, "run_12:30.log"), (".bashrc", False, ".bashrc"), ("a\\b.txt", False, "a\\b.txt"),
    ("..", False, ""), (".", False, ""), ("...", False, "..."),
    ("run_12:30.log", True, "run_12_30.log"), (".bashrc", True, ".bashrc"), ("..\\..\\x.bat", True, ".._.._x.bat"),
    ("C:x.bat", True, "C_x.bat"), ("nul", True, "_nul"), ("x. ", True, "x"), ("..", True, ""), ("...", True, ""),
])
def test_own_name(name, windows, got):
    """Only Windows changes the cluster's own name: elsewhere run_12:30.log downloads as run_12:30.log."""
    assert files_local.own_name(name, windows=windows) == got


def test_download_a_folder(h, tmp_path):
    (tmp_path / "remote" / "results").mkdir(parents=True)
    (tmp_path / "remote" / "results" / "x.txt").write_text("x")
    got = files_local.download("wulver", str(tmp_path / "remote" / "results") + "/", str(tmp_path / "here"))
    assert _wait(h, got["id"])["error"] == ""
    assert (tmp_path / "here" / "results" / "x.txt").read_text() == "x"


def test_a_cancelled_download_leaves_nothing_while_its_copy_is_still_ending(h, tmp_path, monkeypatch):
    late = """mkdir "$0"
setsid bash -c 'for i in {1..40}; do echo x > "$0/$i"; sleep 0.02; done' "$0" > /dev/null 2>&1 &
exec sleep 120"""  # goes on for a while after its program was stopped
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", late, b], raising=False)
    (tmp_path / "d").mkdir()
    got = files_local.download("wulver", str(tmp_path / "d"), str(tmp_path / "here"))
    time.sleep(0.4)
    files_copy.cancel_transfer(got["id"])
    assert _wait(h, got["id"])["error"] == "Cancelled"
    time.sleep(1)
    assert list((tmp_path / "here").iterdir()) == []


def _until(true, seconds=30):
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.02)
    assert true()


def test_the_same_download_again_while_the_first_is_still_ending(h, tmp_path, monkeypatch):
    """On a slow cluster the old copy took the new one's file away."""
    monkeypatch.setattr(stall, "ASK_WAIT", 0.2)
    src, here = tmp_path / "x", tmp_path / "here"
    src.write_text("whole")
    slow = 'echo half > "$0"; read -rn1; sleep 1.5; exit 255'
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: ["bash", "-c", slow, b], raising=False)
    first = files_local.download("wulver", str(src), str(here))
    _until(lambda: local_text(here / "x.part"))
    files_copy.cancel_transfer(first["id"])
    assert _wait(h, first["id"])["error"] == "Cancelled"
    monkeypatch.delattr(h.s.ssh, "get_argv")
    again = files_local.download("wulver", str(src), str(here))
    assert _wait(h, again["id"])["error"] == "" and Path(again["path"]).read_text() == "whole"
    _until(lambda: [str(p) for p in here.iterdir()] == [again["path"]])  # the old one's half file has gone


@pytest.mark.parametrize("what", ["a file in it", "renamed"])
def test_cancel_leaves_a_persons_own_files(h, tmp_path, monkeypatch, what):
    (tmp_path / "d").mkdir()
    d = tmp_path / "here" / "d"
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: ["bash", "-c", 'touch "$0/started"; read -rn1; exit 255', b],
                        raising=False)
    got = files_local.download("wulver", str(tmp_path / "d"), str(tmp_path / "here"))
    _until((d / "started").exists)
    if what == "renamed":
        d.rename(d.with_name("moved"))
        d.mkdir()
    (d / "notes.txt").write_text("mine")
    files_copy.cancel_transfer(got["id"])
    t = _wait(h, got["id"])
    assert (d / "notes.txt").read_text() == "mine" and not d.with_name("d.part").exists()
    assert str(d) in t["error"] and ("renamed" in t["error"]) == (what == "renamed")
    assert t["status"] == t["note"] == t["error"]


def test_a_part_that_was_renamed_is_not_said_to_be_there(h, tmp_path, monkeypatch):
    (tmp_path / "x").write_text("x")
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: ["bash", "-c", 'echo all > "$0"; mv "$0" "$0.mine"', b],
                        raising=False)
    t = _wait(h, files_local.download("wulver", str(tmp_path / "x"), str(tmp_path / "here"))["id"])
    assert "was renamed, moved or deleted" in t["error"]
    assert {p.name: p.read_text() for p in (tmp_path / "here").iterdir()} == {"x.part.mine": "all\n"}


def test_many_downloads_take_turns(h, tmp_path, monkeypatch):
    log, src = tmp_path / "log", tmp_path / "src"
    src.mkdir()
    # the first ones go on once as many run as may
    met = f'while [ "$(grep -c + "$1")" -lt {files_local.AT_ONCE} ]; do sleep 0.05; done'
    run = f'echo + >> "$1"; {met}; sleep 0.3; echo - >> "$1"; echo x > "$0"'
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: ["bash", "-c", run, b, str(log)], raising=False)
    got = []
    for i in range(12):
        (src / str(i)).write_text("x")
        got.append(files_local.download("wulver", str(src / str(i)), str(tmp_path / "here")))
    assert any(d["status"] == "Waiting for other downloads" for n, d in h.events if n == "transfer")
    files_copy.cancel_transfer(got[-1]["id"])
    ends = [_wait(h, x["id"], 60)["error"] for x in got]
    assert ends[:-1] == [""] * 11 and ends[-1] in ("", "Cancelled")
    now = most = 0
    for line in log.read_text().split():
        now += 1 if line == "+" else -1
        most = max(most, now)
    assert most == files_local.AT_ONCE
    assert len(list((tmp_path / "here").iterdir())) == 12 - (ends[-1] == "Cancelled")


@pytest.mark.parametrize("whole", [True, False])
def test_a_download_that_breaks_off_keeps_only_whole_files_and_says_where(h, tmp_path, monkeypatch, whole):
    """An SSH keeper that still runs from before an update doesn't know get, and may leave half files."""
    left = Left(links=["up"], links_count=1, followed=["far → /project/x"], followed_count=1).line().strip()
    broken = ["bash", "-c", '[ -d "$0" ] || mkdir "$0"; echo x > "$0/a"; echo "$1" >&2; echo gone >&2; exit 1']
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: [*broken, b, left] if whole else [
        "bash", "-c", "echo Unknown request get >&2; exit 2"], raising=False)
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: [*broken, b, ""], raising=False)
    (tmp_path / "d").mkdir()
    t = _wait(h, files_local.download("wulver", str(tmp_path / "d"), str(tmp_path / "here"))["id"])
    assert t["error"].startswith("gone") and (str(tmp_path / "here" / "d") in t["error"]) == whole
    assert (": up" in t["error"] and "far → /project/x" in t["error"]) == whole
    assert [p.name for p in (tmp_path / "here").iterdir()] == (["d"] if whole else [])


def test_a_download_through_a_keeper_from_before_an_update(h, tmp_path, monkeypatch):
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: ["bash", "-c", "echo Unknown request get >&2; exit 2"],
                        raising=False)
    (tmp_path / "d" / "sub").mkdir(parents=True)
    (tmp_path / "d" / "sub" / "x").write_text("x")
    for src, inside in ((tmp_path / "d", "sub/x"), (tmp_path / "d" / "sub" / "x", "")):
        got = files_local.download("wulver", str(src), str(tmp_path / "here"))
        assert _wait(h, got["id"])["error"] == "" and (Path(got["path"]) / inside).read_text() == "x"
    assert sorted(p.name for p in (tmp_path / "here").iterdir()) == ["d", "x"]


@pytest.mark.parametrize("n", [2, 10])
@pytest.mark.parametrize("folder", [False, True])
def test_downloads_of_one_name_at_once_each_get_their_own(h, tmp_path, monkeypatch, n, folder):
    """The page opened the first one's file for the second, or one of them was gone."""
    real = h.s.ssh.copy_argv
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", 'sleep 0.5; exec "$@"', "_", *real(a, b)])
    got = []
    for i in range(n):
        src = tmp_path / str(i) / "results.csv"
        (src if folder else src.parent).mkdir(parents=True)
        (src / "x" if folder else src).write_text(str(i))
        got.append(files_local.download("wulver", str(src), str(tmp_path / "here")))
    assert not (tmp_path / "here" / "results.csv").is_file()  # nothing that looks finished yet
    for i, x in enumerate(got):
        assert _wait(h, x["id"])["error"] == ""
        assert (Path(x["path"]) / "x" if folder else Path(x["path"])).read_text() == str(i)
    assert len(list((tmp_path / "here").iterdir())) == n


def test_a_whole_file_that_cant_get_its_name_stays(h, tmp_path, monkeypatch):
    """It was deleted. On Windows a virus scanner can hold it."""
    monkeypatch.setattr(ssh_copy, "WAITS", (0, 0))
    tries = []

    def held(part, path):
        tries.append(part)
        raise PermissionError(13, "in use")
    monkeypatch.setattr(ssh_copy, "_move", held)
    (tmp_path / "a.txt").write_text("a")
    t = _wait(h, files_local.download("wulver", str(tmp_path / "a.txt"), str(tmp_path / "here"))["id"])
    part = tmp_path / "here" / "a.txt.part"
    assert part.read_text() == "a" and str(part) in t["error"] and "in use" in t["error"] and len(tries) == 3


def test_a_file_that_came_meanwhile_is_not_written_over(h, tmp_path, monkeypatch):
    real = h.s.ssh.copy_argv
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: [
        "bash", "-c", 'echo mine > "$0"; exec "$@"', str(tmp_path / "here" / "a.txt"), *real(a, b)])
    (tmp_path / "a.txt").write_text("a")
    t = _wait(h, files_local.download("wulver", str(tmp_path / "a.txt"), str(tmp_path / "here"))["id"])
    assert (tmp_path / "here" / "a.txt").read_text() == "mine\n" and "a.txt.part" in t["error"]
    assert (tmp_path / "here" / "a.txt.part").read_text() == "a"


def test_a_file_that_didnt_fit_leaves_nothing(h, tmp_path, monkeypatch):
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: [
        "bash", "-c", 'echo half > "$0"; echo No space left on device >&2; exit 1', b], raising=False)
    (tmp_path / "a.txt").write_text("a")
    t = _wait(h, files_local.download("wulver", str(tmp_path / "a.txt"), str(tmp_path / "here"))["id"])
    assert t["error"] == "No space left on device" and list((tmp_path / "here").iterdir()) == []


def local_text(path) -> str:
    return path.read_text() if path.exists() else ""


def test_cancel_stops_the_copy_and_drops_the_half_file(h, tmp_path, monkeypatch):
    src = tmp_path / "big.bin"
    src.write_text("x")
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", f"echo part > '{b}'; exec sleep 120"],
                        raising=False)
    got = files_local.download("wulver", str(src), str(tmp_path / "here"))
    end = time.monotonic() + 30
    while not local_text(tmp_path / "here" / "big.bin.part") and time.monotonic() < end:
        time.sleep(0.02)
    start = time.monotonic()
    files_copy.cancel_transfer(got["id"])
    t = _wait(h, got["id"])
    assert t["error"] == "Cancelled" and t["status"] == "Cancelled"
    assert time.monotonic() - start < 40
    assert list((tmp_path / "here").iterdir()) == []


def test_a_failed_copy_says_why(h, tmp_path, monkeypatch):
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", "echo 'No such file' >&2; exit 1"],
                        raising=False)
    t = _wait(h, files_local.download("wulver", "/nope/a.txt", str(tmp_path))["id"])
    assert t["error"] == "No such file"


def test_upload_emits_initial_total(h, tmp_path):
    (tmp_path / "a.txt").write_text("hello")
    remote = tmp_path / "remote"
    remote.mkdir()
    tid = files_local.upload("wulver", [str(tmp_path / "a.txt")], str(remote))["id"]
    _wait(h, tid)
    events = [d for n, d in h.events if n == "transfer" and d["id"] == tid]
    # An in-progress event with total=5 and empty status (so UI renders a real progress bar immediately)
    assert any(not e["finished"] and e["total"] == 5 and e["status"] == "" for e in events)


@pytest.mark.parametrize("node", ["", "n0042"])
def test_upload_progress_asks_through_a_kept_shell(monkeypatch, node):
    # an upload's size is asked about every 2 s: through the kept shell on the job's node (or the login node's),
    # never a new ssh session and du on the busy login node each time
    from hpc_hub.core import config
    from hpc_hub.core.ssh import SshMaster
    from hpc_hub.files import remote_fs, transfer

    m = SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    m.work_node = node
    used = []

    class Kept:
        alive, slots = True, 1

        def __init__(self, where):
            self.where = where

        def run(self, command, timeout):
            used.append(self.where)
            return subprocess.CompletedProcess(command, 0, "42\t1700000000.5\t/home/jdoe/x\n", "")

    monkeypatch.setattr(m, "_shell_on", lambda host: Kept(host))
    monkeypatch.setattr(m, "_new_shell", lambda **k: Kept("login"))
    monkeypatch.setattr(m, "run_on_host", lambda *a, **k: used.append("plain") or None)
    monkeypatch.setattr(m, "_run_plain", lambda c, t: used.append("plain") or subprocess.CompletedProcess(c, 0, "", ""))

    assert transfer.arrived(m, "/home/jdoe/x") == (42, "1700000000.5")
    assert used == [node or "login"]
    assert files_local.REMOTE_EVERY >= 2 and remote_fs.UPLOAD_CHECK >= 2


def test_free_name_counts_up(tmp_path):
    (tmp_path / ".bashrc").write_text("")
    (tmp_path / "notes.txt").write_text("")
    (tmp_path / "notes (1).txt").write_text("")
    assert ssh_copy.take(str(tmp_path), "notes.txt")[0] == str(tmp_path / "notes (2).txt")
    assert ssh_copy.take(str(tmp_path), ".bashrc")[0] == str(tmp_path / ".bashrc (1)")


def test_a_folder_that_came_while_a_download_waited_is_said_plainly(h, tmp_path, monkeypatch):
    (tmp_path / "d").mkdir()
    there = tmp_path / "here" / "d"
    real = files_local.transfer.kind

    def meanwhile(ssh, path):
        there.mkdir()
        return real(ssh, path)
    monkeypatch.setattr(files_local.transfer, "kind", meanwhile)
    t = _wait(h, files_local.download("wulver", str(tmp_path / "d"), str(tmp_path / "here"))["id"])
    assert t["error"].startswith(f"{there} was made by something else") and "Errno" not in t["error"]
    assert [p.name for p in (tmp_path / "here").iterdir()] == ["d"]


def test_a_download_waits_for_the_server_to_take_one_more_session(h, tmp_path, monkeypatch):
    (tmp_path / "x").write_text("x")
    real, asked = files_local.transfer.kind, []
    emit, shown = files_local.emit, []
    monkeypatch.setattr(files_local, "emit", lambda t: (shown.append(t.status), emit(t)))

    def full(ssh, path):
        asked.append(path)
        if len(asked) == 1:
            raise files_local.transfer.TransferError(f"mux: {files_local.REFUSED}")
        return real(ssh, path)
    monkeypatch.setattr(files_local.transfer, "kind", full)
    t = _wait(h, files_local.download("wulver", str(tmp_path / "x"), str(tmp_path / "here"))["id"])
    assert not t["error"] and len(asked) == 2 and (tmp_path / "here" / "x").read_text() == "x"
    assert "Close one you don't need" in shown[0] and shown[1] == ""


def test_a_download_the_server_never_takes_says_what_helps(h, tmp_path, monkeypatch):
    def full(ssh, path):
        raise files_local.transfer.TransferError(f"mux: {files_local.REFUSED}")
    monkeypatch.setattr(files_local.transfer, "kind", full)
    monkeypatch.setattr(files_local, "SESSION_WAIT", -1)
    t = _wait(h, files_local.download("wulver", str(tmp_path / "x"), str(tmp_path / "here"))["id"])
    assert "too many terminals" in t["error"] and "then try again" in t["error"]


@pytest.mark.parametrize("way", ["up", "down"])
def test_a_copy_shows_that_it_waits_for_a_session(h, tmp_path, monkeypatch, way):
    (tmp_path / "x").write_text("x")
    (tmp_path / "to").mkdir()
    emit, shown = files_local.emit, []
    monkeypatch.setattr(files_local, "emit", lambda t: (shown.append(t.status), emit(t)))
    code = f"echo {stall.WAITS} >&2; sleep 1; echo {stall.GOES} >&2; sleep 0.5; cat '{tmp_path}/x' > \"$0\""
    monkeypatch.setattr(h.s.ssh, "get_argv", lambda a, b: ["bash", "-c", code, b], raising=False)
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", code, b.lstrip(":") + "x"], raising=False)
    t = _wait(h, (files_local.upload("wulver", [str(tmp_path / "x")], str(tmp_path / "to")) if way == "up" else
                  files_local.download("wulver", str(tmp_path / "x"), str(tmp_path / "to")))["id"])
    assert not t["error"] and (tmp_path / "to" / "x").read_text() == "x"
    at = next(i for i, status in enumerate(shown) if "Close one you don't need" in status)
    assert "" in shown[at:]


@pytest.mark.parametrize("question", ["kind", "total_size"])
def test_a_download_cancelled_during_a_question_says_so_at_once(h, tmp_path, monkeypatch, question):
    asked, end = threading.Event(), threading.Event()
    (tmp_path / "x").write_text("x")
    monkeypatch.setattr(files_local.transfer, question, lambda *a: (asked.set(), end.wait(120)))
    tid = files_local.download("wulver", str(tmp_path / "x"), str(tmp_path / "here"))["id"]
    assert asked.wait(30)
    files_copy.cancel_transfer(tid)
    t = _wait(h, tid, 40)
    end.set()
    assert t["cancelled"] and t["status"] == "Cancelled" and not list((tmp_path / "here").iterdir())


def test_a_copy_that_is_being_cancelled_goes_on_saying_so(h):
    t = files_copy.Transfer("1", "x", "laptop", status="Cancelling…")
    t.progress.cancelled.set()
    for waits in (True, False):
        files_local._waits(t, waits)
        assert t.status == "Cancelling…"
