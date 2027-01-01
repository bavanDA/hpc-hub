import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import files_copy as copies
from hpc_hub.api.methods import globus as globus_methods
from hpc_hub.core import noted
from hpc_hub.files import transfer
from hpc_hub.globus.api import TaskInfo
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster


class FakeHub:
    """Two 'clusters' that both run commands locally; events are kept."""

    def __init__(self):
        self.events: list[tuple[str, dict]] = []
        self.sessions = {c: SimpleNamespace(cfg=SimpleNamespace(id=c, name=c.title(), short_name=c.title(),
            globus=SimpleNamespace(collection_id=f"col-{c}")), ssh=LocalShell(), connected=True)
            for c in ("wulver", "yale")}
        self.sessions["sdsc"] = SimpleNamespace(cfg=SimpleNamespace(id="sdsc", name="Expanse", short_name="Expanse",
            globus=SimpleNamespace(collection_id="")), ssh=None, connected=False)

    def session(self, cluster):
        return self.sessions[cluster]

    def connected(self, cluster):
        s = self.sessions[cluster]
        if not s.connected:
            raise RuntimeError(f"Connect to {s.cfg.name} first")
        return s

    def emit(self, name, data):
        self.events.append((name, data))


@pytest.fixture
def h(monkeypatch):
    fake = FakeHub()
    monkeypatch.setattr(hub_module, "_hub", fake)
    monkeypatch.setattr(copies, "_transfers", {})
    return fake


