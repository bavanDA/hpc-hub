import ast
import io
import json
import pathlib
import re
import subprocess
import sys
import threading
import time

import pytest

from hpc_hub.api.server import Server, method


@method("test.add")
def _add(a, b):
    return a + b


@method("test.fail")
def _fail():
    raise ValueError("nope")


@method("test.stop_fails")
def _stop_fails():
    from hpc_hub.compute.slurm import StopFailed
    raise StopFailed("12345")


@method("test.missing")
def _missing():
    from hpc_hub.agents.catalog import NotInstalled
    raise NotInstalled("Claude isn't installed on Wulver")


def _run(lines: list[str]) -> list[dict]:
    out = io.StringIO()
    Server(out=out).serve(iter(lines))
    return sorted((json.loads(x) for x in out.getvalue().splitlines()), key=lambda m: str(m.get("id")))


def test_calls_errors_and_notifications():
    got = _run(['{"jsonrpc":"2.0","id":1,"method":"test.add","params":{"a":2,"b":3}}\n',
                '{"jsonrpc":"2.0","id":2,"method":"test.fail"}\n',
                '{"jsonrpc":"2.0","id":3,"method":"nope"}\n',
                '{"jsonrpc":"2.0","method":"test.add","params":[1,1]}\n',  # notification: no answer
                "not json\n"])
    by_id = {m["id"]: m for m in got}
    assert by_id[1]["result"] == 5
    assert by_id[2]["error"]["message"] == "nope" and by_id[3]["error"]["code"] == -32601
    assert by_id[None]["error"]["code"] == -32700 and len(got) == 4


def test_an_error_says_its_kind_so_the_app_can_act():
    got = _run(['{"jsonrpc":"2.0","id":1,"method":"test.missing"}\n',
                '{"jsonrpc":"2.0","id":2,"method":"test.fail"}\n'])
    assert got[0]["error"]["data"]["kind"] == "not-installed" and "ref" in got[0]["error"]["data"]
    assert "kind" not in got[1]["error"]["data"]  # an ordinary error has none


def test_a_stop_that_failed_reaches_the_app_with_its_words_and_its_job():
    """2026-12-07: a scancel that failed was only logged, and the screen said stopped while the job ran on."""
    error = _run(['{"jsonrpc":"2.0","id":1,"method":"test.stop_fails"}\n'])[0]["error"]
    assert error["message"] == {"$t": "backend.jobs.stopFailed", "v": {"job": "12345"},
                                "en": "Couldn't stop job 12345. It may still be running."}
    assert error["data"]["kind"] == "stop-failed" and error["data"]["details"] == {"job": "12345"}


def test_events_and_lines_stay_whole():
    out = io.StringIO()
    s = Server(out=out)
    threads = [threading.Thread(target=s.emit, args=("log", {"i": i})) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = out.getvalue().splitlines()
    assert len(lines) == 50 and all(json.loads(x)["params"]["name"] == "log" for x in lines)


def test_backend_process_answers_and_keeps_stdout_clean(tmp_path):
    import os
    req = '{"jsonrpc":"2.0","id":7,"method":"app.version"}\n'
    env = {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)}  # its own lock: a running HPC Hub doesn't matter
    res = subprocess.run([sys.executable, "-m", "hpc_hub.api"], input=req, capture_output=True, text=True,
                         timeout=30, env=env)
    messages = [json.loads(line) for line in res.stdout.splitlines()]  # every stdout line is protocol
    assert next(m for m in messages if m.get("id") == 7)["result"]["version"]


def _answers(out: io.StringIO) -> dict:
    return {m.get("id"): m for m in (json.loads(x) for x in out.getvalue().splitlines())}


def _wait_for(out: io.StringIO, rid, seconds: float = 30) -> dict | None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = _answers(out).get(rid)
        if got:
            return got
        time.sleep(0.01)
    return None


_release = threading.Event()


@method("test.slow_wait", slow=True)
def _slow_wait():
    _release.wait(10)
    return "done"


@method("test.slow_fail", slow=True)
def _slow_fail():
    raise ValueError("slow nope")


def test_a_quick_call_answers_while_every_slow_worker_waits():
    _release.clear()
    out = io.StringIO()
    s = Server(out=out, workers=1, slow_workers=2)
    try:
        for i in range(4):  # more long waits than there are workers of either pool
            s.handle(json.dumps({"jsonrpc": "2.0", "id": f"w{i}", "method": "test.slow_wait"}))
        s.handle('{"jsonrpc":"2.0","id":"q","method":"test.add","params":{"a":2,"b":3}}')
        assert (_wait_for(out, "q") or {}).get("result") == 5
        assert not any(str(k).startswith("w") for k in _answers(out))  # the waits still wait
    finally:
        _release.set()
        s.pool.shutdown(wait=True)
        s.slow_pool.shutdown(wait=True)
    assert all(_answers(out)[f"w{i}"]["result"] == "done" for i in range(4))


