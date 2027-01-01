"""Add a server (api/methods/servers.py): keys, Check, putting the key there, add and remove, and what a server
without Slurm leaves out everywhere else. Made-up names only; nothing reaches a real host, ~/.ssh or the keyring."""

import os
import shutil
import subprocess
import sys

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.hub import Hub, session_json
from hpc_hub.api.methods import app as app_methods
from hpc_hub.api.methods import (
    cluster_settings,
    clusters,
    jobs,
    logins,
    multirun,
    pairing,
    report,
    servers,
    setup,
    tools,
    usage,
)
from hpc_hub.connect.session import ClusterSession
from hpc_hub.connect.state import State
from hpc_hub.core import config, credentials, my_key, ssh_async
from hpc_hub.core.text import t

PROBE_OUT = "@os Ubuntu 24.04.1 LTS\n@cores 32\n@mem 131595532\n@gpu NVIDIA A100-SXM4-80GB\n" \
            "@gpu NVIDIA A100-SXM4-80GB\n@host n0042\n@slurm no\n"


@pytest.fixture
def h(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "clusters.toml")
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(my_key.Path, "home", lambda: tmp_path / "home")
    events = []
    h = Hub(lambda name, data: events.append((name, data)))
    h.askpass = None
    h.clusters = [c for c in config.default_clusters() if c.id == "wulver"]
    h.sessions = {c.id: ClusterSession(c, None, h) for c in h.clusters}
    h.events = events
    monkeypatch.setattr(hub_mod, "_hub", h)
    return h


@pytest.fixture
def key(h):
    return my_key.create(servers.NEW_KEY)


def _add(key, name="Lab server", host="lab.example.edu", port=22, slurm=False):
    return servers.add(name, host, port, "jdoe", key.path,
                       {"os": "Ubuntu 24.04.1 LTS", "cores": 32, "mem_gb": 125, "gpus": ["A100", "A100"],
                        "hostname": "n0042"}, slurm)


# -- keys -----------------------------------------------------------------------------------------------------------

