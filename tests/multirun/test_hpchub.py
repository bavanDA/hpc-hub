"""The hpchub command as the cluster runs it (python3 3.6+, apart from the app): a request goes into the mailbox
whole, the answer comes back, and an answer that never comes takes the request back."""

import ast
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hpc_hub.multirun import install

pytestmark = pytest.mark.skipif(os.name != "posix", reason="a make-believe Linux cluster")


@pytest.fixture
def hpchub(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("hpchub_script", str(install.COMMAND))
    spec = importlib.util.spec_from_loader("hpchub_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "MAILBOX", str(tmp_path / "mailbox"))
    monkeypatch.setattr(mod, "EVERY", 0.01)
    return mod


def _answer_when_asked(folder: Path, answer: dict, seen: list, after: float = 0.0):
    """Stands in for HPC Hub: reads the first request, then writes its answer as mailbox.answer_command does."""
    def work():
        end = time.time() + 30
        while time.time() < end:
            reqs = list(folder.glob("req-*.json")) if folder.is_dir() else []
            if reqs:
                seen.append(json.loads(reqs[0].read_text()))
                time.sleep(after)
                rid = seen[0]["id"]
                (folder / f".res-{rid}.tmp").write_text(json.dumps({"id": rid, **answer}))
                os.replace(folder / f".res-{rid}.tmp", folder / f"res-{rid}.json")
                reqs[0].unlink()
                return
            time.sleep(0.01)
    th = threading.Thread(target=work, daemon=True)
    th.start()
    return th


def test_runs_on_python_3_6_without_the_app():
    text = install.COMMAND.read_text()
    tree = ast.parse(text, feature_version=(3, 6))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
            assert not any(n.startswith("hpc_hub") for n in names), node.lineno
            assert all(n.split(".")[0] in sys.stdlib_module_names for n in names if n), node.lineno
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            raise AssertionError(f"line {node.lineno} needs a newer Python")
    for newer in ("capture_output=", "dataclasses", ".removeprefix(", ".removesuffix(", "text=True"):
        assert newer not in text
    assert text.startswith("#!/usr/bin/env python3\n")


def test_a_request_is_written_whole_and_the_answer_printed(hpchub, tmp_path, monkeypatch):
    folder = tmp_path / "mailbox"
    monkeypatch.chdir(tmp_path)
    seen, out, err = [], io.StringIO(), io.StringIO()
    th = _answer_when_asked(folder, {"ok": True, "result": {"clusters": [{"id": "wulver"}]}}, seen)
    assert hpchub.main(["clusters"], out, err) == 0
    th.join()
    req = seen[0]
    assert req["op"] == "clusters" and req["args"] == {} and req["cwd"] == str(tmp_path)
    assert req["home"] == os.path.expanduser("~")  # where a cluster's project goes is said from home
    assert abs(req["created"] - time.time()) < 10 and len(req["id"]) == 32
    assert json.loads(out.getvalue()) == {"clusters": [{"id": "wulver"}]}
    assert list(folder.iterdir()) == []  # the answer read is gone, and so is the request
    assert oct(folder.stat().st_mode & 0o777) == "0o700"


def test_the_request_appears_only_complete(hpchub, tmp_path, monkeypatch):
    """Written under a dot name first and renamed: HPC Hub lists req-*.json only."""
    renames = []
    real = os.rename
    monkeypatch.setattr(hpchub.os, "rename", lambda a, b: (renames.append((a, b)), real(a, b)))
    rid = hpchub.request("plan", {"jobs": [{"name": "g07"}]})
    (src, dst), = renames
    assert Path(src).name == f".req-{rid}.json.tmp" and Path(dst).name == f"req-{rid}.json"
    assert json.loads(Path(dst).read_text())["args"] == {"jobs": [{"name": "g07"}]}
    assert oct(Path(dst).stat().st_mode & 0o777) == "0o600"


def test_an_error_answer_goes_to_stderr_with_exit_code_1(hpchub, tmp_path):
    seen, out, err = [], io.StringIO(), io.StringIO()
    th = _answer_when_asked(tmp_path / "mailbox", {"ok": False, "error": "The person said no"}, seen)
    assert hpchub.main(["submit", '{"run": "r3fa91c"}'], out, err) == 1
    th.join()
    assert seen[0]["args"] == {"run": "r3fa91c"}
    assert out.getvalue() == "" and "The person said no" in err.getvalue()


def test_no_answer_in_time_takes_the_request_back(hpchub, tmp_path):
    err = io.StringIO()
    rid = hpchub.request("status", {})
    assert hpchub.wait(rid, limit=0.3, hint=0.1, err=err) is None
    assert "Waiting for HPC Hub on your laptop" in err.getvalue()
    assert err.getvalue().count("Waiting") == 1  # the hint once
    assert list((tmp_path / "mailbox").iterdir()) == []  # a yes that comes later runs nothing


def test_a_quick_answer_gives_no_hint(hpchub, tmp_path):
    seen, err = [], io.StringIO()
    th = _answer_when_asked(tmp_path / "mailbox", {"ok": True, "result": 1}, seen)
    rid = hpchub.request("notes", {})
    assert hpchub.wait(rid, limit=5, hint=3, err=err) == {"id": rid, "ok": True, "result": 1}
    th.join()
    assert err.getvalue() == ""


def test_bad_op_and_bad_arguments_never_reach_the_mailbox(hpchub, tmp_path):
    out, err = io.StringIO(), io.StringIO()
    assert hpchub.main(["rm", "-rf"], out, err) == 2
    assert "no op 'rm'" in err.getvalue() and "clusters, plan, setup, submit, status, stop, notes" in err.getvalue()
    assert hpchub.main(["status", "not json"], out, err) == 2
    assert hpchub.main(["status", "[1, 2]"], out, err) == 2
    assert not (tmp_path / "mailbox").exists()


def test_help_names_every_op(hpchub):
    out = io.StringIO()
    assert hpchub.main(["help"], out) == 0 and hpchub.main([], out) == 0
    for name in ("clusters", "plan", "setup", "submit", "status", "stop", "notes"):
        assert f"\n  {name} " in out.getvalue()


def test_old_answers_nobody_read_are_cleaned_up(hpchub, tmp_path):
    folder = tmp_path / "mailbox"
    folder.mkdir()
    old, new = folder / "res-old.json", folder / "res-new.json"
    old.write_text("{}")
    new.write_text("{}")
    os.utime(old, (time.time() - 2 * 3600,) * 2)
    hpchub.request("status", {})
    assert not old.exists() and new.exists()


def test_as_a_command_with_arguments_on_stdin(tmp_path):
    """The script itself, as an agent runs it: HOME is the made-up cluster's home folder."""
    folder = tmp_path / "home" / ".hpc-hub" / "mailbox"
    seen = []
    th = _answer_when_asked(folder, {"ok": True, "result": {"checks": []}}, seen)
    res = subprocess.run([sys.executable, str(install.COMMAND), "plan", "-"], input='{"jobs": [{"name": "g07"}]}',
                         capture_output=True, text=True, timeout=30, cwd=tmp_path,
                         env={**os.environ, "HOME": str(tmp_path / "home")})
    th.join()
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"checks": []} and seen[0]["args"] == {"jobs": [{"name": "g07"}]}


def test_the_mailbox_is_made_yours_only_even_when_it_was_open(hpchub, tmp_path):
    folder = tmp_path / "mailbox"
    folder.mkdir(mode=0o777)
    os.chmod(folder, 0o777)
    hpchub.request("status", {})
    assert oct(folder.stat().st_mode & 0o777) == "0o700"


def test_an_answer_that_is_a_link_is_not_taken(hpchub, tmp_path):
    rid = hpchub.request("status", {})
    planted = tmp_path / "planted.json"
    planted.write_text(json.dumps({"id": rid, "ok": True, "result": "planted"}))
    (tmp_path / "mailbox" / f"res-{rid}.json").symlink_to(planted)
    assert hpchub.wait(rid, limit=0.3, hint=5, err=io.StringIO()) is None
