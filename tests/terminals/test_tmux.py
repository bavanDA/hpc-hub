import base64
import os
import shlex
import shutil
import subprocess

import pytest

from hpc_hub.terminals import tmux
from tests.helpers import until

SCREEN = """There are screens on:
\t12345.build\t(10/19/2026 01:02:03 PM)\t(Detached)
\t678.work\t(Attached)
2 Sockets in /run/screen/S-me.
"""


def test_parse():
    row = tmux.SEP.join(["hpchub-claude-42-131802", "1792430282", "1", "thesis paper", "#d97757", "srun", "1", "/h"])
    text = f"login02\nTMUX_OK\n{row}\nSCREEN_LIST\n{SCREEN}"
    got = tmux.parse(text)
    assert got.host == "login02" and got.has_tmux
    t = got.sessions[0]
    assert (t.name, t.title, t.color, t.attached, t.agent, t.command) == (
        "hpchub-claude-42-131802", "thesis paper", "#d97757", 1, "claude", "srun")
    assert [(s.name, s.kind, s.attached) for s in got.sessions[1:]] == [("12345.build", "screen", 0),
                                                                     ("678.work", "screen", 1)]


def test_parse_home():
    first = tmux.SEP.join(["login02", "/home/jdoe", "/mmfs1/home/jdoe"])
    got = tmux.parse(f"{first}\nTMUX_OK\nSCREEN_LIST\n")
    assert (got.host, got.homes, got.has_tmux) == ("login02", ["/home/jdoe", "/mmfs1/home/jdoe"], True)
    assert tmux.parse(tmux.SEP.join(["login02", "/home/jdoe", "/home/jdoe"]) + "\n").homes == ["/home/jdoe"]


def test_parse_escaped_separator():
    """tmux 3.4 prints the field separator as the four characters \\037."""
    row = "\\037".join(["work", "1792430282", "0", "work", "", "bash", "1", "/h"])
    assert [t.name for t in tmux.parse(f"login02\nTMUX_OK\n{row}\n").sessions] == ["work"]


def test_job_nodes():
    row = tmux.SEP.join(["hpchub-codex-1429952-170139", "1", "0", "", "", "srun", "1", "/h"])
    got = tmux.parse(f"login02\nTMUX_OK\n{row}\nSCREEN_LIST\nJOB_LIST\n1429952 n0093\n1429907 n0052\n")
    assert got.sessions[0].job == "1429952" and got.nodes == {"1429952": "n0093", "1429907": "n0052"}
    assert tmux.parse("login02\nTMUX_OK\nSCREEN_LIST\nJOB_LIST\n").nodes == {}
    assert tmux.parse("login02\nTMUX_OK\nSCREEN_LIST\n").nodes is None
    assert tmux.parse(f"login02\nTMUX_OK\nSCREEN_LIST\nJOB_LIST\n{tmux.JOBS_FAILED}\nNODE_LIST\n").nodes is None


def test_a_busy_slurm_is_no_answer_about_your_jobs(tmp_path):
    (tmp_path / "squeue").write_text("#!/bin/sh\necho 'Socket timed out on send/recv operation' >&2\nexit 1\n")
    (tmp_path / "squeue").chmod(0o755)
    out = subprocess.run(["bash", "-c", tmux.LIST], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}).stdout
    assert tmux.parse(out).nodes is None  # so the tabs on nodes are left as they were, not gone
    assert tmux.Session("hpchub-term-170139").job == ""


def test_no_tmux():
    got = tmux.parse("login01\nSCREEN_LIST\nNo Sockets found in /run/screen/S-me.\n")
    assert not got.has_tmux and got.sessions == []


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")
def test_real_tmux(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))

    def sh(line):
        res = subprocess.run(["bash", "-c", line], capture_output=True, text=True)
        assert res.returncode == 0 or "SCREEN_LIST" in res.stdout, res.stderr
        return res.stdout

    sh(tmux.create("hpchub-term-1", "sleep 60", label="My shell", color="#e01b24", cwd=str(tmp_path)))
    sh(tmux.create("hpchub-term-1", "sleep 60", label="ignored"))  # already there: untouched
    got = tmux.parse(sh(tmux.LIST))
    assert got.host and got.homes[0] == os.environ["HOME"]
    s = got.sessions
    assert [(x.name, x.label, x.color, x.path) for x in s] == [("hpchub-term-1", "My shell", "#e01b24",
                                                                 str(tmp_path))]
    sh(tmux.set_label(s[0], "renamed"))
    assert tmux.parse(sh(tmux.LIST)).sessions[0].label == "renamed"
    sh(tmux.kill(s[0]))
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    assert tmux.parse(sh(tmux.LIST)).sessions == []


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")
def test_send_text_pastes_several_lines_as_typed(tmp_path, monkeypatch):

    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))
    got = tmp_path / "got.txt"
    subprocess.run(["bash", "-c", tmux.create("hpchub-agent-1", f"cat > {got}")], check=True)
    text = "In ~/proj/train.py lines 40 to 58:\nwhy is 'lr' \"so\" high? $HOME `x`"
    subprocess.run(["bash", "-c", tmux.send_text("hpchub-agent-1", text)], check=True)
    until(lambda: got.exists() and got.read_text().endswith("\n") and "high?" in got.read_text())
    subprocess.run(["tmux", "kill-server"], capture_output=True)
    assert got.read_text() == text + "\n"
    with pytest.raises(ValueError, match="too much"):
        tmux.send_text("x", "a" * (tmux.SEND_MAX + 1))
    assert "ssh -o BatchMode=yes" in tmux.send_text("x", "hi", node="n0042")


