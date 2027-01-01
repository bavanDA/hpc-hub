"""A server's key the first time: shown before anything of yours is sent, saved only when you trust it, and only that
one. Against the repo's own server (tests/fake_sshd.py), which records each user name that came: SSH sends it before
any password or key, so no user name there means that nothing was sent."""

import shutil
import subprocess
import sys
import threading

import asyncssh
import pytest

from hpc_hub.clusters import host_keys
from hpc_hub.core import my_key, new_host_key, ssh, ssh_async
from hpc_hub.core.config import ClusterConfig
from tests import fake_sshd

NOTHING_KNOWN = True  # the sshd fixture: each test says itself what is known
HOST = "127.0.0.1"
openssh = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("ssh"), reason="needs OpenSSH")


def config(sshd, **more) -> ClusterConfig:
    return ClusterConfig(id="lab", name="Lab", **{"host": HOST, "port": sshd.port, **more})


def a_key(kind: str = "ssh-ed25519") -> asyncssh.SSHKey:
    return asyncssh.generate_private_key(kind)


def line(key, sshd, name: str = HOST, mark: str = "") -> str:
    return f"{mark}[{name}]:{sshd.port} {' '.join(key.export_public_key().decode().split()[:2])}\n"


def know(text: str, file=None) -> None:
    file = file or ssh_async.KNOWN_HOSTS
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


def saved() -> str:
    return ssh_async.KNOWN_HOSTS.read_text() if ssh_async.KNOWN_HOSTS.exists() else ""


def another_key(sshd, kind: str = "ssh-ed25519") -> None:
    """The server shows another key from now on, on the same port."""
    sshd.key = a_key(kind)
    for conn in list(sshd.conns):
        ssh_async.call(_closed(conn), 5)
    pairs = asyncssh.load_keypairs([sshd.key])
    sshd.server._options.server_host_keys = {alg: pair for pair in pairs for alg in pair.host_key_algorithms}


async def _closed(conn) -> None:
    conn.close()


def sign_in(cfg, asked=None) -> ssh_async.AsyncSshMaster:
    def ask(prompt: str):
        if asked is not None:
            asked.append(prompt)
        return fake_sshd.PASSWORD if "assword" in prompt else "1"
    m = ssh_async.AsyncSshMaster(cfg, "u", {}, lambda said: None, ask)
    m.start(timeout=30)
    return m


# -- reading it --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind,name", [("ssh-ed25519", "ED25519"), ("ecdsa-sha2-nistp256", "ECDSA"),
                                       ("ssh-rsa", "RSA")])
def test_the_key_is_read_before_anything_is_sent(sshd, kind, name):
    sshd.key = a_key(kind)
    sshd.stop()
    sshd.start()
    found = new_host_key.look(HOST, sshd.port)
    assert (found.state, found.kind, found.fingerprint) == ("new", name, sshd.key.get_fingerprint("sha256"))
    assert found.fingerprint.startswith("SHA256:") and (found.host, found.port) == (HOST, sshd.port)
    assert sshd.users == [] and sshd.conns and saved() == ""


@openssh
@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="no ssh-keygen here")
def test_the_fingerprint_is_the_one_ssh_keygen_shows(sshd, tmp_path):
    found = new_host_key.look(HOST, sshd.port)
    (tmp_path / "host.pub").write_text(sshd.public() + "\n")
    said = subprocess.run(["ssh-keygen", "-lf", str(tmp_path / "host.pub")], capture_output=True, text=True, check=True)
    assert said.stdout.split()[1] == found.fingerprint and f"({found.kind})" in said.stdout


@pytest.mark.parametrize("where", ["yours", "the computer's", "the old second file", "shipped"])
def test_a_key_that_is_known_is_no_question(sshd, monkeypatch, where):
    if where == "shipped":
        monkeypatch.setattr(host_keys, "KNOWN", line(sshd.key, sshd))
    else:
        know(line(sshd.key, sshd), {"yours": ssh_async.KNOWN_HOSTS, "the computer's": ssh_async.SYSTEM_KNOWN_HOSTS,
                                    "the old second file": ssh_async.KNOWN_HOSTS.with_name("known_hosts2")}[where])
    new_host_key.settle(config(sshd), "u", None)  # None: nobody to ask, so any question would be an error
    sign_in(config(sshd)).stop()


