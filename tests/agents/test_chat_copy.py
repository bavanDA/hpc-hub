import json
import os
from types import SimpleNamespace

import pytest

from hpc_hub.agents import chat_copy, chats
from hpc_hub.files import transfer
from tests.helpers import LocalShell


class HomeShell(LocalShell):
    """A 'cluster' whose $HOME is its own folder."""

    def __init__(self, home):
        self.home = str(home)

    def argv(self, command, tty=False):
        return ["env", f"HOME={self.home}", "bash", "-c", command]
    node_argv = argv

    def run(self, command, timeout=60, fast=None):
        import subprocess
        return subprocess.run(self.argv(command), capture_output=True, text=True, timeout=timeout)
    on_login = run


def test_project_dir_matches_claude():
    assert chat_copy.project_dir("/mmfs1/scratch/mygroup/jdoe/myproj") == "-mmfs1-scratch-mygroup-jdoe-myproj"
    assert chat_copy.project_dir("/home/a/my.proj_x/") == "-home-a-my-proj-x"


def test_moved_changes_whole_paths_only():
    data = b'{"cwd":"/s/myproj","t":"see /s/myproj/a.c and /s/myproj2"}'
    assert chat_copy.moved(data, "/s/myproj", "/e/kp") == b'{"cwd":"/e/kp","t":"see /e/kp/a.c and /s/myproj2"}'


def test_copy_chat_with_its_files(tmp_path):
    wulver, expanse = tmp_path / "w", tmp_path / "e"
    pdir = wulver / ".claude/projects/-s-myproj"
    (pdir / "abc/subagents").mkdir(parents=True)
    (pdir / "abc/subagents/agent-1.jsonl").write_text("{}\n")
    (pdir / "abc.jsonl").write_text(json.dumps({"type": "user", "cwd": "/s/myproj"}) + "\n")
    (wulver / ".claude/file-history/abc").mkdir(parents=True)
    (wulver / ".claude/file-history/abc/f1").write_text("old")
    chat = chats.Chat("abc", "/s/myproj", "t", "", "", 0, 100, "-s-myproj")
    folder = chat_copy.copy(HomeShell(wulver), chat, HomeShell(expanse), "~/myproj", transfer.Progress())
    assert folder == f"{expanse}/myproj"
    new = expanse / ".claude/projects" / chat_copy.project_dir(folder)
    assert json.loads((new / "abc.jsonl").read_text())["cwd"] == folder
    assert (new / "abc/subagents/agent-1.jsonl").exists()
    assert (expanse / ".claude/file-history/abc/f1").read_text() == "old"
    assert not os.path.exists(new / "abc.jsonl.new")


def test_copy_files_the_chat_under_the_real_folder(tmp_path):
    """Wulver's /scratch is a link to /mmfs1/scratch: Claude looks the chat up under the real path."""
    wulver = tmp_path / "w"
    pdir = wulver / ".claude/projects/-s-myproj"
    pdir.mkdir(parents=True)
    (pdir / "abc.jsonl").write_text(json.dumps({"type": "user", "cwd": "/s/myproj"}) + "\n")
    (tmp_path / "mmfs1-scratch").mkdir()
    (tmp_path / "scratch").symlink_to(tmp_path / "mmfs1-scratch")
    chat = chats.Chat("abc", "/s/myproj", "t", "", "", 0, 100, "-s-myproj")
    folder = chat_copy.copy(HomeShell(wulver), chat, HomeShell(wulver), str(tmp_path / "scratch/groupB/myproj"),
                            transfer.Progress())
    assert folder == str(tmp_path / "mmfs1-scratch/groupB/myproj")
    new = wulver / ".claude/projects" / chat_copy.project_dir(folder)
    assert json.loads((new / "abc.jsonl").read_text())["cwd"] == folder


def _one_chat(home):
    pdir = home / ".claude/projects/-s-myproj"
    pdir.mkdir(parents=True)
    (pdir / "abc.jsonl").write_text(json.dumps({"type": "user", "cwd": "/s/myproj"}) + "\n")
    return chats.Chat("abc", "/s/myproj", "t", "", "", 0, 100, "-s-myproj")


class GoneShell(HomeShell):
    """A cluster whose login went away: writing the chat fails with nothing said, on the node and the login node."""

    def __init__(self, home, alive):
        super().__init__(home)
        self.cfg, self._alive = SimpleNamespace(name="Lab"), alive

    def argv(self, command, tty=False):
        return ["sh", "-c", "cat >/dev/null; exit 255"] if "cat >" in command else super().argv(command, tty)

    def node_argv(self, command, tty=False):
        return ["sh", "-c", "cat >/dev/null; exit 255"]

    def alive(self):
        return self._alive


