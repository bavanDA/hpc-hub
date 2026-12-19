import subprocess
from pathlib import Path

import pytest

from hpc_hub.api.methods import terminals
from hpc_hub.compute.slurm import Allocation
from hpc_hub.terminals import pages, tmux


class FakeSsh:
    """Records what would run on the cluster."""

    def __init__(self, out: str = ""):
        self.out, self.ran, self.on_node, self.silent = out, [], {}, set()

    def argv(self, command=None, tty=False):
        return ["ssh", *(["-tt"] if tty else []), "jdoe@cluster", *([command] if command else [])]
    node_argv = argv

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        return subprocess.CompletedProcess(command, 0, self.out, "")
    on_login = run

    def run_on_host(self, node, command, timeout=15):
        self.ran.append((node, command))
        if node in self.silent:  # a node that doesn't answer
            return subprocess.CompletedProcess(command, 255, "", "ssh: connect to host timed out")
        mark = f"{tmux.READ_MARK}\n" if tmux.READ_MARK in command else ""
        return subprocess.CompletedProcess(command, 0, self.on_node.get(node, "") + mark, "")

    def once_on_host(self, node, command, timeout=30):
        """None: no shell kept on that node, so keys take the ssh hop (what the tests above look at)."""
        if not getattr(self, "kept", False):
            return None
        self.ran.append((node, command))
        return subprocess.CompletedProcess(command, 0, "", "")


class FakeSession:
    def __init__(self, ssh, allocation=None):
        self.ssh, self.allocation = ssh, allocation


class FakeHub:
    def __init__(self, session):
        self.s = session

    def connected(self, cluster):
        if cluster != "wulver":
            raise RuntimeError(f"Connect to {cluster} first")
        return self.s


@pytest.fixture
def ssh(monkeypatch):
    ssh = FakeSsh()
    monkeypatch.setattr(terminals, "hub", lambda: FakeHub(FakeSession(ssh, Allocation("123", "n0042"))))
    return ssh


def test_list_gives_sessions_with_colors(ssh):
    mine = tmux.SEP.join(["build", "100", "0", "Build", "#2ec27e", "bash", "1", "/home/jdoe"])
    agent = tmux.SEP.join(["hpchub-claude-123-0900", "200", "1", "", "", "srun", "1", "/h"])
    ssh.out = f"login1\nTMUX_OK\n{mine}\nSCREEN_LIST\nJOB_LIST\n123 n0042\nNODE_LIST\nn0042\n"
    ssh.on_node = {"n0042": f"{agent}\n"}
    got = terminals.sessions("wulver")
    assert got["host"] == "login1" and got["has_tmux"] and got["nodes"] == {"123": "n0042"}
    claude, build = got["sessions"]
    assert claude["node"] == "n0042" and claude["agent"] == "claude" and claude["job"] == "123"
    assert claude["color"] == tmux.AGENT_COLORS["claude"] and claude["title"] == claude["name"]
    assert build["title"] == "Build" and build["color"] == "#2ec27e" and build["node"] == ""
    assert (build["path"], claude["path"]) == ("/home/jdoe", "/h")  # the folder each one is in now


def test_list_says_where_it_read_and_asks_the_tabs_node_too(ssh):
    """2026-11-23: a tab said "This session has ended" while it ran on: its node didn't answer the listing."""
    row = tmux.SEP.join(["hpchub-term-1123-1000", "100", "0", "Terminal", "", "claude", "1", "/h"])
    ssh.out = "login1\nTMUX_OK\nSCREEN_LIST\nJOB_LIST\nNODE_LIST\n"  # squeue gave nothing this time
    ssh.silent = {"n0007"}
    got = terminals.sessions("wulver", node="n0007")
    assert "n0007" in [r[0] for r in ssh.ran if isinstance(r, tuple)]  # asked, though not among the jobs' nodes
    assert got["read"] == ["", "n0042"]  # n0007 didn't answer
    ssh.silent, ssh.on_node["n0007"] = set(), f"{row}\n"
    got = terminals.sessions("wulver", node="n0007")
    assert "n0007" in got["read"] and [s["node"] for s in got["sessions"]] == ["n0007"]