def test_keys_lists_only_the_keys_with_a_pub_file(h, tmp_path):
    d = tmp_path / "home" / ".ssh"
    assert servers.keys() == {"default": None, "keys": [], "new_name": "hpchub_ed25519", "new_exists": False}
    d.mkdir()
    (d / "id_ed25519").write_text("private")
    (d / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3 jdoe@laptop\n")
    (d / "work_rsa").write_text("private")  # no .pub: not listed
    (d / "known_hosts").write_text("lab.example.edu ssh-ed25519 AAAAC3\n")
    got = servers.keys()
    assert got["default"]["file"] == "id_ed25519" and got["default"]["public"] == "ssh-ed25519 AAAAC3 jdoe@laptop"
    assert got["keys"] == [{"file": "id_ed25519", "path": str(d / "id_ed25519"), "kind": "ed25519"}]


def test_keys_leaves_out_a_pub_that_isnt_one_public_key_line(h, tmp_path):
    d = tmp_path / "home" / ".ssh"
    d.mkdir()
    (d / "id_ed25519").write_text("private")
    (d / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3 jdoe@laptop\nsomething else\n")
    assert servers.keys()["default"] is None and servers.keys()["keys"] == []  # Join a server: its no-key state
    (d / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3 jdoe@laptop <b>\n")
    assert servers.keys()["default"]["public"] == "ssh-ed25519 AAAAC3"  # only the checked line


def test_make_key_makes_it_once_and_never_overwrites(h, tmp_path):
    made = servers.make_key()
    assert made["file"] == "hpchub_ed25519" and servers.keys()["new_exists"]
    private = (tmp_path / "home" / ".ssh" / "hpchub_ed25519").read_bytes()
    assert servers.make_key() == made
    assert (tmp_path / "home" / ".ssh" / "hpchub_ed25519").read_bytes() == private


def test_use_key_takes_a_real_key_only(h, tmp_path, key):
    assert servers.use_key(key.path)["public"] == key.public
    assert servers.use_key(key.path + ".pub")["path"] == key.path  # its .pub picked: the private one next to it
    junk = tmp_path / "notes.txt"
    junk.write_text("not a key")
    with pytest.raises(ValueError, match="isn't an SSH private key"):
        servers.use_key(str(junk))
    with pytest.raises(ValueError, match="Pick an SSH key"):
        servers.use_key("")


# -- check ----------------------------------------------------------------------------------------------------------

def _ssh_answers(monkeypatch, code, stdout="", stderr=""):
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    monkeypatch.setattr(my_key.subprocess, "run", run)
    return ran


def test_check_signs_in_with_the_key_only_and_reads_the_machine(h, key, monkeypatch):
    ran = _ssh_answers(monkeypatch, 0, "Welcome!\n" + PROBE_OUT)
    got = servers.check("jdoe@lab.example.edu", 2222, "jdoe", key.path)
    assert got["ok"] and got["kind"] == "ok" and got["reason"] == "ok" and got["text"] == "Signed in with your SSH key."
    assert got["machine"] == {"os": "Ubuntu 24.04.1 LTS", "cores": 32, "mem_gb": 125,
                              "gpus": ["A100-SXM4-80GB", "A100-SXM4-80GB"], "hostname": "n0042"}
    assert got["slurm"] is False
    argv = ran[0]
    assert "BatchMode=yes" in argv and "PreferredAuthentications=publickey" in argv and "IdentitiesOnly=yes" in argv
    assert argv[argv.index("-p") + 1] == "2222" and argv[argv.index("-l") + 1] == "jdoe"
    assert argv[argv.index("--") + 1] == "lab.example.edu"
    assert not any("password" in a.lower() for a in argv)


def test_check_says_when_the_key_isnt_there_yet(h, key, monkeypatch):
    _ssh_answers(monkeypatch, 255, stderr="debug1: Offering public key\njdoe@lab.example.edu: Permission denied "
                                          "(publickey,password).\n")
    got = servers.check("lab.example.edu", 22, "jdoe", key.path)
    assert (got["ok"], got["kind"], got["reason"]) == (False, "wait", "not_yet")
    assert "machine" not in got and "slurm" not in got and "press add server again" in got["text"].lower()


def test_check_without_an_answer_from_the_probe_is_not_ok(h, key, monkeypatch):
    _ssh_answers(monkeypatch, 0, "")
    got = servers.check("lab.example.edu", 22, "jdoe", key.path)
    assert not got["ok"] and got["reason"] == "no_answer" and got["kind"] == "error"


def test_check_unreachable(h, key, monkeypatch):
    _ssh_answers(monkeypatch, 255, stderr="ssh: connect to host lab.example.edu port 22: Connection refused\n")
    got = servers.check("lab.example.edu", 22, "jdoe", key.path)
    assert got["reason"] == "unreachable"
    assert got["text"] == t("backend.servers.check.unreachable", host="lab.example.edu")


def test_check_without_an_ssh_program_goes_through_asyncssh(h, key, monkeypatch):
    def no_ssh(*a, **k):
        raise FileNotFoundError("ssh")
    monkeypatch.setattr(my_key.subprocess, "run", no_ssh)
    seen = {}

    def asyncssh(k, user, cfg, command=""):
        seen.update(user=user, host=cfg.host, port=cfg.port, server=cfg.is_server, key=cfg.ssh_key, command=command)
        return my_key.Result("ok", cfg.who, output=PROBE_OUT.replace("@slurm no", "@slurm yes"), code=0)
    monkeypatch.setattr(my_key, "test_asyncssh", asyncssh)
    got = servers.check("lab.example.edu", 2222, "jdoe", key.path)
    assert got["ok"] and got["slurm"] is True
    assert seen["server"] and (seen["host"], seen["port"], seen["key"]) == ("lab.example.edu", 2222, key.path)
    assert seen["command"].startswith("sh -c ")


@pytest.mark.parametrize("host, port, user", [
    ("-oProxyCommand=x", 22, "jdoe"), ("lab example", 22, "jdoe"), ("", 22, "jdoe"), ("lab.example.edu", 0, "jdoe"),
    ("lab.example.edu", 70000, "jdoe"), ("lab.example.edu", "x", "jdoe"), ("lab.example.edu", 22, "-l root"),
    ("lab.example.edu", 22, ""), ("lab.example.edu;id", 22, "jdoe")])
def test_bad_addresses_ports_and_users_are_refused_before_ssh(h, key, monkeypatch, host, port, user):
    monkeypatch.setattr(my_key.subprocess, "run", lambda *a, **k: pytest.fail("ssh ran"))
    with pytest.raises(ValueError):
        servers.check(host, port, user, key.path)


# -- putting the key there ------------------------------------------------------------------------------------------

def test_copy_key_terminal_asks_for_the_password_in_the_terminal_only(h, key):
    got = servers.copy_key_terminal("lab.example.edu", 2222, "jdoe", key.path)
    argv = got["argv"]
    assert got["title"] == t("backend.servers.putKey.title", host="lab.example.edu")
    assert argv[0] == "ssh" and "PubkeyAuthentication=no" in argv and "ControlPath=none" in argv
    assert argv[argv.index("-p") + 1] == "2222" and argv[argv.index("-l") + 1] == "jdoe"
    assert argv[argv.index("--") + 1] == "lab.example.edu"
    remote = argv[-1]
    assert remote.startswith("sh -c ")
    body = " ".join(key.public.split()[:2])
    assert body in remote and "authorized_keys" in remote and "chmod 700" in remote and "chmod 600" in remote
    assert ("pty-argv", {"argv": argv}) in h.events  # the window may start it (pty.rs starts only those)
    assert not any("pass" in a.lower() and "=" in a and "Authentication" not in a for a in argv)
    assert "SSH_ASKPASS" not in " ".join(argv) and "sshpass" not in " ".join(argv)


@pytest.mark.skipif(not __import__("shutil").which("sh"), reason="runs the script in sh")
def test_the_put_key_script_adds_the_key_once(tmp_path):
    home = tmp_path / "server-home"
    home.mkdir()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "authorized_keys").write_text("ssh-rsa AAAAB3 jdoe@old")  # no newline at its end
    line = "ssh-ed25519 AAAAC3NzaExample jdoe@laptop (HPC Hub)"
    script = servers.put_key_script(line, "lab.example.edu")
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    first = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env, timeout=30)
    again = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env, timeout=30)
    assert first.returncode == again.returncode == 0
    assert (home / ".ssh" / "authorized_keys").read_text() == f"ssh-rsa AAAAB3 jdoe@old\n{line}\n"
    assert first.stdout != again.stdout  # added, then there already