def test_open_line_is_valid_shell():
    line = tmux.open_line("hpchub-claude-1-x", "srun --pty bash -ic 'cd ~ && claude'", "Claude · thesis", "#d97757")
    assert subprocess.run(["bash", "-n", "-c", line]).returncode == 0
    assert "exec tmux attach-session -t =hpchub-claude-1-x" in line


def test_parse_reads_the_remote_tag():
    row = tmux.SEP.join(["hpchub-claude-1-2", "1", "0", "", "", "srun", "1", "/h", "https://claude.ai/code/x"])
    assert tmux.parse(f"login02\nTMUX_OK\n{row}\n").sessions[0].remote == "https://claude.ai/code/x"


def test_sessions_on_compute_nodes():
    row = tmux.SEP.join(["hpchub-claude-1440996-1530", "1", "0", "Claude · thesis", "#d97757", "bash", "1", "/h"])
    old = tmux.SEP.join(["hpchub-claude-1431766-0900", "1", "0", "", "", "srun", "1", "/h"])
    got = tmux.parse(f"login02\nTMUX_OK\n{old}\nSCREEN_LIST\nJOB_LIST\n1440996 n0076\n"
                     f"NODE_LIST\n{tmux.NODE_MARK}n0076\n{row}\n{tmux.NODE_MARK}n0080\n")
    where = {t.name: t.node for t in got.sessions}
    assert where == {"hpchub-claude-1440996-1530": "n0076", "hpchub-claude-1431766-0900": ""}
    assert got.nodes == {"1440996": "n0076"}
    t = next(t for t in got.sessions if t.node)
    for line in (tmux.attach(t), tmux.kill(t), tmux.set_label(t, "x")):
        assert "n0076" in line and subprocess.run(["bash", "-n", "-c", line]).returncode == 0
    stop = tmux.kill(next(t for t in got.sessions if not t.node))
    assert not stop.startswith("ssh") and "set -- hpchub-claude-1431766-0900;" in stop
    assert "NODE_LIST" in tmux.LIST and subprocess.run(["bash", "-n", "-c", tmux.LIST]).returncode == 0


def test_attach_says_when_the_terminal_is_gone():
    line = tmux.attach(tmux.Session("hpchub-term-1", "tmux"))
    assert "tmux has-session -t =hpchub-term-1" in line and "has ended" in line


def test_only_our_jobs_nodes_are_looked_at(tmp_path):
    (tmp_path / "squeue").write_text('#!/bin/sh\necho "hpc-hub-claude n0006"\necho "my-experiment n0031"\n')
    (tmp_path / "scontrol").write_text('#!/bin/sh\necho "$3"\n')
    for stub in ("squeue", "scontrol"):
        (tmp_path / stub).chmod(0o755)
    out = subprocess.run(["bash", "-c", tmux.LIST], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}).stdout
    assert out.partition("NODE_LIST\n")[2].split() == ["n0006"]


def _row(name):
    return tmux.SEP.join([name, "1", "0", "", "", "bash", "1", "/h"])


class NodeSsh:
    def __init__(self, nodes, kept=True):
        self.nodes, self.kept, self.ran = nodes, kept, []

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        if command == tmux.LIST:
            return subprocess.CompletedProcess(command, 0, f"login1\nTMUX_OK\nNODE_LIST\n{self.nodes}", "")
        mark = f"{tmux.READ_MARK}\n" if tmux.READ_MARK in command else ""
        return subprocess.CompletedProcess(command, 0, _row("by-hop") + "\n" + mark, "")
    on_login = run

    def run_on_host(self, node, command, timeout=15):
        if not self.kept:
            return None
        return subprocess.CompletedProcess(command, 0, f"{_row(f'on-{node}')}\n{tmux.READ_MARK}\n", "")