def test_a_login_node_that_gives_nothing_read_nowhere(ssh):
    ssh.out, ssh.silent = "", {"n0042"}
    assert terminals.sessions("wulver")["read"] == []  # nor did the node in use


def test_not_connected_says_so(ssh):
    with pytest.raises(RuntimeError, match="Connect to yale first"):
        terminals.sessions("yale")


def test_attach_rides_ssh_with_a_tty(ssh):
    got = terminals.command("wulver", session="build")
    assert got["argv"][:2] == ["ssh", "-tt"] and got["argv"][-1].endswith("exec tmux attach-session -t =build")
    on_node = terminals.command("wulver", session="hpchub-claude-123-0900", node="n0042")
    assert "n0042" in on_node["argv"][-1] and on_node["node"] == "n0042"
    with pytest.raises(ValueError):
        terminals.command("wulver", session="x", kind="zsh")


def test_new_terminal_on_the_compute_node(ssh):
    got = terminals.command("wulver", new={"name": "Thesis", "node": True, "folder": "~/thesis", "color": "#e01b24"})
    line = got["argv"][-1]
    assert got["name"].startswith("hpchub-term-") and got["node"] == "n0042" and got["title"] == "Thesis"
    assert line.startswith("exec ssh") and "n0042" in line and "@hpchub_label" in line and "thesis" in line
    login = terminals.command("wulver", new={"name": "", "folder": ""})
    assert login["node"] == "" and login["title"] == "Terminal" and login["argv"][-1].startswith("if command -v tmux")


def test_new_terminal_needs_a_node_for_the_node(monkeypatch):
    monkeypatch.setattr(terminals, "hub", lambda: FakeHub(FakeSession(FakeSsh())))
    with pytest.raises(RuntimeError, match="No compute node"):
        terminals.command("wulver", new={"node": True})


def test_rename_and_stop_run_tmux(ssh):
    terminals.rename("wulver", "build", " New name ", node="n0042")
    terminals.stop("wulver", "1234.work", kind="screen")
    rename, stop = ssh.ran
    assert rename.startswith("ssh") and "n0042" in rename and "@hpchub_label" in rename and "=build:" in rename
    assert stop == "screen -S 1234.work -X quit"
    with pytest.raises(ValueError):
        terminals.rename("wulver", "build", "  ")
    assert len(ssh.ran) == 2


def test_rename_can_rename_the_claude_chat_too(ssh):
    import base64
    terminals.rename("wulver", "hpchub-claude-1234-a1b2c3d4", "Thesis\nfigures", node="n0042", chat=True)
    label, typed = ssh.ran
    assert "=hpchub-claude-1234-a1b2c3d4:" in typed and "send-keys" in typed and "Enter" in typed
    sent = next(base64.b64decode(w).decode() for w in typed.split() if _b64(w))
    assert sent == "/rename Thesis figures"  # one line
    ssh.ran.clear()
    terminals.rename("wulver", "hpchub-term-1114-101010", "Build", chat=True)  # a plain terminal has no chat
    terminals.rename("wulver", "hpchub-claude-1234-a1b2c3d4", "Build")  # not asked
    assert len(ssh.ran) == 2 and not any("send-keys" in r for r in ssh.ran)


def _b64(word: str) -> bool:
    import base64
    import binascii
    try:
        return base64.b64decode(word, validate=True).decode().startswith("/rename")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False


def test_tmux_buffer(ssh):
    ssh.out = "copied text\n"
    assert terminals.buffer("wulver") == "copied text" and "save-buffer" in ssh.ran[0]