def test_the_windows_last_words_wait_for_no_other_call(monkeypatch):
    """The window's lines and its bye come just before it closes. Behind calls that wait on a cluster, or on a busy
    computer, they were never read, and the log said the window crashed."""
    from hpc_hub.api.methods import app  # noqa: F401 - its methods registered
    from hpc_hub.core import applog
    waits, said = threading.Event(), []
    monkeypatch.setattr(applog, "note", lambda line, at="": said.append(line))
    monkeypatch.setattr(applog, "bye", lambda: said.append("bye"))
    method("test.quick_waits")(lambda: waits.wait(60))
    s = Server(out=io.StringIO(), workers=1, slow_workers=1)
    try:
        s.handle('{"jsonrpc":"2.0","method":"test.quick_waits"}')
        for i in range(20):
            s.handle(json.dumps({"jsonrpc": "2.0", "method": "app.log", "params": {"line": f"line {i}"}}))
        s.handle('{"jsonrpc":"2.0","method":"app.bye"}')
        assert "bye" in said  # done already
        assert applog.written(60)  # though the other call still waits
        assert [x for x in said if x != "bye"] == [f"window: line {i}" for i in range(20)]  # in their order
    finally:
        waits.set()


def test_the_window_waits_longer_than_a_closing_backend_takes():
    """Both waited 2 s: with a call still running, the window killed the backend as it wrote its log's last line."""
    from hpc_hub.api import server
    from hpc_hub.core import applog
    rust = (pathlib.Path(__file__).parents[2] / "app/src-tauri/src/backend.rs").read_text(encoding="utf-8")
    window = re.search(r"^const STOP_WAIT: Duration = Duration::from_secs\((\d+)\);", rust, re.M)
    assert window and int(window[1]) >= server.CLOSE_WAIT + 2
    assert int(window[1]) > server.CLOSE_WAIT + 3 * applog.END_WAIT  # with a log that hangs, too


def test_slow_calls_answer_errors_and_notifications_as_quick_ones_do():
    _release.set()
    got = _run(['{"jsonrpc":"2.0","id":1,"method":"test.slow_wait"}\n',
                '{"jsonrpc":"2.0","id":2,"method":"test.slow_fail"}\n',
                '{"jsonrpc":"2.0","method":"test.slow_wait"}\n'])  # notification: no answer
    by_id = {m["id"]: m for m in got}
    assert by_id[1]["result"] == "done" and len(got) == 2
    assert by_id[2]["error"]["message"] == "slow nope" and "ref" in by_id[2]["error"]["data"]


def test_a_slow_method_runs_on_the_slow_pool_and_a_quick_one_does_not():
    names = {}

    @method("test.where_slow", slow=True)
    def _where_slow():
        names["slow"] = threading.current_thread().name

    @method("test.where_quick")
    def _where_quick():
        names["quick"] = threading.current_thread().name

    got = _run(['{"jsonrpc":"2.0","id":1,"method":"test.where_slow"}\n',
                '{"jsonrpc":"2.0","id":2,"method":"test.where_quick"}\n',
                '{"jsonrpc":"2.0","id":3,"method":["not", "a", "name"]}\n'])
    assert names["slow"].startswith("rpc-slow") and not names["quick"].startswith("rpc-slow")
    assert [m["id"] for m in got] == [1, 2]  # a method that isn't a name doesn't stop the others


def _waits_long_in(path: pathlib.Path) -> dict[str, bool]:
    """The methods in a file that (through helpers of the same file) ask a question, wait for a sign-in or a node,
    or check a login over ssh: method name -> marked slow."""
    waits = {"question", "web_login", "for_connect", "_unsaved", "_node", "login_check.check"}
    tree = ast.parse(path.read_text())
    calls: dict[str, set[str]] = {}
    marked: dict[str, tuple[str, bool]] = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        names = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                owner = n.func.value.id if isinstance(n.func.value, ast.Name) else ""
                names.add(f"{owner}.{n.func.attr}" if owner == "login_check" else n.func.attr)
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                names.add(n.func.id)
        calls[node.name] = names
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "method":
                slow = any(k.arg == "slow" and getattr(k.value, "value", False) is True for k in d.keywords)
                marked[node.name] = (d.args[0].value, slow)

    def waits_long(fn: str, seen: set) -> bool:
        seen.add(fn)
        return any(c in waits or (c in calls and c not in seen and waits_long(c, seen)) for c in calls.get(fn, ()))
    return {name: slow for fn, (name, slow) in marked.items() if waits_long(fn, set())}


@pytest.mark.source_scan
def test_methods_that_ask_you_or_wait_for_a_node_are_slow():
    from hpc_hub.api import methods
    found = {}
    for path in pathlib.Path(methods.__file__).parent.rglob("*.py"):
        found.update(_waits_long_in(path))
    assert {"clusters.connect", "clusters.check_login", "tools.agent_start", "tools.ask_start"} <= set(found)
    missing = sorted(name for name, slow in found.items() if not slow)
    assert not missing, f"these can wait minutes, mark them slow=True: {missing}"


