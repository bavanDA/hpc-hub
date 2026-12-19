"""The laptop's side of hpchub: requests read from the made-up cluster's mailbox (the local bash stands in for the
SSH login), each answered once, atomically; old, unreadable and failed requests get an error answer."""

import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.multirun import handlers, install, mailbox
from hpc_hub.multirun.mailbox import Poller, Request
from tests.helpers import LocalShell

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the local bash stands in for the cluster")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    box = tmp_path / ".hpc-hub" / "mailbox"
    box.mkdir(parents=True)
    return box


def _req(box, rid, op="clusters", args=None, created=None, cwd="/home/jdoe/proj"):
    (box / f"req-{rid}.json").write_text(json.dumps({"id": rid, "op": op, "args": args or {}, "cwd": cwd,
                                                     "home": "/home/jdoe",
                                                     "created": time.time() if created is None else created}))


def _res(box, rid, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        f = box / f"res-{rid}.json"
        if f.exists():
            return json.loads(f.read_text())
        time.sleep(0.01)
    raise AssertionError(f"no answer to {rid}")


def _session(ssh=None):
    return SimpleNamespace(cfg=SimpleNamespace(id="wulver", name="Wulver"), ssh=ssh or LocalShell())


def test_the_listing_gives_the_clusters_clock_and_each_request(home):
    _req(home, "a1", "plan", {"jobs": [{"name": "g07"}]})
    (home / "req-b2.json").write_text("{half a req")
    (home / ".req-c3.json.tmp").write_text("{}")  # hpchub is still writing it
    (home / "res-d4.json").write_text("{}")
    clock, found = mailbox.parse(LocalShell().read(mailbox.list_command()).stdout)
    assert abs(clock - time.time()) < 5
    by_id = {r.id: r for r in found}
    assert set(by_id) == {"a1", "b2"}
    assert by_id["a1"].op == "plan" and by_id["a1"].args == {"jobs": [{"name": "g07"}]}
    assert by_id["a1"].cwd == "/home/jdoe/proj" and by_id["a1"].home == "/home/jdoe" and not by_id["a1"].error
    assert by_id["b2"].error  # answered with why, so hpchub doesn't wait 10 minutes


def test_no_mailbox_yet_is_no_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    res = LocalShell().read(mailbox.list_command())
    assert res.returncode == 0 and mailbox.parse(res.stdout)[1] == []


def test_a_file_named_unlike_a_request_is_left_alone():
    out = f"1700000000\n{mailbox.MARK}req-$(rm -rf ~).json\n{{}}\n"
    assert mailbox.parse(out) == (1700000000.0, [])


def test_the_answer_is_put_in_place_whole_and_the_request_taken_away(home):
    _req(home, "a1")
    LocalShell().run(mailbox.answer_command("a1", {"ok": True, "result": {"x": 1}}))
    assert json.loads((home / "res-a1.json").read_text()) == {"id": "a1", "ok": True, "result": {"x": 1}}
    assert sorted(p.name for p in home.iterdir()) == ["res-a1.json"]
    assert oct((home / "res-a1.json").stat().st_mode & 0o777) == "0o600"
    with pytest.raises(ValueError):
        mailbox.answer_command("../x", {})


def test_answers_written_at_once_each_put_a_whole_one_in_place(home):
    """HPC Hub open on two computers answers the same request: neither may leave half an answer or fail."""
    big = {"ok": True, "result": "x" * 90_000}
    for _ in range(5):
        _req(home, "a1")
        procs = [subprocess.Popen(["sh", "-c", mailbox.answer_command("a1", {**big, "n": n})],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(8)]
        assert [(p.wait(60), p.stderr.read()) for p in procs] == [(0, "")] * 8
        got = json.loads((home / "res-a1.json").read_text())
        assert got["result"] == big["result"] and got["n"] in range(8)
        assert sorted(p.name for p in home.iterdir()) == ["res-a1.json"]  # no temporary file left


def test_still_waiting_while_the_request_is_there(home):
    _req(home, "a1")
    assert mailbox.still_waiting(LocalShell(), "a1")
    (home / "req-a1.json").unlink()
    assert not mailbox.still_waiting(LocalShell(), "a1")


def _poller(handle, sessions=None):
    s = sessions or {"wulver": _session()}
    return Poller(lambda: s, handle)


def test_each_request_is_answered_with_what_the_handler_says(home):
    _req(home, "a1", "clusters")
    _req(home, "b2", "plan", {"jobs": []})
    seen = []
    p = _poller(lambda req, cid: (seen.append((req.op, cid)), {"ok": True, "result": req.op})[1])
    p.pass_once(wait=True)
    assert _res(home, "a1")["result"] == "clusters" and _res(home, "b2")["result"] == "plan"
    assert sorted(seen) == [("clusters", "wulver"), ("plan", "wulver")]
    end = time.time() + 5
    while list(home.glob("req-*")) and time.time() < end:  # taken away just after the answer is in place
        time.sleep(0.01)
    assert not list(home.glob("req-*"))


def test_an_old_request_gets_an_error_and_never_runs(home):
    _req(home, "a1", "submit", created=time.time() - 16 * 60)
    ran = []
    _poller(lambda req, cid: ran.append(req) or {"ok": True}).pass_once(wait=True)
    got = _res(home, "a1")
    assert not got["ok"] and "15 minutes" in got["error"] and ran == []


def test_an_unreadable_request_gets_an_error(home):
    (home / "req-b2.json").write_text("[1, 2]")
    _poller(lambda req, cid: {"ok": True}).pass_once(wait=True)
    assert not _res(home, "b2")["ok"]


def test_a_handler_that_breaks_becomes_an_error_answer(home):
    _req(home, "a1", "status")

    def broken(req, cid):
        raise ZeroDivisionError("boom")
    _poller(broken).pass_once(wait=True)
    got = _res(home, "a1")
    assert got == {"id": "a1", "ok": False, "error": "boom"}


def test_a_request_is_answered_once_even_when_read_again(home):
    """Two clusters sharing a home folder, or the next read while you still think about it."""
    _req(home, "a1", "submit")
    gate, calls = threading.Event(), []

    def slow(req, cid):
        calls.append(cid)
        gate.wait(5)
        return {"ok": True, "result": "submitted"}
    p = _poller(slow, {"wulver": _session(), "yale": _session()})
    p.pass_once(wait=True)
    time.sleep(0.1)
    p._due.clear()
    p.pass_once(wait=True)
    gate.set()
    assert _res(home, "a1")["result"] == "submitted"
    time.sleep(0.1)
    assert len(calls) == 1


def test_an_answer_that_could_not_be_written_is_sent_again_not_done_again(home):
    _req(home, "a1", "submit")
    fails = {"n": 1}

    class Flaky(LocalShell):
        def run(self, command, timeout=60, fast=None):
            if "res-a1" in command and fails["n"]:
                fails["n"] -= 1
                return subprocess.CompletedProcess(command, 255, "", "connection to the cluster broke")
            return super().run(command, timeout, fast)
    calls = []
    p = _poller(lambda req, cid: calls.append(1) or {"ok": True, "result": "once"}, {"wulver": _session(Flaky())})
    p.pass_once(wait=True)
    end = time.time() + 5
    while "a1" not in p._unsent and time.time() < end:
        time.sleep(0.01)
    p._due.clear()
    p.pass_once(wait=True)
    assert _res(home, "a1")["result"] == "once" and calls == [1]


def test_fast_while_a_chat_is_open_or_a_request_came_lately(home):
    p = _poller(lambda req, cid: {"ok": True})
    now = time.monotonic()
    assert p.every("wulver", now) == mailbox.SLOW
    p.chats(["wulver"])
    assert p.every("wulver", now) == mailbox.FAST and p.every("yale", now) == mailbox.SLOW
    p.chats([])
    p.lively("yale")
    assert p.every("wulver", now) == mailbox.SLOW and p.every("yale", time.monotonic()) == mailbox.FAST
    assert p.every("yale", time.monotonic() + mailbox.LIVELY + 1) == mailbox.SLOW


def test_a_cluster_is_read_again_only_when_due(home):
    reads = []

    class Counting(LocalShell):
        def read(self, command, timeout=60, fast=None):
            reads.append(command)
            return super().read(command, timeout, fast)
    p = _poller(lambda req, cid: {"ok": True}, {"wulver": _session(Counting())})
    p.pass_once(wait=True)
    p.pass_once(wait=True)
    assert len(reads) == 1
    p.chats(["wulver"])  # a chat opened there: read at once
    p.pass_once(wait=True)
    assert len(reads) == 2


def test_from_hpchub_to_the_answer(home, tmp_path, monkeypatch):
    """The whole way: the hpchub command on the made-up cluster, the poller, the handlers, part A (a stand-in)."""
    fake_ops = SimpleNamespace(runs=lambda ssh, folder: [{"id": "r3fa91c", "clusters": [{"id": "wulver"}]}],
                               status=lambda sessions, rid, folders: {"jobs": [], "notes": [], "events": [rid],
                                                                      "watchers": {}, "folders": folders})
    ctx = handlers.Context(lambda: {"wulver": _session()}, lambda *a: False, lambda cid, line: None)
    p = _poller(lambda req, cid: handlers.handle(req, cid, ctx))
    monkeypatch.setattr(handlers, "_a", lambda name: fake_ops)
    proc = subprocess.Popen([sys.executable, str(install.COMMAND), "status", '{"run": "r3fa91c"}'],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=tmp_path,
                            env={**os.environ, "HOME": str(tmp_path)})
    end = time.time() + 10
    while proc.poll() is None and time.time() < end:
        p._due.clear()
        p.pass_once(wait=True)
        time.sleep(0.05)
    out, err = proc.communicate(timeout=10)
    assert proc.returncode == 0, err
    assert json.loads(out)["events"] == ["r3fa91c"]
    assert list(home.iterdir()) == []


def test_request_defaults():
    assert Request("a1").args is None and not mailbox.stale(Request("a1", created=time.time()), time.time())


# Another person on the cluster must never get a request to HPC Hub: the mailbox is yours only, and a request in it
# that isn't a plain file of yours is not read (a folder left open by a umask of 002, a link put there).

def test_the_mailbox_and_its_folder_are_made_yours_only_when_read(home):
    os.chmod(home, 0o777)
    os.chmod(home.parent, 0o775)
    _req(home, "a1")
    _, found = mailbox.parse(LocalShell().read(mailbox.list_command()).stdout)
    assert [r.id for r in found] == ["a1"]
    assert home.stat().st_mode & 0o777 == 0o700 and home.parent.stat().st_mode & 0o777 == 0o700


def test_a_request_that_is_a_link_is_not_read(home, tmp_path):
    planted = tmp_path / "elsewhere.json"
    planted.write_text(json.dumps({"id": "a1", "op": "setup", "args": {}, "cwd": "/home/jdoe/proj",
                                   "created": time.time()}))
    (home / "req-a1.json").symlink_to(planted)
    _, found = mailbox.parse(LocalShell().read(mailbox.list_command()).stdout)
    assert found == []


def test_a_mailbox_that_is_a_link_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    other = tmp_path / "shared"
    other.mkdir()
    _req(other, "a1")
    (tmp_path / ".hpc-hub").mkdir()
    (tmp_path / ".hpc-hub" / "mailbox").symlink_to(other)
    _, found = mailbox.parse(LocalShell().read(mailbox.list_command()).stdout)
    assert found == []


def test_a_request_knows_when_hpchub_wrote_it_on_this_computers_clock(home):
    """hpchub's 10 minutes count from writing its request: a copy waits by that, not by when you said yes."""
    _req(home, "a1", created=time.time() - 100)
    seen = []
    p = _poller(lambda req, cid: (seen.append(req.since), {"ok": True, "result": 1})[1])
    p.pass_once(wait=True)
    _res(home, "a1")
    assert abs(seen[0] - (time.monotonic() - 100)) < 5


@pytest.mark.xfail(strict=True, reason="PB-10: the listing put each request's text after MARK, so a request whose "
                   "text held '@@hpchub-req ' was split there and answered 'could not read this request' every time")
def test_every_request_file_reads_back_as_itself_whatever_text_it_holds(home):
    """Port of the property test MB1 (test_pbt_mailbox_vpn.py) as seeded examples: hpchub writes requests with
    json.dumps, any text in their args."""
    import random
    import string
    rng = random.Random(1010)
    pieces = list("ab \n\t\"\\{}@-") + [mailbox.MARK, "\u00e9", "\U0001f642", mailbox.MARK.strip()]

    def text():
        return "".join(rng.choice(pieces) for _ in range(rng.randint(0, 12)))
    for case in range(60):
        for f in home.iterdir():
            f.unlink()
        want = {}
        for _ in range(rng.randint(1, 3)):
            rid = "".join(rng.choice(string.ascii_letters + string.digits + "_-") for _ in range(rng.randint(1, 12)))
            r = {"op": rng.choice(["run", "copy", "status"]), "cwd": text(), "home": text(),
                 "created": rng.randint(1_700_000_000, 1_800_000_000),
                 "args": {k: text() for k in rng.sample(["prompt", "path", "n"], rng.randint(0, 3))}}
            (home / f"req-{rid}.json").write_text(json.dumps(r, indent=rng.choice([None, 2]),
                                                             ensure_ascii=rng.random() < 0.5))
            want[rid] = (r["op"], r["args"], r["cwd"], r["home"], float(r["created"]), "")
        _, got = mailbox.parse(LocalShell().read(mailbox.list_command()).stdout)
        assert {g.id: (g.op, g.args, g.cwd, g.home, g.created, g.error) for g in got} == want, case