def test_links_in_output():
    text = ("Open https://vscode.dev/tunnel/abc123/home/jdoe in a browser\n"
            "To sign in, use a web browser to open https://github.com/login/device and enter the code ABCD-1234")
    tunnel, device = terminals.links_in(text)
    assert tunnel["kind"] == "tunnel" and tunnel["tunnel"] == "abc123"
    assert device["kind"] == "device-login" and device["code"] == "ABCD-1234"
    assert terminals.links_in("see https://example.com") == []


def test_send_types_into_a_session_on_its_node(ssh):
    terminals.send("wulver", "hpchub-claude-123-0900", "fix line 3\nplease", node="n0042")
    (line,) = ssh.ran
    assert "n0042" in line and "paste-buffer -p" in line and "Enter" in line
    with pytest.raises(ValueError, match="Nothing"):
        terminals.send("wulver", "s", "   ")


def test_keys_go_through_the_shell_kept_on_the_node(ssh):
    """No ssh hop from the login node (about 0.5 s on Wulver) when a shell is kept on the session's node."""
    ssh.kept = True
    terminals.send("wulver", "hpchub-claude-123-0900", "fix line 3", node="n0042")
    ((node, line),) = ssh.ran
    assert node == "n0042" and "paste-buffer -p" in line and not line.startswith("ssh")


def test_history_reads_on_the_sessions_node(monkeypatch):
    from hpc_hub.api.methods import terminal_history

    ssh = FakeSsh()
    monkeypatch.setattr(terminal_history, "hub", lambda: FakeHub(FakeSession(ssh)))
    terminal_history.read_history("wulver", "hpchub-term-1", node="n0042", start=5, count=10)
    assert ssh.ran[-1][0] == "n0042" and "capture-pane" in ssh.ran[-1][1]
    terminal_history.read_history("wulver", "build", start=None, count=10)
    assert isinstance(ssh.ran[-1], str) and "capture-pane" in ssh.ran[-1]


def test_marks_store_under_the_clusters_home(monkeypatch):
    from hpc_hub.api.methods import terminal_history

    ssh = FakeSsh()
    monkeypatch.setattr(terminal_history, "hub", lambda: FakeHub(FakeSession(ssh)))
    ssh.out = ""
    got = terminal_history.mark_add("wulver", "hpchub-term-1", "Table", 4, 2, "| a |\n| b |")
    assert got["name"] == "Table" and got["text"] == "| a |\n| b |"
    assert any("hpc-hub/marks" in c for c in ssh.ran if isinstance(c, str))


# -- pasting an image ------------------------------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


@pytest.fixture
def home(monkeypatch, tmp_path):
    from tests.helpers import LocalShell
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(terminals, "hub", lambda: FakeHub(FakeSession(LocalShell())))
    return tmp_path


def test_a_pasted_image_lands_in_a_private_folder_and_gives_its_path(home):
    import base64
    import stat
    path = terminals.paste_image("wulver", base64.b64encode(PNG).decode(), "image/png")
    folder = home / ".hpc-hub" / "pastes"
    assert path.startswith(str(folder) + "/") and path.endswith(".png") and " " not in path
    saved = folder / path.rsplit("/", 1)[1]
    assert saved.read_bytes() == PNG
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700 and stat.S_IMODE(saved.stat().st_mode) == 0o600
    second = terminals.paste_image("wulver", base64.b64encode(PNG).decode(), "image/jpeg")
    assert second != path and second.endswith(".jpg")


def test_old_pastes_are_cleaned_up(home):
    import base64
    import os
    folder = home / ".hpc-hub" / "pastes"
    folder.mkdir(parents=True)
    old, mine = folder / "old.png", home / "keep.png"
    old.write_bytes(PNG)
    mine.write_bytes(PNG)
    os.utime(old, (0, 0))
    terminals.paste_image("wulver", base64.b64encode(PNG).decode(), "image/png")
    assert not old.exists() and mine.exists()


