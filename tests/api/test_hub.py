import io
import json
import os
import subprocess
import sys
import threading

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.hub import Hub


def test_question_waits_for_the_answer():
    events = []
    h = Hub(lambda name, data: events.append((name, data)))
    got = {}
    t = threading.Thread(target=lambda: got.update(answer=h.question("code", {"cluster": "x"})))
    t.start()
    while not events:
        pass
    name, data = events[0]
    assert name == "question" and data["kind"] == "code" and data["cluster"] == "x"
    h.answer(data["id"], "123456")
    t.join(5)
    assert got["answer"] == "123456" and events[-1] == ("question-done", {"id": data["id"]})
    h.answer(data["id"], "late")  # answering twice, or too late, is harmless


def test_stop_signing_in_ends_the_wait_for_the_sign_in_window():
    events = []
    h = Hub(lambda name, data: events.append((name, data)))
    got = {}
    asks = [threading.Thread(target=lambda c=c: got.update({c: h.question("web-login", {"cluster": c})}))
            for c in ("wulver", "yale")]
    for t in asks:
        t.start()
    while len([e for e in events if e[0] == "question"]) < 2:
        pass
    h.drop_questions("wulver")
    asks[0].join(5)
    assert not asks[0].is_alive() and got["wulver"] is None, "Stop ends the wait at once"
    assert asks[1].is_alive(), "another cluster's sign-in goes on"
    yale = next(d["id"] for n, d in events if n == "question" and d["cluster"] == "yale")
    h.answer(yale, "ok")
    asks[1].join(5)
    assert got["yale"] == "ok"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows: a port, not a Unix socket")
def test_a_runtime_folder_too_deep_for_a_socket_is_said(tmp_path):
    """The whole way: the backend ended at once, and only its log said "AF_UNIX path too long". A folder one character
    shorter works."""
    room = (103 if sys.platform == "darwin" else 107) - len("/hpc-hub/askpass-app.sock")
    for length, fits in ((room, True), (room + 1, False)):
        run = tmp_path / ("r" * (length - len(str(tmp_path)) - 1))
        run.mkdir()
        env = {**os.environ, "XDG_RUNTIME_DIR": str(run), "XDG_CACHE_HOME": str(tmp_path / "c")}
        asked = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": m}) + "\n"
                        for i, m in enumerate(("app.status", "sessions.list")))
        res = subprocess.run([sys.executable, "-m", "hpc_hub.api"], input=asked, capture_output=True, text=True,
                             timeout=60, env=env)
        assert res.returncode == 0, res.stderr
        got = {m["id"]: m for m in map(json.loads, res.stdout.splitlines()) if "id" in m}
        if fits:
            assert got[0]["result"] == {"blocked": False, "message": ""} and "result" in got[1]
            continue
        said = got[0]["result"]
        assert said["blocked"] and said["here"] and str(run) in said["message"]["en"]
        assert "XDG_RUNTIME_DIR" in said["message"]["en"] and str(run) in str(got[1]["error"]["message"])
        assert "XDG_RUNTIME_DIR" in res.stderr  # and in the log


def test_an_agents_question_stays_open_when_the_sign_in_stops():
    events, got = [], []
    h = Hub(lambda name, data: events.append((name, data)))
    asks = threading.Thread(target=lambda: got.append(h.yes_no("Submit?", "2 jobs", "Submit", "wulver", "Wulver")))
    asks.start()
    while not events:
        pass
    h.drop_questions("wulver")
    asks.join(0.3)
    assert asks.is_alive() and not got
    h.answer(events[0][1]["id"], "yes")
    asks.join(5)
    assert got == [True]


def test_second_app_leaves_the_clusters_alone(monkeypatch):
    from hpc_hub.core import single
    monkeypatch.setattr(single, "take", lambda wait=0.0: False)
    events = []
    h = Hub(lambda name, data: events.append(name))
    monkeypatch.setattr(h, "_wait_for_lock", lambda: None)  # waits on in the background (tested below)
    h.start(wait=0)
    assert h.blocked and h.sessions == {} and events == ["blocked"]
    try:
        h.session("wulver")
        raise AssertionError("should refuse")
    except RuntimeError as e:
        assert "Another HPC Hub is open" in str(e)