def test_the_scan_sees_a_question_asked_through_a_helper(tmp_path):
    f = tmp_path / "m.py"
    f.write_text('def _ask():\n    return hub().question("ask", {})\n\n\n'
                 '@method("demo.ask")\ndef ask():\n    return _ask()\n\n\n'
                 '@method("demo.ask_slow", slow=True)\ndef ask_slow():\n    return _ask()\n\n\n'
                 '@method("demo.quick")\ndef quick():\n    return 1\n')
    assert _waits_long_in(f) == {"demo.ask": False, "demo.ask_slow": True}


def test_the_long_methods_are_slow_and_the_quick_ones_stay_quick():
    from hpc_hub.api import methods
    from hpc_hub.api.server import METHODS, SLOW
    methods.load_all()
    for name in ("clusters.connect", "clusters.check_login", "keys.test", "jobs.submit", "files.zip",
                 "files.extract", "files.move", "files.delete", "latex.git_pull", "latex.git_push", "chat.mode",
                 "servers.check", "desktop.start", "tools.vscode_start", "backup.scan"):
        assert name in METHODS and name in SLOW, name
    for name in ("clusters.list", "app.version", "files.list", "question.answer", "clusters.cancel",
                 "sessions.list", "updates.quick_fix"):
        assert name in METHODS and name not in SLOW, name


# 2026-11-30: one pipe carries everything to the window; a long answer (a PDF, a file) held it until all of it was
# written, and a terminal's output waited behind it (Windows: Claude lagged)

def test_a_long_message_goes_in_parts_that_rebuild_it():
    import hpc_hub.api.server as srv
    out = io.StringIO()
    s = Server(out=out)
    big = {"jsonrpc": "2.0", "id": 7, "result": {"pdf": "x" * (2 * srv.PART + 123), "name": "café ünïcode"}}
    s.send(big)
    lines = out.getvalue().splitlines()
    assert len(lines) == 3
    parts = [json.loads(ln) for ln in lines]
    assert all(p["method"] == "part" and p["params"]["of"] == 3 for p in parts)
    assert [p["params"]["i"] for p in parts] == [0, 1, 2]
    assert all(len(ln) < srv.PART + 200 for ln in lines)  # each line stays short
    assert json.loads("".join(p["params"]["s"] for p in parts)) == big


def test_a_short_message_is_one_line_as_before():
    out = io.StringIO()
    Server(out=out).send({"jsonrpc": "2.0", "id": 1, "result": 3})
    assert out.getvalue() == '{"jsonrpc":"2.0","id":1,"result":3}\n'


def test_the_pipe_is_let_go_between_parts_so_others_go_in_between():
    import hpc_hub.api.server as srv
    out = io.StringIO()
    s = Server(out=out)
    taken = []

    class Counting:
        def __enter__(self):
            taken.append(1)

        def __exit__(self, *a):
            return False
    s.lock = Counting()
    s.send({"r": "y" * (3 * srv.PART)})
    assert len(taken) == 4  # once per part, never once for all of it


def test_parts_of_two_long_messages_sent_together_still_rebuild():
    import hpc_hub.api.server as srv
    out = io.StringIO()
    s = Server(out=out)
    a, b = {"id": 1, "r": "a" * (2 * srv.PART)}, {"id": 2, "r": "b" * (2 * srv.PART)}
    ts = [threading.Thread(target=s.send, args=(m,)) for m in (a, b)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    got: dict[int, list] = {}
    for ln in out.getvalue().splitlines():
        p = json.loads(ln)["params"]
        got.setdefault(p["n"], []).append(p)
    whole = [json.loads("".join(p["s"] for p in sorted(ps, key=lambda p: p["i"]))) for ps in got.values()]
    assert sorted(whole, key=lambda m: m["id"]) == [a, b]


def test_a_slurm_method_says_a_server_has_no_slurm_before_it_runs(monkeypatch):
    """method(slurm=True): Jobs, Usage, Backup and Schedules on a server without Slurm say so, and never run."""
    from types import SimpleNamespace

    from hpc_hub.api import hub as hub_mod
    from hpc_hub.api.server import METHODS
    ran = []

    @method("test.slurm_only", slurm=True)
    def _slurm_only(cluster: str, x: int = 0):
        ran.append(cluster)
        return x

    cfg = SimpleNamespace(name="Lab server")
    monkeypatch.setattr(hub_mod, "_hub", SimpleNamespace(sessions={
        "srv-lab": SimpleNamespace(cfg=cfg, runs_slurm=False), "wulver": SimpleNamespace(cfg=cfg, runs_slurm=True)}))
    with pytest.raises(RuntimeError, match="Lab server doesn't have Slurm"):
        METHODS["test.slurm_only"](cluster="srv-lab")
    with pytest.raises(RuntimeError):
        _slurm_only("srv-lab", 1)
    assert METHODS["test.slurm_only"](cluster="wulver", x=2) == 2 and ran == ["wulver"]
