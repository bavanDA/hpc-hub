"""The key methods the login step uses: show, make once, test with the cluster's host."""

import stat
import sys
import types

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.hub import Hub
from hpc_hub.api.methods import keys
from hpc_hub.core import config, my_key, text
from tests.helpers import closed_port


class Session:
    def __init__(self, cfg):
        self.cfg = cfg


@pytest.fixture
def home(monkeypatch, tmp_path):
    h = Hub.__new__(Hub)
    h.sessions = {c.id: Session(c) for c in config.default_clusters()}
    monkeypatch.setattr(hub_mod, "_hub", h)
    monkeypatch.setattr(my_key.Path, "home", lambda: tmp_path)
    return tmp_path


def test_mine_create_once(home):
    assert keys.mine() is None
    made = keys.create()
    assert made["kind"] == "ed25519" and made["public"].startswith("ssh-ed25519 ")
    assert keys.create() == made == keys.mine()  # a second create gives the same key


def test_mine_is_only_ever_a_checked_public_key_line(home):
    d = home / ".ssh"
    d.mkdir()
    (d / "id_ed25519").write_text("private")
    (d / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3 jdoe@laptop\nssh-rsa AAAAB3 jdoe@laptop\n")
    assert keys.mine() is None
    (d / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3 jdoe@laptop\n")
    assert keys.mine()["public"] == "ssh-ed25519 AAAAC3 jdoe@laptop"


def test_use_a_key_you_already_have(home):
    h = hub_mod._hub
    h.save_clusters = lambda: setattr(h, "saved", True)
    mine = home / "keys" / "lab_ed25519"
    mine.parent.mkdir()
    mine.write_text("private")
    (home / "keys" / "lab_ed25519.pub").write_text("ssh-ed25519 AAAAC3 jdoe@lab\n")
    got = keys.use("yale", str(mine))
    assert got["file"] == "lab_ed25519" and h.sessions["yale"].cfg.ssh_key == str(mine) and h.saved
    assert keys.mine("yale")["public"] == "ssh-ed25519 AAAAC3 jdoe@lab"
    assert keys.mine() is None  # other clusters still use ssh's own keys (none here)
    with pytest.raises(ValueError):
        keys.use("yale", str(home / "nothing"))


def test_qr_of_the_public_key(home):
    assert keys.qr() is None
    keys.create()
    svg = keys.qr()
    assert svg.startswith("<svg ") and 'fill="#000"' in svg  # dark on light, the same drawing as the pairing code


def test_use_a_picked_copy_keeps_it(home):
    h = hub_mod._hub
    h.save_clusters = lambda: None
    picked = home / "cache" / "lab_ed25519"
    picked.parent.mkdir()
    made = my_key.create()  # a real private key to pick; the app's own stays
    picked.write_text(my_key.Path(made.path).read_text())
    got = keys.use("yale", str(picked), temporary=True)
    kept = home / ".ssh" / "lab_ed25519"
    assert got["file"] == "lab_ed25519" and h.sessions["yale"].cfg.ssh_key == str(kept) and not picked.exists()
    if sys.platform != "win32":  # Windows has no mode bits: a file in your profile is already only yours
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    picked.write_text(kept.read_text())
    assert keys.use("yale", str(picked), temporary=True)["file"] == "lab_ed25519-1"  # never over another file
    junk = home / "cache" / "notes.txt"
    junk.write_text("not a key")
    with pytest.raises(ValueError):
        keys.use("yale", str(junk), temporary=True)
    assert junk.exists()  # refused: left alone


def test_test_needs_a_key_and_a_name_then_asks_the_cluster(home, monkeypatch):
    with pytest.raises(ValueError):
        keys.test("yale", "jdoe")  # no key yet: the screen never asks then
    keys.create()
    with pytest.raises(ValueError):
        keys.test("yale", " ")
    asked = []

    def fake(key, user, host, port, who, vpn):
        asked.append((user, host, port, who, vpn))
        return my_key.Result("ok", who)
    monkeypatch.setattr(my_key, "test", fake)
    got = keys.test("yale", " jdoe ")
    assert (got["ok"], got["kind"], got["reason"]) == (True, "ok", "ok")
    assert got["text"] == text.lookup("clusters.login.test.ok")
    assert asked == [("jdoe", "bouchet.ycrc.yale.edu", 22, "Yale", True)]


def test_an_email_is_never_tested_as_the_user_name(home, monkeypatch):
    """2026-12-16: an email typed as the NetID got "Yale hasn't picked up your key yet", which it never will."""
    keys.create()
    monkeypatch.setattr(my_key, "test", lambda *a: pytest.fail("an email is never tried"))
    with pytest.raises(ValueError, match="Yale signs in with your NetID, not your email"):
        keys.test("yale", "jane.doe@yale.edu")
    with pytest.raises(ValueError, match="NetID"):
        keys.test("yale", "jdoe@example.edu")


def test_opening_the_key_page_or_saying_the_key_is_there_counts_as_adding_it(home, monkeypatch, tmp_path):
    """A Connect refused soon after says to wait for the cluster to pick the key up (connect/key_added.py)."""
    from hpc_hub.connect import key_added
    monkeypatch.setattr(key_added, "log_dir", lambda: tmp_path)
    assert not key_added.lately("yale")
    keys.page_open("yale")
    assert key_added.lately("yale") and not key_added.lately("wulver")
    keys.added("wulver")
    assert key_added.lately("wulver")
    assert not key_added.lately("wulver", now=__import__("time").time() + key_added.WINDOW + 1)


class FakeMaster:
    """asyncssh's login as test_asyncssh sees it: what it asks, then how it ends."""
    prompts: list[str] = []
    ends: Exception | None = None
    last = None
    _unknown = False  # the cluster's key is known

    def __init__(self, cfg, user, env, log, ask):
        FakeMaster.last = self
        self.cfg, self.user, self.ask, self.stopped = cfg, user, ask, False

    def start(self, timeout):
        for p in self.prompts:
            self.ask(p)
        if self.ends:
            raise self.ends

    def stop(self):
        self.stopped = True


@pytest.mark.parametrize("prompts, ends, reason", [
    ([], None, "ok"),  # the key alone was enough
    (["Duo two-factor login for jdoe"], "Permission denied", "ok"),  # the key is in, Duo comes next
    (["Password:"], "Permission denied", "not_yet"),
    ([], "Permission denied", "not_yet"),
    ([], "connect to host bouchet port 22: No route to host", "no_vpn"),
    ([], "SSH login timed out", "no_vpn"),
])
def test_no_ssh_program_checks_through_asyncssh(home, monkeypatch, prompts, ends, reason):
    class SshError(Exception):
        pass
    fake = types.SimpleNamespace(AsyncSshMaster=FakeMaster, SshError=SshError, pinned_keys=lambda host, port: [],
                                 KNOWN_HOSTS=home / ".ssh" / "known_hosts")
    # both places: "from . import ssh_async" takes the package's attribute when the real module was loaded before
    # (asyncssh installed, as on GitHub), and sys.modules only when it wasn't
    import hpc_hub.core
    monkeypatch.setitem(sys.modules, "hpc_hub.core.ssh_async", fake)
    monkeypatch.setattr(hpc_hub.core, "ssh_async", fake, raising=False)
    monkeypatch.setattr(FakeMaster, "prompts", prompts)
    monkeypatch.setattr(FakeMaster, "ends", SshError(ends) if ends else None)
    monkeypatch.setattr(my_key.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    keys.create()
    assert keys.test("yale", "jdoe")["reason"] == reason
    assert FakeMaster.last.cfg.ssh_key.endswith("id_ed25519") and FakeMaster.last.user == "jdoe"


# -- Yale's key page opens only on Yale's network (2026-11-23, owner: "check every second if they got connected") --

def test_the_key_page_is_asked_at_its_own_host_and_port_within_a_second(home, monkeypatch):
    asked = []
    monkeypatch.setattr(keys.network, "reachable", lambda host, port, timeout: asked.append((host, port, timeout)))
    keys.page_reachable("yale")
    assert asked == [("sshkeys.ycrc.yale.edu", 443, 1.0)]
    cfg = hub_mod._hub.sessions["yale"].cfg
    for page, want in (("http://keys.example.edu/", ("keys.example.edu", 80)),
                       ("https://keys.example.edu:8443/up", ("keys.example.edu", 8443))):
        cfg.key_page = page
        keys.page_reachable("yale")
        assert asked[-1][:2] == want


def test_no_page_or_a_bad_one_is_not_reachable(home, monkeypatch):
    monkeypatch.setattr(keys.network, "reachable", lambda *a, **k: pytest.fail("nothing to ask"))
    cfg = hub_mod._hub.sessions["yale"].cfg
    for page in ("", "not a url", "https://keys.example.edu:99999/"):
        cfg.key_page = page
        assert keys.page_reachable("yale") == {"reachable": False, "via_vpn": False}


def test_it_answers_from_a_real_socket(home, monkeypatch):
    import socket
    import time

    server = socket.socket()
    port = closed_port()  # and closed again below: no other test's server may get it then
    server.bind(("127.0.0.1", port))
    server.listen(1)
    cfg = hub_mod._hub.sessions["yale"].cfg
    cfg.key_page = f"https://127.0.0.1:{port}/"
    assert keys.page_reachable("yale") == {"reachable": True, "via_vpn": False}
    server.close()
    monkeypatch.setattr(keys, "PAGE_WAIT", 120)
    start = time.monotonic()
    assert keys.page_reachable("yale") == {"reachable": False, "via_vpn": False}  # nothing there now
    assert time.monotonic() - start < 40  # refused, not waited for


def test_the_screen_asks_every_second():
    assert keys.PAGE_WAIT <= 1.0
    assert text.lookup("clusters.login.vpnWatch") and not text.lookup("clusters.login.onCampus")
