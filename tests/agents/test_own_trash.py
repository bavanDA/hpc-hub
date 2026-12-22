"""~/.local/bin/trash belongs to the person once they changed it: HPC Hub replaces only a file that is exactly one it
shipped. Runs with nobody watching use HPC Hub's own copy, and never delete what that command keeps."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.agents import permissions
from hpc_hub.core import applog
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster
NOW = (permissions.FILES / "trash").read_text()
HOOKED = {"permissions": {"allow": ["Bash(ls:*)", "Bash(trash:*)"]}, "hooks": {"PreToolUse": [
    {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 -I ~/.claude/hooks/guard.py"}]}]}}


@pytest.fixture
def trash(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(permissions, "_told", set(), raising=False)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps(HOOKED))
    f = tmp_path / ".local" / "bin" / "trash"
    f.parent.mkdir(parents=True)
    return f


def every_way(ssh):
    """What HPC Hub does before a chat or run, and on Save."""
    permissions.migrate_quietly(ssh)
    permissions.save(ssh, permissions.read(ssh))


def test_the_sums_name_the_file_as_it_is_now():
    """Changed it? Put its new sum first in TRASH_SUMS and keep the older ones, or the installed ones never update."""
    assert permissions.TRASH_SUMS[0] == hashlib.sha256((permissions.FILES / "trash").read_bytes()).hexdigest()
    assert len(set(permissions.TRASH_SUMS)) == len(permissions.TRASH_SUMS)


def test_every_version_in_the_history_is_known():
    root = Path(permissions.__file__).parents[2]

    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    paths = ("hpc_hub/agents/guard_files/trash", "hpc_hub/guard_files/trash")
    commits = git("log", "--format=%h", "--", *paths).stdout.decode().split()
    shas = {hashlib.sha256(r.stdout).hexdigest() for c in commits for p in paths
            if (r := git("show", f"{c}:{p}")).returncode == 0}
    if len(commits) < 2:
        pytest.skip("no history here (a shallow checkout or a copy)")
    assert shas <= set(permissions.TRASH_SUMS)


@pytest.mark.parametrize("change", ["KEEP_DAYS=60", "a line at the end", "another program", "an empty file"])
def test_a_changed_trash_command_stays(trash, change):
    text = {"KEEP_DAYS=60": NOW.replace("KEEP_DAYS=7", "KEEP_DAYS=60"), "a line at the end": NOW + "\n",
            "another program": "#!/usr/bin/python3\n# trash-cli\n", "an empty file": ""}[change]
    trash.write_text(text)
    every_way(LocalShell())
    assert trash.read_text() == text and sorted(os.listdir(trash.parent)) == ["trash"]


@pytest.mark.parametrize("target", ["as shipped", "older", "changed", "nothing"])
def test_a_link_stays_a_link(trash, tmp_path, monkeypatch, target):
    dot = tmp_path / "dotfiles" / "trash"
    dot.parent.mkdir()
    text = {"as shipped": NOW, "older": "older\n", "changed": NOW + "#\n"}.get(target)
    if text is not None:
        dot.write_text(text)
    monkeypatch.setattr(permissions, "TRASH_SUMS", (*permissions.TRASH_SUMS, hashlib.sha256(b"older\n").hexdigest()))
    trash.symlink_to(dot)
    every_way(LocalShell())
    assert os.readlink(trash) == str(dot) and (dot.read_text() if text is not None else None) == text


def test_an_older_one_of_hpc_hubs_is_replaced_and_a_missing_one_put_there(trash, monkeypatch):
    monkeypatch.setattr(permissions, "TRASH_SUMS", (*permissions.TRASH_SUMS, hashlib.sha256(b"older\n").hexdigest()))
    trash.write_text("older\n")
    permissions.migrate_quietly(LocalShell())
    assert trash.read_text() == NOW and os.access(trash, os.X_OK)
    trash.unlink()
    permissions.migrate_quietly(LocalShell())  # rm is turned off here, so there must be one
    assert trash.read_text() == NOW
    trash.unlink()
    (trash.parents[2] / ".claude" / "settings.json").write_text("{}")  # never set up: nothing is put there
    permissions.migrate_quietly(LocalShell())
    assert not trash.exists()


def test_the_log_says_once_that_it_stays_and_what_to_do(trash, monkeypatch):
    notes = []
    monkeypatch.setattr(applog, "note", notes.append)
    trash.write_text(NOW + "# mine\n")
    for _ in range(3):
        permissions.migrate_quietly(LocalShell())
    assert len(notes) == 1 and "leaves it as it is" in notes[0] and "another name" in notes[0]


def _bin(tmp_path):
    old = tmp_path / ".trash" / "2020-01-01"
    old.mkdir(parents=True)
    os.utime(old, (0, 0))
    return old


@pytest.mark.parametrize("theirs, kept", [("KEEP_DAYS=60", True), ("none", True), pytest.param(
    "as shipped", False, marks=pytest.mark.skipif(sys.platform == "darwin", reason="the cleanup needs GNU tools"))])
@pytest.mark.parametrize("args", [["a.txt"], ["--empty"]])
def test_hpc_hubs_copy_in_a_run_deletes_nothing_where_yours_is_another(trash, tmp_path, theirs, kept, args):
    """Theirs may keep files longer: only the one that is theirs cleans up."""
    if theirs != "none":
        trash.write_text(NOW if theirs == "as shipped" else NOW.replace("KEEP_DAYS=7", theirs))
    old, run, own = _bin(tmp_path), tmp_path / "run", tmp_path / "own"
    run.mkdir()
    own.mkdir()
    (run / "a.txt").write_text("x")
    (own / "trash").write_text(NOW)
    res = subprocess.run(["bash", str(own / "trash"), *args], cwd=run, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HOME": str(tmp_path), "HPCHUB_TRASH_ONLY": str(run)})
    assert res.returncode == 0, res.stderr
    assert old.exists() == kept