def test_a_key_in_the_file_your_ssh_config_names_is_no_question(sshd, tmp_path, monkeypatch):
    own, conf = tmp_path / "own", tmp_path / "config"
    know(line(sshd.key, sshd), own)
    conf.write_text(f"Host *\n  UserKnownHostsFile {own.as_posix()}\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {**ssh_async.OPTIONS, "config": [str(conf)]})
    new_host_key.settle(config(sshd), "u", None)
    sign_in(config(sshd)).stop()


def test_a_server_that_isnt_there_is_said(sshd):
    sshd.stop()
    found = new_host_key.look(HOST, sshd.port)
    assert found.state == "unreachable" and str(sshd.port) in found.text and not found.fingerprint
    sshd.start()


def test_known_hosts_that_cant_be_read_make_no_key_new(sshd):
    ssh_async.KNOWN_HOSTS.mkdir(parents=True)
    found = new_host_key.look(HOST, sshd.port)
    assert found.state == "unreachable" and str(ssh_async.KNOWN_HOSTS) in found.text
    with pytest.raises(ssh.SshError):
        sign_in(config(sshd))
    assert sshd.users == []


# -- your answer -------------------------------------------------------------------------------------------------------

def test_trust_saves_that_key_and_signs_in(sshd):
    know("# mine, and no newline at the end")
    shown = []
    new_host_key.settle(config(sshd), "u", lambda key: shown.append(key) or True)
    assert [k.fingerprint for k in shown] == [sshd.key.get_fingerprint()] and sshd.users == []
    assert saved() == "# mine, and no newline at the end\n" + line(sshd.key, sshd)
    sign_in(config(sshd)).stop()
    new_host_key.settle(config(sshd), "u", None)  # known from now on


def test_no_saves_nothing_and_connects_no_more(sshd):
    with pytest.raises(ssh.SshError, match="didn't trust"):
        new_host_key.settle(config(sshd), "u", lambda key: False)
    assert saved() == "" and sshd.users == [] and len(sshd.conns) == 1
    with pytest.raises(ssh.SshError, match="doesn't know"):  # and a sign-in by another way is refused
        sign_in(config(sshd))
    assert saved() == "" and sshd.users == []


def test_nobody_there_to_ask_stops_it(sshd):
    with pytest.raises(ssh.SshError, match="Press Connect"):
        new_host_key.settle(config(sshd), "u", None)
    assert saved() == "" and sshd.users == []


def test_another_key_after_the_question_stops_the_sign_in(sshd):
    asked, shown = [], sshd.key
    new_host_key.settle(config(sshd), "u", lambda key: True)
    another_key(sshd)
    with pytest.raises(ssh.SshError, match="is not the server it was before"):
        sign_in(config(sshd), asked)
    assert asked == [] and sshd.users == [] and saved() == line(shown, sshd)


def test_only_the_key_that_was_shown_can_be_saved(sshd):
    with pytest.raises(ValueError):
        new_host_key.trust(HOST, sshd.port, sshd.key.get_fingerprint())  # never shown
    new_host_key.look(HOST, sshd.port)
    with pytest.raises(ValueError):
        new_host_key.trust(HOST, sshd.port, a_key().get_fingerprint())
    assert saved() == ""


def test_of_two_windows_the_second_cant_save_another_key(sshd):
    new_host_key.look(HOST, sshd.port)
    first = sshd.key
    know(line(a_key(), sshd))  # the other window saved one meanwhile
    text = saved()
    with pytest.raises(ValueError, match="another key"):
        new_host_key.trust(HOST, sshd.port, first.get_fingerprint())
    assert saved() == text


def test_two_windows_at_once_save_one_line(sshd):
    found = new_host_key.look(HOST, sshd.port)
    errors = []

    def go():
        try:
            new_host_key.trust(HOST, sshd.port, found.fingerprint)
        except ValueError as e:
            errors.append(e)  # the other one was first, and took it off the list
    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert saved() == line(sshd.key, sshd) and len(errors) < 6


# -- a key that changed ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("was", ["ssh-ed25519", "ssh-rsa"])
def test_a_changed_key_is_never_a_question(sshd, was):
    old = a_key(was)
    know(line(old, sshd))
    found = new_host_key.look(HOST, sshd.port)
    assert found.state == "changed" and found.fingerprint == sshd.key.get_fingerprint()
    assert [k["fingerprint"] for k in found.trusted] == [old.get_fingerprint()] and "another key" in found.text
    new_host_key.settle(config(sshd), "u", lambda key: pytest.fail("asked"))
    with pytest.raises(ssh.SshError, match="is not the server it was before"):
        sign_in(config(sshd))
    with pytest.raises(ValueError):
        new_host_key.trust(HOST, sshd.port, found.fingerprint)
    assert saved() == line(old, sshd) and sshd.users == []


def test_a_revoked_key_is_never_a_question(sshd):
    know(line(sshd.key, sshd, mark="@revoked "))
    assert new_host_key.look(HOST, sshd.port).state == "revoked"
    new_host_key.settle(config(sshd), "u", lambda key: pytest.fail("asked"))
    with pytest.raises(ssh.SshError, match="revoked"):
        sign_in(config(sshd))
    assert sshd.users == []


# -- addresses ---------------------------------------------------------------------------------------------------------

def test_another_port_is_another_server(sshd):
    know(line(a_key(), sshd).replace(str(sshd.port), "2"))
    assert new_host_key.look(HOST, sshd.port).state == "new"


@pytest.mark.parametrize("port,entry", [(22, "::1 "), (2222, "[::1]:2222 ")])
def test_an_ipv6_address_is_saved_as_openssh_writes_it(monkeypatch, tmp_path, port, entry):
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "known_hosts")
    key = a_key().convert_to_public()
    monkeypatch.setattr(new_host_key, "_shown", lambda m, config, kinds: ("::1", "::1", port, key))
    new_host_key.trust("::1", port, new_host_key.look("::1", port).fingerprint)
    assert saved().startswith(entry) and new_host_key.look("::1", port).state == "known"