def test_a_public_line_that_isnt_a_key_is_refused(h, tmp_path, key):
    (tmp_path / "home" / ".ssh" / "hpchub_ed25519.pub").write_text("ssh-ed25519 AAAA; rm -rf ~ x\n")
    with pytest.raises(ValueError):
        servers.copy_key_terminal("lab.example.edu", 22, "jdoe", key.path)
    (tmp_path / "home" / ".ssh" / "hpchub_ed25519.pub").write_text("ssh-ed25519 AAAAC3 $(id)`id`'\n")
    argv = servers.copy_key_terminal("lab.example.edu", 22, "jdoe", key.path)["argv"]
    assert "$(id)" not in argv[-1] and "ssh-ed25519 AAAAC3" in argv[-1]  # an odd comment is left out


# -- add and remove -------------------------------------------------------------------------------------------------

def test_add_saves_it_and_it_comes_back_after_a_load(h, key):
    got = _add(key)
    assert got["id"] == "srv-lab-server" and got["kind"] == "server" and got["slurm"] is False
    assert got["machine"]["gpus"] == ["A100", "A100"] and got["host"] == "lab.example.edu"
    assert got["vpn"]["enabled"] is False and got["ssh_key"] == key.path
    assert [c.id for c in h.clusters] == ["wulver", "srv-lab-server"] and "srv-lab-server" in h.sessions
    assert credentials.load("srv-lab-server", credentials.SSH) == credentials.Login("jdoe", "")  # never a password
    back = {c.id: c for c in config.load(config.CONFIG_FILE)}["srv-lab-server"]
    assert (back.name, back.host, back.port, back.kind, back.machine.cores) == ("Lab server", "lab.example.edu", 22,
                                                                               "server", 32)
    assert [c["id"] for c in app_methods.clusters()] == ["wulver", "srv-lab-server"]


def test_add_refuses_a_name_or_address_you_have(h, key):
    _add(key)
    with pytest.raises(ValueError, match="Lab server"):
        _add(key, name="lab SERVER", host="other.example.edu")
    with pytest.raises(ValueError, match="Lab server"):
        _add(key, name="Other", host="LAB.example.edu")
    with pytest.raises(ValueError, match="Wulver"):
        _add(key, name="Other", host="wulver.njit.edu")
    with pytest.raises(ValueError):
        _add(key, name="", host="other.example.edu")
    with pytest.raises(ValueError):
        _add(key, name="Other", host="bad host")
    with pytest.raises(ValueError):
        _add(key, name="Other", host="other.example.edu", port=0)
    got = _add(key, name="Lab server 2", host="lab.example.edu", port=2222)  # the same machine on another port
    assert got["id"] == "srv-lab-server-2"


def test_add_joins_the_clusters_you_chose(h, key):
    app = config.AppSettings()
    app.clusters = "wulver"
    config.save_app(app, config.APP_FILE)
    _add(key)
    assert config.load_app(config.APP_FILE).clusters == "wulver,srv-lab-server"