def test_a_copy_to_a_cluster_whose_connection_was_lost_says_so(tmp_path):
    """2026-12-16: Wulver stopped answering mid-copy and HPC Hub let the login go; the copy said only "Could not write
    the chat"."""
    chat, src = _one_chat(tmp_path / "w"), HomeShell(tmp_path / "w")
    lost = "^The connection to Lab was lost. Reconnect it, then copy again.$"
    with pytest.raises(transfer.TransferError, match=lost):
        chat_copy.copy(src, chat, GoneShell(tmp_path / "e", alive=False), "~/p", transfer.Progress())
    with pytest.raises(transfer.TransferError, match=r"^Could not write the chat \(exit 255\)$"):
        chat_copy.copy(src, chat, GoneShell(tmp_path / "e", alive=True), "~/p", transfer.Progress())


def test_a_copied_chat_is_yours_only_on_a_cluster_shared_with_others(tmp_path):
    """Other people on the cluster can read a home folder that isn't 700: the chat copied there (what you and the
    agent said, file contents, maybe keys) and the folders made for it are only yours, whatever the umask."""
    wulver, expanse = tmp_path / "w", tmp_path / "e"
    chat = _one_chat(wulver)
    expanse.mkdir()
    old = os.umask(0o022)
    try:
        folder = chat_copy.copy(HomeShell(wulver), chat, HomeShell(expanse), "~/myproj", transfer.Progress())
    finally:
        os.umask(old)
    new = expanse / ".claude/projects" / chat_copy.project_dir(folder)
    for path in (expanse / ".claude", expanse / ".claude/projects", new, new / "abc.jsonl"):
        assert os.stat(path).st_mode & 0o077 == 0, f"{path} is open to others: {oct(os.stat(path).st_mode)}"


def test_copy_falls_back_to_login_node_when_compute_node_ssh_fails(tmp_path):
    """If node_argv exits 255 (dead compute node / LogLevel=ERROR silent fail), fall back to login-node argv."""
    wulver, expanse = tmp_path / "w", tmp_path / "e"
    pdir = wulver / ".claude/projects/-s-myproj"
    pdir.mkdir(parents=True)
    (pdir / "abc.jsonl").write_text(json.dumps({"type": "user", "cwd": "/s/myproj"}) + "\n")

    class FlakyNodeShell(HomeShell):
        def node_argv(self, command, tty=False):
            return ["bash", "-c", "exit 255"]

    chat = chats.Chat("abc", "/s/myproj", "t", "", "", 0, 100, "-s-myproj")
    folder = chat_copy.copy(HomeShell(wulver), chat, FlakyNodeShell(expanse), "~/myproj", transfer.Progress())
    new = expanse / ".claude/projects" / chat_copy.project_dir(folder)
    assert json.loads((new / "abc.jsonl").read_text())["cwd"] == folder


def test_copy_tries_again_when_the_cluster_refuses_a_session(monkeypatch, tmp_path):
    """Too many sessions at once: ssh says "Session open refused by peer". The copy waits and tries again."""
    from hpc_hub.core.ssh import REFUSED

    chat, expanse = _one_chat(tmp_path / "w"), tmp_path / "e"
    runs, waits = tmp_path / "runs", []

    class BusyShell(HomeShell):
        def node_argv(self, command, tty=False):
            if "cat >" not in command:
                return super().node_argv(command, tty)
            busy = f"cat >/dev/null; echo 'channel 2: open failed: {REFUSED}' >&2; exit 255"
            return ["sh", "-c", f'echo x >> "$0"; [ "$(wc -l < "$0")" -ge 3 ] || {{ {busy}; }}; exec "$@"', str(runs),
                    *super().node_argv(command, tty)]

        def argv(self, command, tty=False):
            assert "cat >" not in command, "the node answered in the end: no login-node fallback"
            return super().argv(command, tty)

    monkeypatch.setattr(chat_copy, "time", SimpleNamespace(sleep=waits.append))
    folder = chat_copy.copy(HomeShell(tmp_path / "w"), chat, BusyShell(expanse), "~/p", transfer.Progress())
    new = expanse / ".claude/projects" / chat_copy.project_dir(folder)
    assert json.loads((new / "abc.jsonl").read_text())["cwd"] == folder
    assert runs.read_text().count("x") == 3 and waits == [0.5, 1.5]