def test_a_name_your_ssh_config_gives_it_is_the_one_saved(sshd, tmp_path, monkeypatch):
    conf = tmp_path / "config"
    conf.write_text("Host 127.0.0.1\n  HostKeyAlias lab-alias\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {**ssh_async.OPTIONS, "config": [str(conf)]})
    new_host_key.settle(config(sshd), "u", lambda key: True)
    assert saved().startswith(f"lab-alias,[lab-alias]:{sshd.port} ")
    sign_in(config(sshd)).stop()
    new_host_key.settle(config(sshd), "u", None)


def settings(tmp_path, monkeypatch, text: str):
    """Your ~/.ssh/config, for these sign-ins."""
    conf = tmp_path / "config"
    conf.write_text(text)
    monkeypatch.setattr(ssh_async, "OPTIONS", {**ssh_async.OPTIONS, "config": [str(conf)]})
    return conf


def once(cfg) -> int:
    """How many questions two Connects ask; both must sign in."""
    asked = []
    for _ in range(2):
        new_host_key.settle(cfg, "u", lambda key: asked.append(key) or True)
        sign_in(cfg).stop()
    return len(asked)


def test_a_short_name_of_your_ssh_config_is_asked_once_and_signs_in(sshd, tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, "Host lab\n  HostName 127.0.0.1\n")
    assert once(config(sshd, host="lab")) == 1 and saved() == line(sshd.key, sshd)
    new_host_key.settle(config(sshd, host="lab"), "u", None)


def test_a_short_name_of_a_server_known_by_its_real_name(sshd, tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, "Host lab\n  HostName 127.0.0.1\n")
    know(line(sshd.key, sshd))
    new_host_key.settle(config(sshd, host="lab"), "u", None)
    know(line(a_key(), sshd))
    found = new_host_key.look("lab", sshd.port)
    assert (found.state, found.entry) == ("changed", f"[{HOST}]:{sshd.port}")


def test_a_full_name_your_ssh_config_completes(sshd, tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, "CanonicalizeHostname yes\nCanonicalDomains localdomain\nHost localhost*\n"
                                    "  HostName localhost\n")
    assert once(config(sshd, host="localhost")) == 1


@pytest.mark.parametrize("who", ["this server", "every server"])
def test_another_key_that_is_revoked_still_leaves_a_question(sshd, who):
    old = line(a_key(), sshd, mark="@revoked ")
    know(old if who == "this server" else old.replace(f"[{HOST}]:{sshd.port}", "*"))
    assert once(config(sshd)) == 1


@pytest.mark.parametrize("what,state", [("same", "known"), ("other", "changed"), ("revoked", "revoked")])
def test_the_computers_file_your_ssh_config_names_counts(sshd, tmp_path, monkeypatch, what, state):
    computers = tmp_path / "global"
    know(line(a_key() if what == "other" else sshd.key, sshd, mark="@revoked " if what == "revoked" else ""), computers)
    settings(tmp_path, monkeypatch, f"Host *\n  GlobalKnownHostsFile {computers.as_posix()}\n")
    assert new_host_key.look(HOST, sshd.port).state == state


def test_the_key_of_port_22_says_nothing_of_another_port(sshd):
    first = f"{HOST} {line(a_key(), sshd).split(' ', 1)[1]}"
    know(first)
    assert once(config(sshd)) == 1 and saved() == first + line(sshd.key, sshd)


def test_the_same_key_as_on_port_22_is_no_question(sshd):
    know(f"{HOST} {line(sshd.key, sshd).split(' ', 1)[1]}")
    new_host_key.settle(config(sshd), "u", None)
    sign_in(config(sshd)).stop()


def test_a_missing_program_in_your_ssh_config_is_no_dead_end(sshd, tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, "Host *\n  ProxyCommand /nonexistent/proxy %h %p\n")
    assert once(config(sshd)) == 1


@pytest.mark.parametrize("names", ["HostKeyAlias zed", "HostName localhost"])
@pytest.mark.parametrize("picked", [False, True])
def test_a_missing_key_file_in_your_ssh_config_is_no_dead_end(sshd, tmp_path, monkeypatch, names, picked):
    conf = settings(tmp_path, monkeypatch, f"Host {HOST}\n  {names}\n  IdentityFile /nonexistent/id\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"config": [str(conf)], "agent_path": None})  # IdentityFile is read
    key = ""
    if picked:
        key, sshd.takes_keys = str(tmp_path / "id"), True
        a_key().write_private_key(key)
        (tmp_path / "id").chmod(0o600)
    assert once(config(sshd, ssh_key=key)) == 1
    assert once(config(sshd, ssh_key=key)) == 0


@pytest.mark.parametrize("missing", ["IdentityFile /nonexistent/id", "ProxyCommand /nonexistent/proxy %h %p"])
def test_a_key_known_by_the_alias_of_settings_that_are_left_out_is_asked_about(sshd, tmp_path, monkeypatch, missing):
    conf = settings(tmp_path, monkeypatch, f"Host {HOST}\n  HostKeyAlias zed\n  {missing}\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"config": [str(conf)], "agent_path": None})
    know(f"zed {line(sshd.key, sshd).split(' ', 1)[1]}")
    assert once(config(sshd)) == 1


@pytest.mark.parametrize("more", ["HostKeyAlias zed", "HostName 127.0.0.1"])
def test_settings_for_one_user_name_count_as_in_the_sign_in(sshd, tmp_path, monkeypatch, more):
    settings(tmp_path, monkeypatch, f"Match user u\n  {more}\n")
    assert once(config(sshd, host="localhost")) == 1
    new_host_key.settle(config(sshd, host="localhost"), "u", None)
    assert new_host_key.look("localhost", sshd.port, "u").state == "known" and set(sshd.users) == {"u"}


def test_a_name_known_for_one_user_name_is_no_question(sshd, tmp_path, monkeypatch):
    settings(tmp_path, monkeypatch, "Match user u\n  HostKeyAlias zed\n")
    know(f"zed {line(sshd.key, sshd).split(' ', 1)[1]}")
    new_host_key.settle(config(sshd, host="localhost"), "u", None)
    assert sshd.users == []
    sign_in(config(sshd, host="localhost")).stop()


@pytest.mark.parametrize("names", ["*", ""])
def test_an_authority_for_a_server_without_a_certificate_leaves_a_question(sshd, names):
    authority = line(a_key(), sshd, mark="@cert-authority ")
    know(authority.replace(f"[{HOST}]:{sshd.port}", "*") if names else authority)
    assert new_host_key.look(HOST, sshd.port).state == "new"
    assert once(config(sshd)) == 1


def test_a_server_with_a_certificate_of_a_known_authority_is_no_question(tmp_path, sshd):
    authority, key = a_key(), a_key()
    other = fake_sshd.FakeSshd(tmp_path / "own")
    other.key = (key, authority.generate_host_certificate(key, "h", principals=[HOST]))
    other.start()
    try:
        know(line(authority, other, mark="@cert-authority "))
        before = saved()
        assert new_host_key.look(HOST, other.port).state == "known" and other.users == []
        new_host_key.settle(config(other), "u", None)
        sign_in(config(other)).stop()
        assert saved() == before
        know(line(a_key(), other, mark="@cert-authority "))  # another authority's certificate is said, not taken
        found = new_host_key.look(HOST, other.port)
        assert found.state == "unreachable" and "certificate isn't accepted" in found.text and len(other.users) == 1
    finally:
        other.stop()


@pytest.mark.parametrize("how", ["its address", "no port"])
def test_a_server_known_another_way_is_no_question_and_looked_at_once(sshd, how):
    know(line(sshd.key, sshd) if how == "its address" else f"{HOST} {line(sshd.key, sshd).split(' ', 1)[1]}")
    cfg = config(sshd, **({"host": "localhost"} if how == "its address" else {}))
    for _ in range(3):
        new_host_key.settle(cfg, "u", None)
    assert len(sshd.conns) == 1 and sshd.users == []
    sign_in(cfg).stop()


def test_the_same_key_trusted_in_another_window_meanwhile_is_fine(sshd):
    def ask(found):
        new_host_key.look(HOST, sshd.port)
        new_host_key.trust(HOST, sshd.port, found.fingerprint)
        return True
    new_host_key.settle(config(sshd), "u", ask)
    assert saved() == line(sshd.key, sshd)


def test_another_key_saved_in_another_window_meanwhile_is_said(sshd):
    with pytest.raises(ssh.SshError, match="another key"):
        new_host_key.settle(config(sshd), "u", lambda found: know(line(a_key(), sshd)) or True)


# -- OpenSSH takes only what you trusted -------------------------------------------------------------------------------

@openssh
def test_openssh_signs_in_only_after_you_trusted_the_key(sshd, tmp_path, monkeypatch):
    """The key test, Put key and Connect, with the real ssh and nothing of your own ~/.ssh."""
    from hpc_hub.api.methods import servers
    sshd.takes_keys = True
    mine = tmp_path / "id"
    a_key().write_private_key(mine)
    mine.chmod(0o600)
    key = my_key.MyKey(str(mine), "ed25519", "ssh-ed25519 AAAA me", 0.0)
    cfg = config(sshd, ssh_key=str(mine))

    def tries():
        for argv in (my_key.test_argv(key, "u", HOST, sshd.port),
                     servers.copy_key_argv(HOST, sshd.port, "u", key.public),
                     ssh.SshMaster(cfg, "u", {}, print).argv("true")):
            yield subprocess.run([argv[0], "-F", "none", "-o", f"UserKnownHostsFile={ssh_async.KNOWN_HOSTS}",
                                  "-o", "BatchMode=yes", *argv[1:]], capture_output=True, text=True, timeout=30,
                                 stdin=subprocess.DEVNULL)
    for p in tries():
        assert "No ED25519 host key is known" in p.stderr, p.stderr
        assert my_key.verdict(p.stderr, p.returncode, "Lab").reason == "new_key"
    assert sshd.users == [] and saved() == ""
    new_host_key.settle(cfg, "u", lambda found: True)
    for p in tries():
        assert "verification failed" not in p.stderr and "No ED25519" not in p.stderr, p.stderr
    assert len(sshd.users) == 3


@openssh
def test_openssh_knows_the_key_saved_for_a_name_of_your_ssh_config(sshd, tmp_path, monkeypatch):
    conf = tmp_path / "config"
    conf.write_text("Host 127.0.0.1\n  HostKeyAlias lab-alias\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {**ssh_async.OPTIONS, "config": [str(conf)]})
    new_host_key.settle(config(sshd), "u", lambda key: True)
    p = subprocess.run(["ssh", "-F", str(conf), "-o", f"UserKnownHostsFile={ssh_async.KNOWN_HOSTS}", "-o",
                        "GlobalKnownHostsFile=none", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-p",
                        str(sshd.port), f"u@{HOST}", "true"], capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL)
    assert "host key" not in p.stderr.lower() and sshd.users == ["u"], p.stderr