def test_remove_is_refused_while_connected_then_takes_it_away(h, key):
    _add(key)
    app = config.AppSettings()
    app.clusters = "wulver,srv-lab-server"
    config.save_app(app, config.APP_FILE)
    h.sessions["srv-lab-server"].state = State.CONNECTED
    with pytest.raises(RuntimeError, match="Disconnect Lab server"):
        servers.remove("srv-lab-server")
    assert "srv-lab-server" in h.sessions
    h.sessions["srv-lab-server"].state = State.DISCONNECTED
    assert servers.remove("srv-lab-server") == {"removed": True}
    assert [c.id for c in h.clusters] == ["wulver"] and "srv-lab-server" not in h.sessions
    assert "srv-lab-server" not in [c.id for c in config.load(config.CONFIG_FILE)]
    assert credentials.load("srv-lab-server", credentials.SSH) is None
    assert config.load_app(config.APP_FILE).clusters == "wulver"
    with pytest.raises(ValueError, match="built-in cluster"):
        servers.remove("wulver")


def test_a_hub_started_later_shows_the_server(h, key):
    _add(key)
    shown = config.chosen(config.load(config.CONFIG_FILE), config.load_app(config.APP_FILE))
    assert [c.id for c in shown] == ["wulver", "yale", "sdsc", "delta", "srv-lab-server"]  # nothing chosen: all


# -- a server without Slurm elsewhere -------------------------------------------------------------------------------

def test_session_json_says_whether_it_runs_slurm(h, key):
    _add(key)
    assert session_json(h.sessions["srv-lab-server"])["slurm"] is False
    assert session_json(h.sessions["wulver"])["slurm"] is True
    h.sessions["srv-lab-server"].cfg.slurm = True
    assert session_json(h.sessions["srv-lab-server"])["slurm"] is True


def test_slurm_pages_say_the_server_has_no_slurm(h, key):
    _add(key)
    for call in (lambda: jobs.list_jobs("srv-lab-server"), lambda: usage.accounts(cluster="srv-lab-server"),
                 lambda: clusters.request_node("srv-lab-server"), lambda: clusters.waiting_node("srv-lab-server"),
                 lambda: clusters.cancel_waiting("srv-lab-server", "42")):
        with pytest.raises(RuntimeError, match="Lab server doesn't have Slurm"):
            call()
    with pytest.raises(RuntimeError, match="Connect to Wulver"):  # a cluster goes on to its own words
        jobs.list_jobs("wulver")


def test_a_server_signs_in_with_the_user_name_as_typed_and_checked(h, key, monkeypatch):
    """Not shortened like a campus email ("JDoe@lab.example.edu" at a host in lab.example.edu): Check used it whole."""
    from hpc_hub.api.methods import logins
    from hpc_hub.core import credentials
    _add(key)
    cfg = h.sessions["srv-lab-server"].cfg
    cfg.host = "hpc.lab.example.edu"
    monkeypatch.setattr(credentials, "load", lambda cid, kind: credentials.Login("JDoe@lab.example.edu", "")
                        if kind == credentials.SSH else None)
    ssh, vpn = logins.for_connect(cfg)
    assert ssh.username == "JDoe@lab.example.edu" and vpn is None
    assert credentials.cluster_username(cfg.host, "JDoe@lab.example.edu") == "jdoe"  # what a cluster gets


def test_a_server_is_never_asked_for_a_password(h, key, monkeypatch):
    _add(key)
    monkeypatch.setattr(h, "question", lambda *a, **k: pytest.fail("asked"))
    cfg = h.sessions["srv-lab-server"].cfg
    assert logins.password_for(cfg, credentials.SSH, "jdoe") == ""
    assert h.password(h.sessions["srv-lab-server"], credentials.SSH, "jdoe") == ""
    ssh, vpn = logins.for_connect(cfg)
    assert ssh == credentials.Login("jdoe", "") and vpn is None


def test_agents_run_on_the_server_itself(h, key):
    _add(key)
    s = h.sessions["srv-lab-server"]
    node = tools._node(s, None, "hpc-hub-claude")
    assert (node.job_id, node.node) == ("host", "")
    got = []
    s.ensure_node(got.append)
    assert got == [None]  # not connected: the allocation as it is
    s.state = State.CONNECTED
    s.ensure_node(got.append)
    s.extra_node("hpc-hub-codex", lambda a, err: got.append((a, err)))
    assert (got[1].job_id, got[1].node) == ("host", "") and got[2][0].node == "" and got[2][1] == ""


def test_turbo_leaves_out_a_server_without_slurm(h, key):
    _add(key)
    _add(key, name="Slurm box", host="hpc.example.edu", slurm=True)
    for s in h.sessions.values():
        s.state, s._ssh = State.CONNECTED, object()
    assert set(multirun._up()) == {"wulver", "srv-slurm-box"}