def test_single_lock(tmp_path, monkeypatch):
    import subprocess
    import sys
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    from hpc_hub.core import single
    monkeypatch.setattr(single, "_held", None)
    assert single.take()
    code = "from hpc_hub.core import single; print(single.take())"
    other = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={
        "XDG_RUNTIME_DIR": str(tmp_path), "PATH": "/usr/bin", "HOME": str(tmp_path)})
    assert other.stdout.strip() == "False"  # a second process can't take it while this one holds it



def test_sessions_list_and_answers(monkeypatch):
    from hpc_hub.api import hub as hub_mod
    from hpc_hub.api.methods import app, sessions
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config
    h = Hub(lambda *a: None)
    h.sessions = {c.id: ClusterSession(c, None, h) for c in config.default_clusters()[:1]}
    monkeypatch.setattr(hub_mod, "_hub", h)
    got = sessions.sessions()
    assert [s["id"] for s in got] == ["wulver"] and got[0]["state"] == "Disconnected" and got[0]["node"] == ""
    assert app.status() == {"blocked": False, "message": ""}
    asked = []
    monkeypatch.setattr(h, "answer", lambda qid, answer: asked.append((qid, answer)))
    sessions.answer("abc123", "yes")
    assert asked == [("abc123", "yes")]
    h.blocked = True
    assert app.status()["blocked"] and "Another HPC Hub" in app.status()["message"]
    try:
        sessions.sessions()
        raise AssertionError("should refuse")
    except RuntimeError as e:
        assert "Another HPC Hub is open" in str(e)


# -- 2026-12-01: "why again I see this page": HPC Hub restarted, and the one just closed still held the lock -------

def test_a_new_hpc_hub_waits_for_the_one_just_closed(monkeypatch):
    from hpc_hub.core import single
    tries = []

    def take(wait=0.0):
        tries.append(wait)
        return True  # the old one let go within the wait

    monkeypatch.setattr(single, "take", take)
    h = Hub(lambda name, data: None)
    monkeypatch.setattr(h, "_begin", lambda: setattr(h, "began", True))
    h.start()
    assert tries == [hub_module.LOCK_WAIT] and hub_module.LOCK_WAIT >= 10 and h.began and not h.blocked


def test_a_blocked_hpc_hub_carries_on_by_itself_when_the_other_closes(monkeypatch):
    import threading

    from hpc_hub.core import single
    free = threading.Event()
    monkeypatch.setattr(single, "take", lambda wait=0.0: free.is_set())
    events = []
    began = threading.Event()
    h = Hub(lambda name, data: events.append(name))
    monkeypatch.setattr(h, "_begin", began.set)
    monkeypatch.setattr(h, "_wait_for_lock", lambda poll=0.01, f=Hub._wait_for_lock: f(h, poll))
    h.start(wait=0)
    assert h.blocked and events == ["blocked"] and not began.is_set()
    free.set()  # the other HPC Hub closed
    for _ in range(500):
        if "unblocked" in events:
            break
        threading.Event().wait(0.01)
    assert began.is_set() and not h.blocked and events == ["blocked", "unblocked"]
    assert "carries on by itself" in single.MESSAGE


def test_the_lock_is_let_go_when_the_window_closes(tmp_path, monkeypatch):
    import subprocess
    import sys

    from hpc_hub.api.server import Server
    from hpc_hub.core import single
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(single, "_held", None)
    assert single.take()
    code = "from hpc_hub.core import single; print(single.take())"
    env = {"XDG_RUNTIME_DIR": str(tmp_path), "PATH": "/usr/bin", "HOME": str(tmp_path), "SYSTEMROOT": "C:\\Windows"}

    def other():
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env).stdout.strip()

    assert other() == "False"
    server = Server(out=io.StringIO())
    server.on_close.append(single.release)
    server.serve(iter([]))  # stdin ended: the window is gone
    assert other() == "True"  # a new HPC Hub takes over while this process may still be finishing


def test_closing_does_not_wait_for_a_slow_call(monkeypatch):
    import threading
    import time

    from hpc_hub.api import server as server_mod
    from hpc_hub.api.server import Server
    monkeypatch.setattr(server_mod, "CLOSE_WAIT", 0.2)
    s = Server(out=io.StringIO())
    stuck = threading.Event()
    s.pool.submit(stuck.wait, 30)  # a call stuck on the cluster
    began = time.monotonic()
    s.serve(iter([]))
    assert time.monotonic() - began < 5
    stuck.set()
