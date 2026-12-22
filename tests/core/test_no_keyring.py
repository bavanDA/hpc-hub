"""Linux with no keyring (WSL, a plain window manager): you still sign in. The username is kept in a file, a password
only in memory, never in any file."""

import json
import shutil
import subprocess
import sys

import pytest

from hpc_hub.api.methods import logins
from hpc_hub.core import config, credentials
from hpc_hub.core.credentials import SSH, VPN, Login

pytestmark = [pytest.mark.keyring_backends, pytest.mark.skipif(
    not sys.platform.startswith("linux") or credentials.Secret is not None,
    reason="Linux's keyring, through secretstorage")]


@pytest.fixture(params=["no bus", "bus gone", "bus without a keyring"])
def none_here(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(credentials, "_cache", {})
    monkeypatch.setattr(credentials, "_said_no_service", False)
    if request.param == "no bus":
        monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
        yield tmp_path
    elif request.param == "bus gone":
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/gone")
        yield tmp_path
    else:
        if not shutil.which("dbus-daemon"):
            pytest.skip("no dbus-daemon here")
        conf = tmp_path / "bus.conf"  # a bus of the test's own that can start no service
        conf.write_text('<busconfig><type>session</type><listen>unix:tmpdir=/tmp</listen><auth>EXTERNAL</auth>'
                        '<policy context="default"><allow send_destination="*" eavesdrop="true"/>'
                        '<allow eavesdrop="true"/><allow own="*"/>'
                        '</policy></busconfig>')
        bus = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork", "--print-address=1"],
                               stdout=subprocess.PIPE, text=True)
        try:
            monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", bus.stdout.readline().strip())
            yield tmp_path
        finally:
            bus.kill()
            bus.wait()


def restart(monkeypatch):
    monkeypatch.setattr(credentials, "_cache", {})


def test_the_username_stays_and_the_password_never_reaches_a_file(none_here, monkeypatch):
    assert credentials.load("wulver", SSH) is None
    credentials.save("wulver", SSH, Login("jdoe", "s3cret-pw"))
    credentials.save("wulver", VPN, Login("jd12", "other-pw"))
    assert credentials.load("wulver", SSH) == Login("jdoe", "s3cret-pw")  # until HPC Hub quits
    restart(monkeypatch)
    assert credentials.load("wulver", SSH) == Login("jdoe", "") and credentials.load("wulver", VPN).username == "jd12"
    written = b"".join(p.read_bytes() for p in none_here.rglob("*") if p.is_file())
    assert b"jdoe" in written and b"s3cret-pw" not in written and b"other-pw" not in written


def test_forget_takes_the_name_out(none_here, monkeypatch):
    credentials.save("wulver", SSH, Login("jdoe", ""))
    credentials.clear("wulver", SSH)
    restart(monkeypatch)
    assert credentials.load("wulver", SSH) is None


def test_other_secrets_still_say_there_is_no_keyring(none_here):
    with pytest.raises(Exception, match="."):
        credentials.save("globus", "tokens", Login("globus", "token"))
    assert not list(none_here.rglob(credentials.NAMES))


def test_the_window_knows_there_is_no_keyring(none_here):
    assert logins.password_store() == {"store": "none"}


def test_a_keyring_that_comes_later_takes_over(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(credentials, "_cache", {})
    (tmp_path / credentials.NAMES).write_text(json.dumps({"wulver/ssh": "jdoe", "yale/ssh": "jd12"}))
    ring = {}
    monkeypatch.setattr(credentials, "_store", lambda a, _label, s: ring.update({a["cluster"]: s}))
    monkeypatch.setattr(credentials, "_lookup", lambda a: ring.get(a["cluster"]))
    assert credentials.load("wulver", SSH) == Login("jdoe", "")
    credentials.save("wulver", SSH, Login("jdoe", "pw"))
    assert json.loads((tmp_path / credentials.NAMES).read_text()) == {"yale/ssh": "jd12"}
    assert credentials.load("wulver", SSH) == Login("jdoe", "pw")


def test_a_locked_keyring_is_still_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)

    def locked(*_a):
        raise RuntimeError("The collection is locked")
    monkeypatch.setattr(credentials, "_store", locked)
    with pytest.raises(RuntimeError, match="locked"):
        credentials.save("wulver", SSH, Login("jdoe", "pw"))
    assert not (tmp_path / credentials.NAMES).exists()


def test_names_that_cant_be_read_just_now_are_never_saved_over(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    names = tmp_path / credentials.NAMES
    credentials._set_name(credentials._attrs("wulver", "ssh"), "jdoe")
    before = names.read_bytes()
    assert names.stat().st_mode & 0o777 == 0o600

    def busy(self, *a, **k):
        raise PermissionError(13, "Permission denied")
    with monkeypatch.context() as m:
        m.setattr(type(names), "read_text", busy)
        with pytest.raises(OSError):
            credentials._set_name(credentials._attrs("yale", "ssh"), "jd1")
    assert names.read_bytes() == before