def test_reports_hide_a_servers_address_and_names(h, key, monkeypatch):
    _add(key)
    monkeypatch.setattr(report, "_known", None)
    known = report.known()
    assert {"lab.example.edu", "n0042", "Lab server", "srv-lab-server"} <= known.hosts
    from hpc_hub.core import scrub
    said = scrub.scrub("ssh jdoe@lab.example.edu: n0042 (Lab server) srv-lab-server", known)
    assert "lab.example.edu" not in said and "n0042" not in said and "Lab server" not in said


def test_setup_offers_and_takes_the_servers(h, key):
    _add(key)
    choices = setup.status()["choices"]
    assert [c["kind"] for c in choices][-1] == "server" and choices[-1]["id"] == "srv-lab-server"
    assert {c["kind"] for c in choices[:-1]} == {"cluster"}
    setup.choose(["srv-lab-server", "wulver"])
    assert [c.id for c in h.clusters] == ["srv-lab-server", "wulver"]


def test_a_servers_settings_change_its_name_never_a_vpn(h, key):
    _add(key)
    _add(key, name="Other", host="other.example.edu")
    got = cluster_settings.save("srv-lab-server", {"name": "GPU box", "port": 2222})
    assert (got["name"], got["port"]) == ("GPU box", 2222)
    for bad in ({"vpn": {"enabled": True}}, {"second_factor": "code"}, {"duo_answer": "phone"}, {"name": ""}):
        with pytest.raises(ValueError):
            cluster_settings.save("srv-lab-server", bad)
    with pytest.raises(ValueError, match="Other"):
        cluster_settings.save("srv-lab-server", {"name": "other"})
    with pytest.raises(ValueError):
        cluster_settings.save("wulver", {"name": "Mine"})  # a cluster's name isn't yours to change


def test_the_phone_skips_a_server(h, key, monkeypatch):
    _add(key)
    with pytest.raises(Exception, match="phone"):
        pairing.make("ABCDE-FGHJK", ["srv-lab-server"])


def test_an_agents_tab_on_the_server_itself_is_still_found_by_its_chat_view():
    from hpc_hub.agents import chat_agy, chat_cursor, chat_view
    from hpc_hub.terminals import tmux, workspace
    for mod, agent in ((chat_view, "claude"), (chat_agy, "agy"), (chat_cursor, "cursor")):
        assert mod.TAG.match(f"hpchub-{agent}-host-abcd1234").group(1) == "abcd1234"
        assert mod.TAG.match(f"hpchub-{agent}-42-abcd1234").group(1) == "abcd1234"
    assert workspace._CHAT.match("hpchub-claude-host-abcd1234")
    assert tmux.Session("hpchub-claude-host-abcd1234").job == ""  # no Slurm job behind it


def test_a_server_added_after_skip_is_the_one_shown_and_removing_it_leaves_none(h, key):
    setup.skip()  # the first start's Skip, then My cluster isn't here opens Add a server
    assert h.clusters == [] and h.sessions == {}
    _add(key)
    assert [c.id for c in h.clusters] == ["srv-lab-server"]
    assert config.load_app(config.APP_FILE).clusters == "srv-lab-server"
    assert [c.id for c in config.chosen(config.load(config.CONFIG_FILE), config.load_app(config.APP_FILE))] \
        == ["srv-lab-server"]
    servers.remove("srv-lab-server")
    assert h.clusters == [] and config.load_app(config.APP_FILE).clusters == config.NO_CLUSTERS
    assert config.chosen(config.load(config.CONFIG_FILE), config.load_app(config.APP_FILE)) == []


# -- addresses and user names ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, kept", [
    ("lab_gpu", "lab_gpu"), ("lab.example.edu.", "lab.example.edu."), ("192.0.2.7", "192.0.2.7"), ("::1", "::1"),
    ("[2001:DB8:0:0::7]", "2001:db8::7"), ("fe80::1%eth0", "fe80::1%eth0"), ("jdoe@2001:db8::7", "2001:db8::7")])
def test_addresses_ssh_takes_are_taken(typed, kept):
    assert servers._address(typed, 22, "jdoe")[0] == kept


@pytest.mark.parametrize("user", ["CAMPUS\\jdoe", "jdoe+lab", "jdoe@example.edu", "j.doe_1-x"])
def test_user_names_ssh_takes_are_taken(user):
    assert servers._address("lab", 22, user)[2] == user