@pytest.mark.parametrize("data,kind,why", [("", "image/png", "Nothing"), ("not base64!", "image/png", "image"),
                                           ("aGk=", "text/html", "Not an image"),
                                           ("aGk=", "image/svg+xml", "Not an image")])
def test_paste_image_refuses(home, data, kind, why):
    with pytest.raises(ValueError, match=why):
        terminals.paste_image("wulver", data, kind)


def test_paste_image_refuses_huge(home, monkeypatch):
    import base64
    monkeypatch.setattr(terminals, "PASTE_MAX", 10)
    with pytest.raises(ValueError, match="too big"):
        terminals.paste_image("wulver", base64.b64encode(PNG).decode(), "image/png")


# -- a page opened from Code ------------------------------------------------------------------------------


def test_code_opens_a_page_by_its_full_path_with_its_files(home, monkeypatch):
    """2026-11-29: Code's Open in browser asks for the open file by its full path, with no session or node."""
    site = home / "project" / "lab" / "survey"
    site.mkdir(parents=True)
    (site / "report.html").write_text('<link href="style.css"><h1>Survey</h1>')
    (site / "style.css").write_text("h1{}")
    here = home / "Downloads" / "HPC Hub" / "wulver"
    monkeypatch.setattr(terminals.downloads, "cluster_folder", lambda cluster: here)
    got = terminals.page("wulver", str(site / "report.html"))
    assert got.endswith("report.html") and got.startswith(str(here / "pages"))
    assert (Path(got).parent / "style.css").read_text() == "h1{}"
    assert terminals.page("wulver", str(site / "report.html")) == got  # fresh each time, same place


def test_code_page_that_is_gone_says_so(home):
    with pytest.raises(pages.PageError, match="gone.html"):
        terminals.page("wulver", str(home / "gone.html"), local_dir=str(home / "here"))


def _same_second(monkeypatch, module):
    monkeypatch.setattr(module.time, "strftime", lambda fmt, *a: {"%m%d": "1219", "%m%d-%H%M%S": "1219-141500"}.get(
        fmt, "141500"))


@pytest.mark.xfail(strict=True, reason="VA-ts1: a new terminal is named by the second it started "
                   "(hpchub-term-%m%d-%H%M%S) and tmux's create-or-attach then attaches the second click to the "
                   "first one's shell")
def test_two_new_terminals_in_the_same_second_are_two_sessions(monkeypatch):
    """VA-ts1: two new terminals started in one second (two clicks, the laptop and the phone, which share the
    cluster's tmux) are two sessions, each named as a plain terminal."""
    import types
    ssh = types.SimpleNamespace(argv=lambda line, tty=False: [line])
    s = types.SimpleNamespace(ssh=ssh, allocation=None)
    monkeypatch.setattr(terminals, "hub", lambda: types.SimpleNamespace(connected=lambda c: s))
    _same_second(monkeypatch, terminals)
    a = terminals.command("wulver", new={"name": "build"})
    b = terminals.command("wulver", new={"name": "logs"})
    assert a["name"] != b["name"] and all(x["name"].startswith("hpchub-term-1219-") for x in (a, b))


@pytest.mark.xfail(strict=True, reason="Session.job reads any hpchub-<word>-<digits>- name as an agent's job, so a "
                   "plain terminal hpchub-term-1219-141500 'runs in job 1219' and the list says its node was released")
def test_a_plain_terminal_runs_in_no_job():
    """Sibling of VA-ts1: only an agent's or Ask all's tab names its job (as the app's nodeJob.ts AGENT_TAB)."""
    from hpc_hub.terminals import tmux
    assert tmux.Session("hpchub-term-1219-141500").job == ""
    assert tmux.Session("hpchub-term-1219-141500ab12").job == ""
    assert tmux.Session("hpchub-claude-123456-0a1b2c3d").job == "123456"
    assert tmux.Session("hpchub-ask-123456-141500").job == "123456"
