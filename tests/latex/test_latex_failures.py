"""LaTeX failures leave a trace and take nothing down (2026-12-06): a background version that fails, a notes file
that isn't HPC Hub's, a GitHub look that fails, a sync that can't be cleared."""

import base64
import subprocess
import time

from hpc_hub.latex import github, notes, saved
from hpc_hub.latex.sync import record


class Said:
    """An ssh stand-in: answers each command with the next answer (or raises it), keeps its log lines."""

    def __init__(self, *answers):
        self.answers, self.lines = list(answers), []

    def log(self, line: str) -> None:
        self.lines.append(line)

    def run(self, command, timeout=60, fast=None):
        got = self.answers.pop(0) if self.answers else subprocess.CompletedProcess(command, 0, "", "")
        if isinstance(got, Exception):
            raise got
        return got


def done(rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess("", rc, out, err)


def test_a_background_version_that_fails_is_logged(monkeypatch):
    """It was dropped without a word ("a version is a bonus"): still never shown, but now in the cluster's log."""
    ssh = Said(done(0, "/home/jdoe/thesis\nabc123\n"))

    def broken(*a, **kw):
        raise OSError("disk quota exceeded")
    monkeypatch.setattr(saved, "save", broken)
    monkeypatch.setattr(saved, "_last", {})
    saved.auto(ssh, "/home/jdoe/thesis/main.tex", "save")
    for _ in range(100):
        if ssh.lines:
            break
        time.sleep(0.02)
    assert ssh.lines and ssh.lines[0].startswith("Saved versions: keeping a version of /home/jdoe/thesis failed:")
    assert "OSError: disk quota exceeded" in ssh.lines[0]


def test_a_notes_file_that_isnt_json_is_said():
    ssh = Said(done(0, "HAVE\n" + base64.b64encode(b"{not json").decode()))  # notes._read reads the bytes
    assert notes._read(ssh, "/home/jdoe/thesis/.hpc-hub/notes.json")[0] == []
    assert ssh.lines[0].startswith("Notes: /home/jdoe/thesis/.hpc-hub/notes.json isn't HPC Hub's notes file")


def test_a_github_look_that_fails_is_said():
    ssh = Said(subprocess.TimeoutExpired("gh", 45))
    err = "remote: Invalid username or password.\nfatal: Authentication failed for 'https://github.com/jdoe/thesis/'"
    assert github.auth_failed(err)
    assert github.explain(ssh, "/home/jdoe/thesis", "origin", err) is None
    assert ssh.lines[0].startswith("GitHub: looking at why the sign-in was turned down failed: TimeoutExpired")


def test_a_sync_that_cant_be_cleared_is_said():
    ssh = Said(done(255, "", "Connection to login.example.edu closed.\n"))
    record.clear(ssh, {"root": "/home/jdoe/thesis", "git_dir": "/home/jdoe/thesis/.git"})
    assert ssh.lines == ["Sync: clearing what a sync left in /home/jdoe/thesis failed (exit code 255): Connection "
                         "to login.example.edu closed."]