BAD = ["-oProxyCommand=id", "-", "a b", "a;id", "a$(id)", "a`id`", "a|b", "a&b", "a>b", "a'b", 'a"b', "a*", "a?", "~a",
       "a\\", "\\a", "a\\\\b", "a\\b\\c", "a\nb", "a\0b", "#a", "a!b", "{a}", "a/b", "a,b", "a=b", "é"]


@pytest.mark.parametrize("bad", BAD)
def test_nothing_a_shell_or_ssh_reads_gets_in(bad):
    with pytest.raises(ValueError):
        servers._address("lab", 22, bad)
    with pytest.raises(ValueError):
        servers._address(bad, 22, "jdoe")


@pytest.mark.parametrize("bad", ["a..b", ".a", "a-", "a.-b", "%h", "::1;id", "::1%a b", "::1%$(id)", "::1%-o", "[::1",
                                 "::1]", "1:2", "lab:22", ":", "[lab]", "a+b", "x" * 254])
def test_addresses_that_are_none_are_refused(bad):
    if bad == "::1%-o":  # a zone never starts the address, so it is no option
        assert servers._address(bad, 22, "jdoe")[0] == bad
        return
    with pytest.raises(ValueError):
        servers._address(bad, 22, "jdoe")


CARD = "lo0" if sys.platform == "darwin" else "eth0"  # macOS leaves out a network card it doesn't have


@pytest.mark.parametrize("host", ["lab_gpu", "2001:db8::7", f"fe80::1%{CARD}", "lab."])
@pytest.mark.parametrize("user", ["CAMPUS\\jdoe", "jdoe+lab"])
def test_openssh_reads_them_as_the_host_and_the_user(host, user, key):
    """OpenSSH's own reading (ssh -G connects nowhere): what was typed is the host and the user, nothing else. A name
    with a backslash is read so by some versions and refused by others (my_key.ssh_takes)."""
    if not shutil.which("ssh"):
        pytest.skip("no ssh here")
    argv = my_key.test_argv(key, user, *servers._address(host, 22, user)[:2])
    said = subprocess.run(["ssh", "-G", "-F", "none", *argv[1:-1]], capture_output=True, text=True, timeout=20)
    assert my_key.ssh_takes(user, host) is (said.returncode == 0), said.stderr
    if "\\" in user and said.returncode:
        assert "invalid characters" in said.stderr and not said.stdout
        return
    got = dict(x.split(" ", 1) for x in said.stdout.splitlines() if " " in x)
    assert (got["user"], got["hostname"]) == (user, host), said.stderr
    assert got.get("proxycommand", "none") == "none"