def test_sessions_come_from_the_shell_kept_on_the_node():
    got = tmux.list_sessions(NodeSsh("n0006\n")).sessions
    assert [(t.name, t.node) for t in got] == [("on-n0006", "n0006")]


def test_the_node_in_use_is_looked_at_too():
    got = tmux.list_sessions(NodeSsh("n0006\n"), "n0031").sessions
    assert {t.node for t in got} == {"n0006", "n0031"}
    assert len(tmux.list_sessions(NodeSsh("n0006\n"), "n0006").sessions) == 1


def test_a_listing_says_which_places_answered():
    row = _row("work")
    got = tmux.parse(f"login02\nTMUX_OK\nNODE_LIST\n{tmux.NODE_MARK}n0006\n{row}\n{tmux.READ_MARK}\n"
                     f"{tmux.NODE_MARK}n0007\n")
    assert got.read == ["", "n0006"]  # n0007 printed nothing, not even the mark: not reached
    assert tmux.parse("").read == []  # the login node gave nothing either
    # a node reached with no sessions on it is read: none there
    assert tmux.parse(f"login02\nNODE_LIST\n{tmux.NODE_MARK}n0006\n{tmux.READ_MARK}\n").read == ["", "n0006"]


def test_the_mark_comes_only_from_the_node():
    """Printed after tmux on the node, by the same command: with no tmux server (or no tmux) still printed."""
    line = tmux.on("n0006", f"{tmux._LS}; echo {tmux.READ_MARK}")
    assert line.startswith(tmux.NODE_SSH) and shlex.split(line)[-1].endswith(f"echo {tmux.READ_MARK}")
    bash = shutil.which("bash")
    if not bash or os.name == "nt":
        pytest.skip("needs a POSIX shell")
    out = subprocess.run([bash, "-c", f"{tmux._LS}; echo {tmux.READ_MARK}"], capture_output=True, text=True,
                         env={"PATH": "/nonexistent"}).stdout  # no tmux at all
    assert out.splitlines()[-1] == tmux.READ_MARK


def test_the_listing_asks_tmux_for_utf8_output():
    """The shells HPC Hub keeps on the cluster have no locale when ssh sends no LANG (as from Windows). Then tmux
    3.2a prints "_" for the separator in what it lists and 3.4 the text \037, and no line reads as a session: on
    Wulver, a node's chats were all marked ended a minute after they started (2026-12-09). -u asks tmux for UTF-8
    output whatever the environment says, and the byte comes through."""
    assert tmux._LS.startswith("tmux -u list-sessions -F ")
    assert tmux.LIST.count("tmux -u list-sessions") == 1


def test_a_node_that_does_not_answer_is_not_read():
    class Silent(NodeSsh):
        def run(self, command, timeout=60, fast=None):
            if command == tmux.LIST:
                return super().run(command)
            return subprocess.CompletedProcess(command, 255, "", "timed out")
        on_login = run
    got = tmux.list_sessions(Silent("n0006\n", kept=False), "", "n0007")
    assert got.read == [""] and got.sessions == []
    assert tmux.list_sessions(NodeSsh("n0006\n"), "", "n0007").read == ["", "n0006", "n0007"]


def test_a_node_that_times_out_is_not_read_and_the_list_still_comes():
    """A busy node took over 20 s to list its sessions: the timeout came out of the listing, so the whole sidebar
    showed "Command 'ssh ... tmux -u list-sessions ...' timed out after 20 seconds" (2026-12-21 report). That node
    is left out of Listing.read instead, so its tabs are kept, and the other places still list."""
    class Slow(NodeSsh):
        def run(self, command, timeout=60, fast=None):
            if command != tmux.LIST and "n0042" in command:
                raise subprocess.TimeoutExpired(command, timeout)
            return super().run(command, timeout, fast)
        on_login = run

    got = tmux.list_sessions(Slow("n0042\nn0043\n", kept=False))
    assert got.read == ["", "n0043"]
    assert [(t.name, t.node) for t in got.sessions] == [("by-hop", "n0043")]


def test_without_a_kept_shell_it_hops_with_ssh():
    ssh = NodeSsh("n0006\n", kept=False)
    assert [(t.name, t.node) for t in tmux.list_sessions(ssh).sessions] == [("by-hop", "n0006")]
    assert any("n0006" in c and "tmux -u list-sessions" in c for c in ssh.ran[1:])