def _wait(h, tid, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        done = [d for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
        if done:
            return done[-1]
        time.sleep(0.02)
    raise AssertionError("transfer did not finish")


def test_copy_through_laptop_with_progress(h, tmp_path, monkeypatch):
    monkeypatch.setattr(copies, "UPDATE_EVERY", 0)
    src = tmp_path / "a" / "proj"
    (src / "big").mkdir(parents=True)
    (src / "big" / "x.bin").write_bytes(b"0" * 3_000_000)
    (src / "keep.txt").write_text("ok")
    tid = copies.copy("wulver", str(src), "yale", str(tmp_path / "b"), skip=["big"])["id"]
    last = _wait(h, tid)
    assert last["status"].startswith("Done") and not last["error"] and last["title"].startswith("proj: Wulver")
    assert last["name"] == "proj" and getattr(last["title"], "key", "") == "backend.files.copyTitle"
    assert (tmp_path / "b" / "proj" / "keep.txt").read_text() == "ok" and not (tmp_path / "b" / "proj" / "big").exists()
    assert copies.transfers()[0]["id"] == tid
    copies.cancel_transfer(tid)  # finished: it leaves the list
    assert copies.transfers() == []


def test_copy_failure_and_same_cluster(h, tmp_path):
    tid = copies.copy("wulver", str(tmp_path / "nope"), "yale", str(tmp_path / "d"))["id"]
    assert _wait(h, tid)["status"].startswith("Failed")
    (tmp_path / "f.txt").write_text("x")
    (tmp_path / "into").mkdir()
    tid = copies.copy("wulver", str(tmp_path / "f.txt"), "wulver", str(tmp_path / "into"))["id"]
    last = _wait(h, tid)
    assert last["how"] == "cluster" and last["status"] == "Done" and (tmp_path / "into" / "f.txt").exists()
    with pytest.raises(RuntimeError, match="Connect to Expanse"):
        copies.copy("sdsc", "/x/y", "yale", "/z")


class FakeGlobus:
    def __init__(self, steps):
        self.steps, self.submitted, self.cancelled = list(steps), [], []
        self.logged_in = True

    left = ([], [])  # links, and other things that are no file or folder

    def path_for(self, collection, real):
        return real

    def not_copied(self, collection, folder, skip=None):
        self.looked = (collection, folder, skip)
        return self.left

    def submit(self, *args, **kw):
        self.submitted.append((args, kw))
        return "task-1"

    def task(self, task_id):
        return self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]

    def cancel(self, task_id):
        self.cancelled.append(task_id)


def test_globus_copy_polls_until_done(h, monkeypatch):
    monkeypatch.setattr(copies, "GLOBUS_POLL", 0)
    client = FakeGlobus([TaskInfo("ACTIVE", 0, 0, 0, 0, ""), TaskInfo("ACTIVE", 2000, 1, 4, 1000, ""),
                         TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")])
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    tid = copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", skip=["big"], how="globus")["id"]
    last = _wait(h, tid)
    args, kw = client.submitted[0]
    assert args[:4] == ("col-wulver", "/home/jdoe/proj", "col-yale", "/home/jdoe/in/proj") and args[5] is True
    assert kw == {"sync_level": 0, "skip": ["big"]}
    assert last["status"] == "Done · 5.0 kB · 4 files" and last["done"] == 4 and not last["error"]
    statuses = [d["status"] for n, d in h.events if n == "transfer"]
    assert "Counting files · 0 bytes" in statuses and "Copying · 2.0 kB · 1 of 4 files · 1.0 kB/s" in statuses


def _noted(h, tid, seconds=30):
    """The copy as it is shown once something was added after it was done."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        done = [d for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
        if len(done) > 1:
            return done[-1]
        time.sleep(0.01)
    raise AssertionError(f"nothing was added to {tid}")


@pytest.mark.parametrize(("links", "others", "said"), [
    (["now"], [], "Copied proj, but Globus leaves links out: now"),
    (["a", "b\nc"], [], 'Copied proj, but Globus leaves links out (2): a, "b\\nc"'),
    (["a"], ["pipe"], "Copied proj, but Globus leaves out what is not a file or folder (2): a, pipe"),
    (list("abcdefg"), [], "Copied proj, but Globus leaves links out (7): a, b, c, d, e and 2 more")])
def test_a_globus_copy_says_what_globus_left_behind(h, monkeypatch, links, others, said):
    client = FakeGlobus([TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")])
    client.left = (links, others)
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    tid = copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", skip=["big"], how="globus")["id"]
    last = _noted(h, tid)
    assert last["status"] == said and last["finished"] and not last["error"]
    done = [d["status"] for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
    assert done == ["Done · 5.0 kB · 4 files", said]
    assert client.looked == ("col-wulver", "/home/jdoe/proj", ["big"])


@pytest.mark.parametrize(("deep", "links", "others", "said"), [
    (["a", "sub/b"], ["a"], [], ["Copied proj, but Globus leaves links out (2): a, sub/b"]),
    ([], [], ["pipe"], ["", "Copied proj, but Globus leaves out what is not a file or folder: pipe"]),
    (["a"], ["a"], ["pipe"], [
        "Copied proj, but Globus leaves links out: a", "Copied proj, but Globus leaves links out: a. "
        "Copied proj, but Globus leaves out what is not a file or folder (2): a, pipe"]),
    ([], [], [], [""])])
def test_the_links_the_cluster_finds_come_first_then_what_globus_lists(h, monkeypatch, deep, links, others, said):
    monkeypatch.setattr(transfer, "links_out", lambda *a: deep)
    client = FakeGlobus([TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")])
    client.left = (links, others)
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    tid = copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", how="globus")["id"]
    _wait(h, tid)
    for th in threading.enumerate():
        if th.name == f"copy-{tid}":
            th.join(10)
    done = [d for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
    assert [d["note"] for d in done] == said
    assert [d["status"] for d in done] == [note or "Done \u00b7 5.0 kB \u00b7 4 files" for note in said]


def test_a_globus_copy_is_done_too_when_what_stayed_behind_cant_be_listed(h, monkeypatch):
    from hpc_hub.globus import api as globus

    def no(*a):
        raise globus.GlobusError("no answer")
    client = FakeGlobus([TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")])
    client.not_copied = no
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    last = _noted(h, copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", how="globus")["id"])
    assert "links could not be checked" in last["status"] and not last["error"]


def test_a_globus_copy_is_done_while_globus_is_slow_to_list(h, monkeypatch):
    monkeypatch.setattr(globus_methods, "NOTE_SECONDS", 0.5)
    noted, hold = [], threading.Event()
    monkeypatch.setattr(globus_methods.applog, "note", noted.append)
    client = FakeGlobus([TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")])
    client.not_copied = lambda *a: hold.wait(20) and ([], [])
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    tid = copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", how="globus")["id"]
    assert _wait(h, tid)["status"] == "Done · 5.0 kB · 4 files"
    assert "links could not be checked" in _noted(h, tid)["status"]
    assert "is done" in noted[-1] and "nothing was copied" not in noted[-1]
    hold.set()


def test_a_copy_taken_off_the_list_does_not_come_back_with_a_note(h, monkeypatch):
    hold = threading.Event()
    client = FakeGlobus([TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")])
    client.not_copied = lambda *a: hold.wait(10) and (["now"], [])
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    tid = copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", how="globus")["id"]
    _wait(h, tid)
    copies.cancel_transfer(tid)
    hold.set()
    for th in threading.enumerate():
        if th.name == f"copy-{tid}":
            th.join(10)
    assert copies.transfers() == [] and sum(d["finished"] for n, d in h.events if n == "transfer") == 1


def test_globus_cancel_and_missing_collection(h, monkeypatch):
    monkeypatch.setattr(copies, "GLOBUS_POLL", 0.01)
    client = FakeGlobus([TaskInfo("ACTIVE", 0, 0, 3, 0, "")])
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    tid = copies.copy("wulver", "/home/jdoe/a.txt", "yale", "/home/jdoe", how="globus", folder=False)["id"]
    while not any(d["status"].startswith("Copying") for n, d in h.events):
        time.sleep(0.01)
    copies.cancel_transfer(tid)
    assert client.cancelled == ["task-1"]
    client.steps = [TaskInfo("FAILED", 0, 0, 3, 0, "", cancelled=True)]
    last = _wait(h, tid)
    assert last["status"] == "Cancelled" and last["error"] == "Cancelled"
    with pytest.raises(RuntimeError, match="Globus collection of Expanse"):
        copies.copy("sdsc", "/x/y", "yale", "/z", how="globus")


@pytest.mark.parametrize("wants, named", [("col-yale", "yale"), ("col-wulver", "wulver")])
def test_globus_sign_in_need_is_kept_for_the_cluster_that_wants_it(h, monkeypatch, wants, named):
    """A sign-in the destination's collection wants was kept for the source cluster, so signing in asked for the
    wrong one."""
    from hpc_hub.globus import api as globus

    class Wants(FakeGlobus):
        def path_for(self, collection, real):
            if collection == wants:
                raise globus.SessionRequired(["example.edu"])
            return real

    monkeypatch.setattr(globus_methods, "_wants", {})
    monkeypatch.setattr(copies, "_globus_client", lambda: Wants([]))
    tid = copies.copy("wulver", "/home/jdoe/proj", "yale", "/home/jdoe/in", how="globus")["id"]
    assert _wait(h, tid)["error"]
    assert list(globus_methods._wants) == [named]


def test_cancel_a_copy_through_laptop(h, tmp_path, monkeypatch):
    started = threading.Event()
    real = copies.transfer.copy

    def slow(src, s, dst, d, progress, on_update, *rest):
        started.set()
        progress.cancelled.wait(120)
        return real(src, s, dst, d, progress, on_update, *rest)
    monkeypatch.setattr(copies.transfer, "copy", slow)
    (tmp_path / "x.txt").write_text("x")
    tid = copies.copy("wulver", str(tmp_path / "x.txt"), "yale", str(tmp_path / "out"), folder=False)["id"]
    assert started.wait(30)
    copies.cancel_transfer(tid)
    last = _wait(h, tid)
    assert last["status"] == "Cancelled" and last["finished"]


def test_running_globus_copies_are_picked_up(monkeypatch):
    events = []
    monkeypatch.setattr(copies, "hub", lambda: type("H", (), {"emit": staticmethod(lambda n, d: events.append(d))})())
    monkeypatch.setattr(copies, "_resumed", False)
    monkeypatch.setattr(copies, "_transfers", {})
    monkeypatch.setattr(copies.config, "load_app", lambda: type("A", (), {"globus_client_id": "cid"})())

    class Client:
        logged_in = True

        def __init__(self, cid):
            pass

        def tasks(self, n):
            return [{"task_id": "t1", "label": "data to Yale", "status": "ACTIVE"},
                    {"task_id": "t0", "label": "old", "status": "SUCCEEDED"}]

        def task(self, tid):
            from hpc_hub.globus.api import TaskInfo
            return TaskInfo("SUCCEEDED", 10, 2, 2, 0, "")
    monkeypatch.setattr(copies.globus, "Globus", Client)
    first = copies.transfers()
    assert [t["title"] for t in first] == ["data to Yale · Globus"]
    assert copies.transfers() == copies.transfers() and len(copies._transfers) == 1  # once per run, no duplicates


def test_copy_on_one_cluster_copies_and_can_be_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(copies, "emit", lambda t: None)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.txt").write_text("hi")
    (tmp_path / "dst").mkdir()
    t = copies.Transfer("1", "x", "cluster")
    copies._on_cluster(t, LocalShell(), str(tmp_path / "src"), str(tmp_path / "dst"))
    assert (tmp_path / "dst" / "src" / "a.txt").read_text() == "hi" and t.status == "Done"

    monkeypatch.setattr(copies, "_cp_command",  # a copy that takes long
                        lambda *a: f'{noted.SH}\nsleep 120 & echo "PID:$(hh_note $!)"; wait $!')
    t2 = copies.Transfer("2", "x", "cluster")
    threading.Timer(0.5, t2.progress.cancelled.set).start()
    start = time.monotonic()
    try:
        copies._on_cluster(t2, LocalShell(), "a", "b")
        raise AssertionError("should stop")
    except RuntimeError as e:
        assert str(e) == "Cancelled" and time.monotonic() - start < 40


def test_copying_again_picks_up_where_it_stopped(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "a").write_text("one")
    dst.mkdir()
    line = copies._cp_command(str(src) + "/", str(dst))
    assert subprocess.run(["bash", "-c", line], capture_output=True, text=True).returncode == 0
    (dst / "src" / "sub" / "a").write_text("ONE")  # rsync only sends what changed: same size and time stay
    line = copies._cp_command(str(src) + "/", str(dst), answer="replace")
    os.utime(dst / "src" / "sub" / "a", (os.path.getatime(src / "sub" / "a"), os.path.getmtime(src / "sub" / "a")))
    (src / "b").write_text("two")
    assert subprocess.run(["bash", "-c", line], capture_output=True, text=True).returncode == 0
    assert (dst / "src" / "b").read_text() == "two" and (dst / "src" / "sub" / "a").read_text() == "ONE"