@pytest.mark.skipif(sys.platform == "win32", reason="OpenSSH with a known_hosts file of the test's")
@pytest.mark.parametrize("ours", [False, True], ids=["another key", "the cluster's key"])
def test_check_and_put_key_know_the_supported_clusters_keys(sshd, key, tmp_path, monkeypatch, ours):
    """A supported cluster's address added as a server: OpenSSH takes only the key HPC Hub came with, as Connect does,
    and never writes another one down, which Connect would then trust."""
    import asyncssh

    from hpc_hub.clusters import host_keys
    if not shutil.which("ssh"):
        pytest.skip("no ssh here")
    shipped = sshd.key if ours else asyncssh.generate_private_key("ssh-ed25519")
    line = shipped.export_public_key().decode().strip()
    monkeypatch.setattr(host_keys, "KNOWN", f"[127.0.0.1]:{sshd.port} {line}\n")
    sshd.takes_keys = True
    written = tmp_path / "written"
    asked = {"check": my_key.test_argv(key, "jdoe", "127.0.0.1", sshd.port),
             "put key": servers.copy_key_argv("127.0.0.1", sshd.port, "jdoe", key.public)}
    for name, argv in asked.items():  # -F none and the file: never your own ~/.ssh
        p = subprocess.run([argv[0], "-F", "none", "-o", f"UserKnownHostsFile={written}", "-o", "BatchMode=yes",
                            *argv[1:]], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        assert ("Host key verification failed" in p.stderr) is not ours, (name, p.stderr)
        assert not written.exists() or not written.read_text(), name
        if name == "check":
            assert my_key.verdict(p.stderr, p.returncode, "Lab").reason == ("ok" if ours else "host_key")


@pytest.mark.skipif(sys.platform == "win32", reason="an ssh of the test's own, first on the PATH")
@pytest.mark.parametrize("shipped, yours, reason", [
    ("the server's", "none", "ok"), ("another", "none", "host_key"),
    ("another", "the server's", "ok"),  # a key you took yourself counts, as when it connects
    ("another", "", "host_key"),
])
def test_an_ssh_config_with_known_hosts_files_none(sshd, key, tmp_path, monkeypatch, shipped, yours, reason):
    """GlobalKnownHostsFile none in your ssh config, read by the real ssh -G: ssh takes "none" only alone, so it is
    never named beside the keys HPC Hub came with. Those count, and so does your own file unless it is none too."""
    import asyncssh

    from hpc_hub.clusters import host_keys
    from hpc_hub.core import ssh, ssh_async
    real = shutil.which("ssh")
    if not real:
        pytest.skip("no ssh here")

    def line(k) -> str:
        return f"[127.0.0.1]:{sshd.port} {k.export_public_key().decode().strip()}\n"
    ours, other = line(sshd.key), line(asyncssh.generate_private_key("ssh-ed25519"))
    monkeypatch.setattr(host_keys, "KNOWN", ours if shipped == "the server's" else other)
    sshd.takes_keys = True
    own = tmp_path / "own_known_hosts"
    own.write_text(ours if yours == "the server's" else "")
    conf = tmp_path / "ssh_config"
    conf.write_text("Host *\n  GlobalKnownHostsFile none\n"
                    f"  UserKnownHostsFile {'none' if yours == 'none' else own}\n")
    wrapper = tmp_path / "bin" / "ssh"  # your ~/.ssh/config, without touching the real one
    wrapper.parent.mkdir()
    wrapper.write_text(f"#!/bin/sh\nexec '{real}' -F '{conf}' \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(ssh, "_known_files", ssh._ssh_g_known)
    ssh_async.KNOWN_HOSTS.write_text("")

    result = my_key.test(key, "jdoe", "127.0.0.1", sshd.port, "Lab")
    assert result.reason == reason, result
    cfg = config.ClusterConfig(id="t", name="Lab", host="127.0.0.1", port=sshd.port)
    for argv in (servers.copy_key_argv("127.0.0.1", sshd.port, "jdoe", key.public),
                 ssh.SshMaster(cfg, "jdoe", {}, print).argv("true")):  # Put key, and Connect through OpenSSH
        said = subprocess.run([argv[0], "-G", *argv[1:]], capture_output=True, text=True, timeout=20)
        assert said.returncode == 0, said.stderr
        files = next(x for x in said.stdout.splitlines() if x.startswith("globalknownhostsfile "))
        assert "known_hosts.hpc-hub" in files and "none" not in files.split(), files
    assert own.read_text() == (ours if yours == "the server's" else "")


def _ssh_that(monkeypatch, tmp_path, refuses: bool) -> None:
    """An ssh first on the PATH that takes a backslash in a user name, or refuses it as OpenSSH's newer versions do."""
    ssh = tmp_path / "bin" / "ssh"
    ssh.parent.mkdir()
    refused = "echo 'remote username contains invalid characters' >&2; exit 255"
    ssh.write_text(f"#!/bin/sh\ncase \"$*\" in *\\\\*) {refused if refuses else 'exit 0'};; esac\nexit 0\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ssh.parent}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in ssh is a shell script")
def test_check_signs_in_with_a_backslash_where_ssh_refuses_one(h, sshd, key, monkeypatch, tmp_path):
    """OpenSSH on Ubuntu 24.04 and Fedora 45 refuses CAMPUS\\jdoe: such a server couldn't be added there, and Check
    only said the sign-in didn't finish. Connecting never used that ssh."""
    _ssh_that(monkeypatch, tmp_path, refuses=True)
    sshd.takes_keys = True
    monkeypatch.setattr(ssh_async, "OPTIONS", {"agent_path": None, "config": []})  # with the key you picked
    got = servers.check("127.0.0.1", sshd.port, "CAMPUS\\jdoe", key.path)
    assert got["ok"], got
    assert set(sshd.users) == {"CAMPUS\\jdoe"} and got["machine"]["cores"] >= 1


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in ssh is a shell script")
@pytest.mark.parametrize("refuses", [True, False])
def test_putting_the_key_there_says_when_ssh_refuses_the_name(h, key, monkeypatch, tmp_path, refuses):
    _ssh_that(monkeypatch, tmp_path, refuses)
    if refuses:
        with pytest.raises(ValueError, match="with a backslash. Put the key on lab.example.edu yourself"):
            servers.copy_key_terminal("lab.example.edu", 22, "CAMPUS\\jdoe", key.path)
    else:
        assert "CAMPUS\\jdoe" in servers.copy_key_terminal("lab.example.edu", 22, "CAMPUS\\jdoe", key.path)["argv"]
    assert servers.copy_key_terminal("lab.example.edu", 22, "jdoe", key.path)["argv"][0] == "ssh"


def test_a_servers_settings_take_the_same_addresses_and_names(h, key):
    made = _add(key)
    cluster_settings.save(made["id"], {"host": "2001:DB8::7"})
    assert h.session(made["id"]).cfg.host == "2001:db8::7"
    for bad in ("-oProxyCommand=id", "a;b", ""):
        with pytest.raises(ValueError):
            cluster_settings.save(made["id"], {"host": bad})
    with pytest.raises(ValueError, match="can't have"):
        logins.set_login(made["id"], "ssh", "-oProxyCommand=id")


# -- a full disk ------------------------------------------------------------------------------------------------------

def _full(*_a):
    import errno
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_full_disk_leaves_no_half_key_and_the_next_try_works(h, tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(my_key.os, "fsync", _full)
        with pytest.raises(OSError) as e:
            servers.make_key()
        from hpc_hub.core.text import message
        assert message(e.value) == "The disk on this computer is full. Free some space, then try again."
    assert list((tmp_path / "home" / ".ssh").iterdir()) == []
    assert servers.make_key()["file"] == "hpchub_ed25519"


def test_no_public_half_means_no_private_one_either(h, tmp_path, monkeypatch):
    whole = my_key._write_new
    with monkeypatch.context() as m:
        m.setattr(my_key, "_write_new", lambda p, d, mode=0o600: _full() if p.suffix == ".pub" else whole(p, d, mode))
        with pytest.raises(OSError):
            servers.make_key()
    assert list((tmp_path / "home" / ".ssh").iterdir()) == []


@pytest.mark.parametrize("pub", [None, b""])
def test_an_empty_key_file_left_by_a_full_disk_is_no_key(h, tmp_path, pub):
    d = tmp_path / "home" / ".ssh"
    d.mkdir()
    (d / servers.NEW_KEY).write_bytes(b"")
    if pub is not None:
        (d / f"{servers.NEW_KEY}.pub").write_bytes(pub)
    assert not servers.keys()["new_exists"]
    assert servers.make_key()["public"].startswith("ssh-ed25519 ")


@pytest.mark.parametrize("name", ["hpchub_ed25519", "hpchub_ed25519.pub"])
def test_a_file_with_something_in_it_is_never_replaced(h, tmp_path, name):
    d = tmp_path / "home" / ".ssh"
    d.mkdir()
    (d / name).write_bytes(b"mine")
    with pytest.raises(ValueError):
        servers.make_key()
    assert {p.name: p.read_bytes() for p in d.iterdir()} == {name: b"mine"}


def test_a_new_servers_key_is_shown_and_saved_over_the_api(sshd):
    ssh_async.KNOWN_HOSTS.write_text("")
    found = servers.host_key("127.0.0.1", sshd.port)
    assert (found["state"], found["kind"], found["fingerprint"]) == ("new", "ED25519", sshd.key.get_fingerprint())
    with pytest.raises(ValueError):
        servers.trust_key("127.0.0.1", sshd.port, "SHA256:another")
    assert ssh_async.KNOWN_HOSTS.read_text() == ""
    assert servers.trust_key("127.0.0.1", sshd.port, found["fingerprint"]) == {"trusted": True}
    assert servers.host_key("127.0.0.1", sshd.port)["state"] == "known" and sshd.users == []


@pytest.mark.parametrize("answer,trusted", [("yes", True), (None, False)])
def test_connect_asks_with_the_key_in_words_and_as_data(h, monkeypatch, answer, trusted):
    """In words too: the phone and the engine show the question's text."""
    from hpc_hub.core.new_host_key import HostKey
    asked = []
    monkeypatch.setattr(h, "question", lambda kind, data, **_: asked.append((kind, data)) or answer)
    key = HostKey("new", "lab.example.edu", 2222, "ED25519", "SHA256:abc")
    cfg = config.ClusterConfig(id="lab", name="Lab", host="lab.example.edu", port=2222)
    assert h.trust_server(cfg, key) is trusted
    [(kind, data)] = asked
    assert kind == "confirm" and data["cluster"] == "lab" and data["host_key"]["fingerprint"] == "SHA256:abc"
    assert all(x in data["prompt"] for x in ("SHA256:abc", "ED25519", "lab.example.edu:2222", "Lab"))


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("ssh"), reason="needs OpenSSH")
def test_check_says_a_key_is_not_known_and_sends_nothing(sshd, key):
    """Should anything ask for it before the window did."""
    ssh_async.KNOWN_HOSTS.write_text("")
    result = servers.check("127.0.0.1", sshd.port, "jdoe", key.path)
    assert result["reason"] == "new_key" and "doesn't know" in result["text"] and sshd.users == []