def test_nodes_are_read_at_the_same_time_and_listed_in_order():
    """Each node is one more trip to the cluster: read together, a listing with several job nodes takes about as
    long as one with a single node. At most NODE_READS at once, so the login node's shell keeps a slot free."""
    import threading
    import time

    class Slow(NodeSsh):
        def __init__(self, nodes):
            super().__init__(nodes)
            self.now = self.most = 0
            self.lock = threading.Condition()

        def run_on_host(self, node, command, timeout=15):
            with self.lock:
                self.now += 1
                self.most = max(self.most, self.now)
                self.lock.notify_all()
                self.lock.wait_for(lambda: self.most >= tmux.NODE_READS, 20)  # one after another it never is
            time.sleep(0.05)  # one more than that would be seen
            with self.lock:
                self.now -= 1
            return super().run_on_host(node, command, timeout)

    ssh = Slow("n0044\nn0042\nn0043\nn0045\nn0046\nn0047\n")
    got = tmux.list_sessions(ssh)
    assert [s.node for s in got.sessions] == ["n0042", "n0043", "n0044", "n0045", "n0046", "n0047"]
    assert got.read == ["", "n0042", "n0043", "n0044", "n0045", "n0046", "n0047"]
    assert ssh.most == tmux.NODE_READS


def test_the_wheel_scrolls_in_the_apps_sessions():
    for line in (tmux.attach(tmux.Session("hpchub-claude-1-x", "tmux")),
                 tmux.open_line("hpchub-claude-1-x", "claude", "Claude")):
        assert "set-option -t =hpchub-claude-1-x: mouse on" in line
        assert "set-option -w -t =hpchub-claude-1-x: scroll-on-clear off" in line
        assert subprocess.run(["bash", "-n", "-c", line]).returncode == 0


def test_your_own_sessions_keep_your_mouse_setting():
    assert "mouse on" not in tmux.attach(tmux.Session("build", "tmux"))



class ScreenSsh:
    """Counts how each read reached the node: the kept shell, or an ssh hop from the login node."""
    def __init__(self, kept=True, screen="❯ \n"):
        self.kept, self.screen, self.hops, self.kept_reads = kept, screen, [], []

    def on_login(self, command, timeout=60, fast=None):
        self.hops.append(command)
        return subprocess.CompletedProcess(command, 0, self.screen, "")

    def run_on_host(self, node, command, timeout=15):
        if not self.kept:
            return None
        self.kept_reads.append((node, command))
        return subprocess.CompletedProcess(command, 0, self.screen, "")


def test_a_read_on_a_node_uses_the_shell_kept_there():
    """An ssh hop from the login node for each read took about 0.5 s on Wulver; the kept shell about 15 ms."""
    ssh = ScreenSsh()
    assert tmux.read_on(ssh, "n0042", "tmux ls").stdout == "❯ \n"
    assert ssh.kept_reads == [("n0042", tmux.FIND + "tmux ls")] and ssh.hops == []


def test_a_read_hops_from_the_login_node_when_no_shell_is_kept_there():
    ssh = ScreenSsh(kept=False)
    tmux.read_on(ssh, "n0042", "tmux ls")
    assert ssh.hops == [tmux.on("n0042", tmux.FIND + "tmux ls")]


def test_a_read_on_the_login_node_stays_there():
    ssh = ScreenSsh()
    tmux.read_on(ssh, "", "tmux ls")
    assert ssh.hops == [tmux.FIND + "tmux ls"] and ssh.kept_reads == []


@pytest.mark.parametrize("agent", ["chat_view", "chat_codex", "chat_cursor", "chat_agy"])
def test_each_chat_view_poll_reads_the_screen_through_the_kept_shell(agent):
    import importlib
    module = importlib.import_module(f"hpc_hub.agents.{agent}")
    ssh = ScreenSsh()
    got = module.screen(ssh, "hpchub-claude-1700001-ab12cd34", "n0042")
    assert not got.get("gone") and ssh.hops == []
    assert ssh.kept_reads[0][0] == "n0042" and "capture-pane -p -e" in ssh.kept_reads[0][1]


def test_a_pane_gone_from_the_node_still_reads_as_gone():
    class Gone(ScreenSsh):
        def run_on_host(self, node, command, timeout=15):
            return subprocess.CompletedProcess(command, 1, "", "can't find session")
    from hpc_hub.agents import chat_view
    assert chat_view.screen(Gone(), "hpchub-claude-1700001-ab12cd34", "n0042")["gone"]


class KeysSsh:
    """Keys sent to a node: by the kept shell (answer: what once_on_host gives) or by the hop."""
    def __init__(self, answer):
        self.answer, self.hops, self.kept = answer, [], []

    def once_on_host(self, node, command, timeout=30):
        self.kept.append((node, command))
        return self.answer

    def on_login(self, command, timeout=60, fast=None):
        self.hops.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    def fed(self, command, data, timeout=30):
        self.hops.append((command, data))
        return subprocess.CompletedProcess(command, 0, "", "")


def test_keys_for_a_node_go_through_its_kept_shell():
    line = "tmux send-keys -t 'hpchub-claude-1700001-ab12cd34:' 1"
    ssh = KeysSsh(subprocess.CompletedProcess("", 0, "", ""))
    tmux.run(ssh, tmux.on("n0042", line))
    assert ssh.kept == [("n0042", tmux.FIND + line)] and ssh.hops == []


def test_keys_that_never_reached_the_node_take_the_hop():
    ssh = KeysSsh(None)
    tmux.run(ssh, tmux.on("n0042", "tmux send-keys -t 's:' Enter"))
    assert ssh.hops == [(f"{tmux.NODE_SSH} n0042 bash -s", f"{tmux.FIND}tmux send-keys -t 's:' Enter\n")]


@pytest.mark.parametrize("said, told", [
    ("vim (4711), my agent (4712)", ": vim (4711), my agent (4712). End it"),
    ("a\x1b[31mb\u202ec (7)", ": a[31mbc (7). End it"),
    ("x" * 119 + "yz", ": " + "x" * 119 + "y. End it"),
    ("", " on n0042. End it"), ("\x07", " on n0042. End it")])
def test_what_still_runs_after_stop_is_named_in_plain_letters(said, told):
    ssh = KeysSsh(subprocess.CompletedProcess("", 0, f"{tmux.SAID}{tmux.LEFT} node42 {said}\n", ""))
    with pytest.raises(RuntimeError) as e:
        tmux.stop(ssh, tmux.Session("hpchub-claude-1700001-ab12cd34", node="n0042"))
    assert told in str(e.value) and str(e.value).startswith("The tab is closed, but a program from it is still running")
    assert len(ssh.kept) == 1 and ssh.hops == []


@pytest.mark.parametrize("node", ["n0042", ""])
def test_a_message_never_goes_in_a_command_line_on_the_cluster(node):
    """What you type to an agent goes on stdin, through the hop to a node too: ps shows command lines to every
    user of the login node."""
    text = "Draft the reply to jdoe about grant 7781."
    ssh = KeysSsh(None)
    tmux.run(ssh, tmux.send_text("hpchub-claude-1700001-ab12cd34", text, node))
    secret = base64.b64encode(text.encode()).decode()
    [(command, data)] = ssh.hops
    assert secret not in command and secret in data and command.endswith("bash -s")


def test_keys_that_may_have_been_typed_are_never_typed_again():
    ssh = KeysSsh(subprocess.CompletedProcess("", 255, "", "connection to the node broke"))
    with pytest.raises(RuntimeError, match="broke"):
        tmux.run(ssh, tmux.on("n0042", "tmux send-keys -t 's:' Enter"))
    assert ssh.hops == []


def test_only_plain_node_lines_are_taken_apart():
    assert tmux._on_which(tmux.on("n0042", "tmux ls; echo 'a b'")) == ("n0042", "tmux ls; echo 'a b'")
    assert tmux._on_which("tmux ls") == ("", "tmux ls")
    tty = tmux.on("n0042", "tmux attach", tty=True)
    assert tmux._on_which(tty) == ("", tty)  # a terminal's line, never sent through a kept shell


def test_once_on_host_never_runs_a_command_twice():
    """The kept shell broke after the keys were sent: an error, not None (which would send them again)."""
    from hpc_hub.core import ssh as ssh_mod

    class Broke:
        slots, alive = 16, True

        def __init__(self, sent):
            self.sent = sent

        def run(self, command, timeout):
            raise ssh_mod.FastShellError("shell closed", sent=self.sent)

    m = ssh_mod.SshMaster.__new__(ssh_mod.SshMaster)
    m.slurm_path, m.log = "", (lines := []).append
    for sent, want in ((True, 255), (False, None)):
        m._shell_on = lambda node, s=sent: Broke(s)
        got = m.once_on_host("n0042", "tmux send-keys -t s: Enter")
        assert (got.returncode if got else None) == want
    m._shell_on = lambda node: None
    assert m.once_on_host("n0042", "x") is None
    assert lines == ["ssh: the shell on n0042 broke before the command was sent (shell closed): running it another way"]
