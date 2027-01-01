"""The VPN without administrator (connect/vpn_local.py), end to end with the real programs: openconnect signs in
to a make-believe AnyConnect server (TLS, then CSTP packets) with --script-tun, hands the tunnel to
hpc-hub-vpn-tunnel, and SSH's local port reaches a make-believe cluster behind the server (the far_side example
of app/vpn-helper: a TCP/IP stack with an SSH-like server and DNS). No real VPN, no administrator.

Needs openconnect (on PATH, or HPC_HUB_TEST_OPENCONNECT) and the two Rust programs built
(`cargo build --bin hpc-hub-vpn-tunnel --example far_side` in app/vpn-helper); skipped without them. On Windows,
HPC_HUB_TEST_OPENCONNECT is the patched openconnect.exe, in its folder of DLLs."""

import base64
import contextlib
import datetime
import hashlib
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_hub.connect import vpn_android, vpn_helper, vpn_local
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core import config, tunnels
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.credentials import Login
from hpc_hub.core.text import t

PIN = "pin-sha256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="  # a server pin as openconnect gives it

ROOT = Path(__file__).resolve().parents[2]
EXE = ".exe" if sys.platform == "win32" else ""
COOKIE = "abc123-not-a-real-cookie"


def _built(name: str) -> Path | None:
    for kind in ("debug", "release"):
        p = ROOT / "app" / "vpn-helper" / "target" / kind / name
        if p.is_file():
            return p
    return None


OPENCONNECT = os.environ.get("HPC_HUB_TEST_OPENCONNECT") or shutil.which("openconnect")
TUNNEL = _built(f"hpc-hub-vpn-tunnel{EXE}")
FAR_SIDE = _built(f"examples/far_side{EXE}")
HAVE = bool(OPENCONNECT and TUNNEL and FAR_SIDE)
if os.environ.get("HPC_HUB_TEST_OPENCONNECT") and not HAVE:  # CI asked for it: missing programs are a failure
    raise RuntimeError(f"test_vpn_local needs the tunnel and far_side built (found {TUNNEL}, {FAR_SIDE})")
real = pytest.mark.skipif(not HAVE, reason="needs openconnect and app/vpn-helper's tunnel and far_side built")


# -- a make-believe AnyConnect server --------------------------------------------------------------------

def _certificate(folder: Path) -> tuple[Path, Path, str]:
    """A self-signed certificate for vpn.example.edu, and openconnect's pin for it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "vpn.example.edu")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("vpn.example.edu")]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = folder / "cert.pem", folder / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    spki = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return cert_file, key_file, "pin-sha256:" + base64.b64encode(hashlib.sha256(spki).digest()).decode()


CONNECTED = ("HTTP/1.1 200 CONNECTED\r\nX-CSTP-Version: 1\r\nX-CSTP-Address: 10.9.0.10\r\n"
             "X-CSTP-Netmask: 255.255.255.0\r\nX-CSTP-DNS: 10.9.0.53\r\nX-CSTP-Default-Domain: example.edu\r\n"
             "X-CSTP-MTU: 1300\r\nX-CSTP-Base-MTU: 1400\r\nX-CSTP-Keepalive: 20\r\nX-CSTP-DPD: 30\r\n"
             "X-CSTP-Lease-Duration: 1209600\r\nX-CSTP-Session-Timeout: none\r\nX-CSTP-Idle-Timeout: none\r\n"
             "X-CSTP-Disconnected-Timeout: none\r\nX-CSTP-Keep: true\r\nX-CSTP-Rekey-Method: none\r\n\r\n")


class FakeVpnServer:
    """TLS on a local port. CONNECT /CSCOSSLC/tunnel with the right cookie: CSTP, its data packets to and from the
    far side. Anything else (the logout page): 200, nothing."""

    def __init__(self, folder: Path):
        cert, key, self.pin = _certificate(folder)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.seen: list[str] = []  # "tunnel", "bye" (CSTP disconnect), "GET /path"
        self.far: list[subprocess.Popen] = []
        self.keep_far = False  # one far side for every tunnel, as a cluster outlives the VPN's connections
        self.conns: list[ssl.SSLSocket] = []
        self._to_tunnel = None
        threading.Thread(target=self._serve, daemon=True).start()

    def drop(self) -> None:
        """The network goes away under the tunnel (the laptop slept, the Wi-Fi changed)."""
        for c in self.conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _serve(self) -> None:
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(raw,), daemon=True).start()

    def _client(self, raw: socket.socket) -> None:
        try:
            conn = self.ctx.wrap_socket(raw, server_side=True)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            request = head.decode(errors="replace")
            first = request.split("\r\n", 1)[0]
            if first.startswith("CONNECT /CSCOSSLC/tunnel") and f"webvpn={COOKIE}" in request:
                self.seen.append("tunnel")
                conn.sendall(CONNECTED.encode())
                self._tunnel(conn, head.split(b"\r\n\r\n", 1)[1])
            else:
                self.seen.append(" ".join(first.split()[:2]))
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                conn.close()
        except (OSError, ssl.SSLError):
            pass

    def _tunnel(self, conn: ssl.SSLSocket, rest: bytes) -> None:
        self.conns.append(conn)
        lock = threading.Lock()  # one TLS call at a time

        def send(kind: int, payload: bytes = b"") -> None:
            with lock:
                conn.sendall(b"STF\x01" + struct.pack(">H", len(payload)) + bytes([kind, 0]) + payload)

        if self.keep_far and self.far:  # the same cluster behind a new connection: its packets come here now
            far = self.far[0]
            self._to_tunnel = send
        else:
            far = subprocess.Popen([str(FAR_SIDE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.far.append(far)
            self._to_tunnel = send
            if self.keep_far:
                threading.Thread(target=self._from_far, args=(far, lambda: self._to_tunnel), daemon=True).start()
            else:
                threading.Thread(target=self._from_far, args=(far, lambda: send), daemon=True).start()
        conn.settimeout(0.02)
        buf = rest
        try:
            while True:
                while len(buf) >= 8 and buf.startswith(b"STF\x01"):
                    size, kind = struct.unpack(">H", buf[4:6])[0], buf[6]
                    if len(buf) < 8 + size:
                        break
                    payload, buf = buf[8:8 + size], buf[8 + size:]
                    if kind == 0:  # data: an IP packet for the far side
                        far.stdin.write(struct.pack(">H", len(payload)) + payload)
                        far.stdin.flush()
                    elif kind == 3:  # dead peer detection request
                        send(4)
                    elif kind == 5:  # disconnect: openconnect logged out
                        self.seen.append("bye")
                        return
                try:
                    with lock:
                        chunk = conn.recv(65536)
                except (TimeoutError, socket.timeout, ssl.SSLWantReadError):
                    continue
                if not chunk:
                    return
                buf += chunk
        except (OSError, ssl.SSLError):
            pass
        finally:
            if not self.keep_far:
                far.kill()
            conn.close()

    @staticmethod
    def _from_far(far: subprocess.Popen, sender) -> None:
        """The far side's packets, to whichever connection carries the tunnel now (one dropped: lost, as on a
        real network)."""
        while len(head := far.stdout.read(2)) == 2:
            packet = far.stdout.read(struct.unpack(">H", head)[0])
            try:
                sender()(0, packet)
            except (OSError, ssl.SSLError):
                pass

    def close(self) -> None:
        self.listener.close()
        for p in self.far:
            p.kill()


@pytest.fixture
def server(tmp_path, monkeypatch):
    folder = tmp_path / "vpn"
    if sys.platform in ("win32", "darwin"):  # the shipped openconnect with its libraries, and the tunnel beside it
        shutil.copytree(Path(OPENCONNECT).parent, folder)
        shutil.copy(TUNNEL, folder / vpn_local.TUNNEL)
    else:
        folder.mkdir()
        (folder / vpn_local.OPENCONNECT).symlink_to(OPENCONNECT)
        (folder / vpn_local.TUNNEL).symlink_to(TUNNEL)
    monkeypatch.setenv("HPC_HUB_VPN_DIR", str(folder))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    s = FakeVpnServer(tmp_path)
    yield s
    vpn_android._stop_all(everywhere=True)
    s.close()



def _greeting(port: int, tries: int = 3) -> bytes:
    """The far side's first line through the tunnel. A connection that ends empty is tried again, as up() does
    (ssh_answers): on a slow machine the first one right after a new tunnel can (the build's Linux runner, once in
    many runs, 2026-12-06)."""
    line = b""
    for _ in range(tries):
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            line = c.makefile("rb").readline()
        if line:
            return line
        time.sleep(1)
    return line

def cluster(gateway: str) -> ClusterConfig:
    cfg = ClusterConfig(id="wulver", name="Wulver", host="login.example.edu")
    cfg.vpn.enabled = True
    cfg.vpn.gateway = gateway
    return cfg


@real
def test_ssh_reaches_the_cluster_through_hpc_hubs_own_vpn(server):
    lines: list[str] = []
    gateway = f"vpn.example.edu:{server.port}"
    vpn = vpn_local.LocalVpn(cluster(gateway), lines.append)
    vpn.ensure_profile()
    assert not vpn.is_active()
    vpn.up({"COOKIE": COOKIE, "HOST": gateway, "FINGERPRINT": server.pin,
            "RESOLVE": "vpn.example.edu:127.0.0.1"})
    port = tunnels.local_port("login.example.edu", 22)
    assert port and vpn.is_active()
    assert server.seen == ["tunnel"]

    with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
        f = c.makefile("rwb")
        assert f.readline() == b"SSH-2.0-far-side\r\n"
        f.write(b"hello through the tunnel\n")
        f.flush()
        assert f.readline() == b"hello through the tunnel\n"
    assert not any(COOKIE in line for line in lines)

    vpn.down()
    deadline = time.monotonic() + 30
    while "bye" not in server.seen and time.monotonic() < deadline:
        time.sleep(0.1)
    assert "bye" in server.seen, f"openconnect didn't log out: {server.seen} {lines[-5:]}"
    assert not vpn.is_active() and tunnels.local_port("login.example.edu", 22) is None


# -- choosing it (no real programs needed) ---------------------------------------------------------------

@pytest.fixture
def windows(tmp_path, monkeypatch):
    """A Windows of make-believe: the two programs in a folder, app.toml in tmp_path."""
    folder = tmp_path / "vpn"
    folder.mkdir()
    for name in ("openconnect.exe", "hpc-hub-vpn-tunnel.exe"):
        (folder / name).write_text("")
    monkeypatch.setattr(vpn_local, "WINDOWS", True)
    monkeypatch.setattr(vpn_local, "MAC", False)
    monkeypatch.setattr(vpn_local, "LINUX", False)
    monkeypatch.setattr(vpn_local, "OPENCONNECT", "openconnect.exe")
    monkeypatch.setattr(vpn_local, "TUNNEL", "hpc-hub-vpn-tunnel.exe")
    monkeypatch.setenv("HPC_HUB_VPN_DIR", str(folder))
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    monkeypatch.setattr(vpn_helper, "installed_version", lambda address=None: None)
    return folder


def system(monkeypatch, name: str) -> None:
    """Make believe this is Windows, macOS or Linux (the programs stay where the windows fixture put them)."""
    for flag, on in (("WINDOWS", name == "windows"), ("MAC", name == "mac"), ("LINUX", name == "linux")):
        monkeypatch.setattr(vpn_local, flag, on)
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: name != "linux")
    monkeypatch.setattr(vpn_helper, "WINDOWS", name == "windows")  # its prompt names the system


def session(vpn_only: bool = False):
    from hpc_hub.connect.session import ClusterSession
    lines: list[str] = []
    s = ClusterSession(cluster("vpn.example.edu"), None,
                       SimpleNamespace(state_changed=lambda s: None, log=lambda s, line: lines.append(line)))
    s.vpn_only = vpn_only
    return s, lines


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_connecting_always_uses_hpc_hubs_own_vpn(windows, monkeypatch, name):
    """No switch any more (2026-12-02, owner: "why is it optional? make it enable always"): an administrator, a
    helper that is set up, and a choice an older HPC Hub saved in app.toml all leave it on."""
    system(monkeypatch, name)
    monkeypatch.setattr(vpn_helper, "standard_user", lambda: False)
    monkeypatch.setattr(vpn_helper, "installed_version", lambda address=None: vpn_helper.VERSION)
    config.APP_FILE.write_text('[app]\nvpn_mode = "helper"\nown_vpn = false\n')
    cfg = cluster("vpn.example.edu")
    assert vpn_local.used(cfg)
    assert vpn_local.is_local(session()[0].vpn)
    assert config.load_app(config.APP_FILE).vpn_mode == "helper"  # an old file still loads, and nothing reads it


def test_never_without_its_programs_or_off_windows(windows, monkeypatch):
    cfg = cluster("vpn.example.edu")
    (windows / "hpc-hub-vpn-tunnel.exe").unlink()
    assert not vpn_local.used(cfg)
    assert vpn_local.missing() == f"{windows / 'hpc-hub-vpn-tunnel.exe'} not found"
    (windows / "hpc-hub-vpn-tunnel.exe").write_text("")
    assert vpn_local.missing() == ""
    monkeypatch.setattr(vpn_local, "WINDOWS", False)
    assert not vpn_local.used(cfg)


@pytest.mark.parametrize("name", ["windows", "mac"])
def test_without_its_programs_connecting_falls_back_to_the_helper_and_says_why(windows, monkeypatch, name):
    system(monkeypatch, name)
    (windows / "openconnect.exe").unlink()
    s, lines = session()
    assert type(s.vpn) is vpn_helper.HelperVpn and not s.vpn.vpn_only
    monkeypatch.setattr(vpn_helper.HelperVpn, "is_active", lambda self: False)
    monkeypatch.setattr(vpn_helper.HelperVpn, "ensure_profile", lambda self: (_ for _ in ()).throw(VpnError("stop")))
    monkeypatch.setattr("hpc_hub.connect.session.reachable", lambda host, port, timeout=3.0: True)
    with pytest.raises(VpnError, match="stop"):
        s._bring_up_vpn(Login("jdoe", "pw"), "token")
    assert f"HPC Hub's own VPN can't run here ({windows / 'openconnect.exe'} not found), so the system's VPN " \
           "connects" in lines


@pytest.mark.parametrize("name", ["windows", "mac"])
def test_vpn_only_uses_the_helper_on_windows_and_macos(windows, monkeypatch, name):
    """VPN only is strictly for the whole computer (the helper on Windows and macOS); Connect uses LocalVpn."""
    system(monkeypatch, name)
    s, _ = session(vpn_only=False)
    assert vpn_local.is_local(s.vpn)
    s, _ = session(vpn_only=True)
    assert type(s.vpn) is vpn_helper.HelperVpn and s.vpn.vpn_only


@pytest.mark.parametrize("name", ["windows", "mac"])
def test_after_a_restart_vpn_only_from_before_is_picked_up_on_the_helper(windows, monkeypatch, name):
    """Owner's screenshot, 2026-12-03 (Windows, 0.2.8): after an update the card said "VPN only" with Disconnect,
    for HPC Hub's own VPN still up without its SSH login. Only a real VPN only (on the helper) is that."""
    from hpc_hub.connect.session import State
    system(monkeypatch, name)
    up = {"own": False, "helper": True}
    monkeypatch.setattr(vpn_local.LocalVpn, "is_active", lambda self: up["own"])
    monkeypatch.setattr(vpn_helper.HelperVpn, "is_active", lambda self: up["helper"])
    s, _ = session()
    s.adopt("")
    assert (s.state, s.vpn_only, s.vpn_used) == (State.CONNECTED, True, True)
    assert type(s.vpn) is vpn_helper.HelperVpn
    up.update(own=True, helper=False)  # HPC Hub's own VPN without its SSH login, not noted as VPN only: Connect's
    s, lines = session()
    s.adopt("")
    assert s.state == State.DISCONNECTED and not s.vpn_only
    assert "HPC Hub's own VPN is still up from before; Connect uses it" in lines


def test_not_now_at_the_helpers_prompt_means_no_vpn_only_this_time(windows, monkeypatch):
    """Nothing else changes: no setting is saved, and Connect still uses HPC Hub's own VPN."""
    system(monkeypatch, "mac")
    monkeypatch.setattr(vpn_helper, "standard_user", lambda: False)
    monkeypatch.setattr(vpn_helper.HelperVpn, "is_active", lambda self: False)
    monkeypatch.setattr("hpc_hub.connect.session.reachable", lambda host, port, timeout=3.0: True)
    asked: list[str] = []
    s, _ = session(vpn_only=True)
    s._confirm = lambda title, text: asked.append(text) or False
    with pytest.raises(VpnError) as e:
        s._bring_up_vpn(Login("jdoe", "pw"), "token")
    assert asked == [t("backend.vpn.askVpnOnly", system="macOS") + " " + vpn_helper.prompt_note()]
    assert str(e.value) == t("backend.vpn.vpnOnlyNeedsHelper")
    assert "VPN only needs the VPN helper" in str(e.value)
    assert not config.APP_FILE.exists()
    s.vpn_only = False
    assert vpn_local.is_local(s.vpn)


def test_vpn_only_without_an_administrator_says_what_it_needs(windows, monkeypatch):
    system(monkeypatch, "windows")
    monkeypatch.setattr(vpn_helper, "WINDOWS", True)
    monkeypatch.setattr(vpn_helper, "standard_user", lambda: True)
    vpn = vpn_helper.HelperVpn(cluster("vpn.example.edu"), print, lambda title, text: False, vpn_only=True)
    with pytest.raises(VpnError) as e:
        vpn.ensure_profile()
    assert str(e.value) == t("backend.vpn.vpnOnlyNeedsHelperNoAdmin", ways=vpn_helper.NO_ADMIN)

    def refused(hosts, **more):
        raise VpnError("Windows said no")

    monkeypatch.setattr(vpn_helper, "install", refused)
    vpn = vpn_helper.HelperVpn(cluster("vpn.example.edu"), print, lambda title, text: True, vpn_only=True)
    with pytest.raises(VpnError) as e:
        vpn.ensure_profile()
    assert str(e.value).startswith("Windows said no. VPN only needs the VPN helper, which an administrator allows")
    monkeypatch.setattr(vpn_helper, "standard_user", lambda: False)
    with pytest.raises(VpnError) as e:
        vpn.ensure_profile()
    assert str(e.value) == t("backend.vpn.vpnOnlyInstallFailed", error="Windows said no")


def test_the_old_vpn_only_refusal_and_the_switch_are_gone():
    import hpc_hub.connect.session as session_mod
    words = json.loads((Path(vpn_local.__file__).parents[1] / "locales" / "en.json").read_text(encoding="utf-8"))
    assert "onlyHpcHub" not in words["backend"]["vpn"] and "askOrOwn" not in words["backend"]["vpn"]
    assert not hasattr(vpn_local, "ONLY_HPC_HUB") and not hasattr(vpn_local, "choose")
    assert not hasattr(vpn_helper, "UseOwnVpn")
    assert "ONLY_HPC_HUB" not in Path(session_mod.__file__).read_text(encoding="utf-8")
    assert "VPN without administrator" not in json.dumps(words)


def test_the_forwarder_is_quoted_for_windows(windows, tmp_path, monkeypatch):
    monkeypatch.setattr(vpn_local, "WINDOWS", True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    vpn = vpn_local.LocalVpn(cluster("vpn.example.edu"), print)
    vpn.ocproxy = r"C:\Users\jdoe\AppData\Local\HPC Hub\vpn\hpc-hub-vpn-tunnel.exe"
    script = vpn.script(52011)
    assert script.startswith('"C:\\Users\\jdoe\\AppData\\Local\\HPC Hub\\vpn\\hpc-hub-vpn-tunnel.exe" -L '
                             "52011:login.example.edu:22 -k 30 --pid-file ")


def test_no_cluster_vpn_no_vpn(windows, monkeypatch):
    cfg = cluster("vpn.example.edu")
    cfg.vpn.enabled = False
    assert not vpn_local.used(cfg)


def _ended(windows, tmp_path, monkeypatch, logout: bool) -> list[int]:
    """Stop a make-believe Windows tunnel (openconnect 11, forwarder 22): which pids were ended, in order."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir(exist_ok=True)
    vpn = vpn_local.LocalVpn(cluster("vpn.example.edu"), print)
    vpn._pid_file().write_text("22")
    alive = {11, 22}
    ended: list[int] = []

    def kill(pid, sig):
        ended.append(pid)
        alive.discard(pid)
        if pid == 22:
            alive.discard(11)  # its pipe closed: openconnect logs out and exits

    monkeypatch.setattr(vpn_local.os, "kill", kill)
    monkeypatch.setattr(vpn_local, "_ours", lambda pid, name: pid in alive)
    monkeypatch.setattr(vpn_local.LocalVpn, "_running", lambda self, pid: pid in alive)
    (vpn._stop if logout else vpn._drop)(11, None)
    assert not vpn._pid_file().exists()
    return ended


def test_on_windows_down_ends_the_forwarder_so_openconnect_logs_out(windows, tmp_path, monkeypatch):
    assert _ended(windows, tmp_path, monkeypatch, logout=True) == [22]


def test_on_windows_a_dead_tunnel_ends_openconnect_first_so_it_keeps_its_sign_in(windows, tmp_path, monkeypatch):
    assert _ended(windows, tmp_path, monkeypatch, logout=False) == [11, 22]


@real
def test_a_tunnel_started_again_keeps_its_sign_in(server):
    """resume (a tunnel up but carrying nothing): openconnect ends without logging out, and a new one connects
    with the same sign-in, so nothing is asked again."""
    lines: list[str] = []
    gateway = f"vpn.example.edu:{server.port}"
    vpn = vpn_local.LocalVpn(cluster(gateway), lines.append)
    vpn.up({"COOKIE": COOKIE, "HOST": gateway, "FINGERPRINT": server.pin, "RESOLVE": "vpn.example.edu:127.0.0.1"})
    assert vpn.resume(), lines[-5:]
    assert server.seen == ["tunnel", "tunnel"], "the first one logged out"
    port = tunnels.local_port("login.example.edu", 22)
    assert _greeting(port) == b"SSH-2.0-far-side\r\n"
    assert not any(COOKIE in line for line in lines)
    vpn.down()


@real
def test_a_tunnel_from_an_earlier_window_that_cant_be_resumed_logs_out(server):
    """The next window has no sign-in of its own to start the VPN again with (it lived in the old one's memory):
    resume ends it with a logout, so the gateway frees that session before the new sign-in (2026-12-06)."""
    lines: list[str] = []
    gateway = f"vpn.example.edu:{server.port}"
    vpn = vpn_local.LocalVpn(cluster(gateway), lines.append)
    vpn.up({"COOKIE": COOKIE, "HOST": gateway, "FINGERPRINT": server.pin, "RESOLVE": "vpn.example.edu:127.0.0.1"})
    assert vpn_android._read_state("wulver").get("since"), "the note says when its openconnect started"
    vpn_android._started.clear()
    vpn_android._signed.clear()  # the next window
    nxt = vpn_local.LocalVpn(cluster(gateway), lines.append)
    assert nxt.is_active()
    assert not nxt.resume()
    deadline = time.monotonic() + 30
    while "bye" not in server.seen and time.monotonic() < deadline:
        time.sleep(0.1)
    assert server.seen == ["tunnel", "bye"], server.seen
    assert not nxt.is_active() and vpn_android._read_state("wulver") is None


# -- Linux (2026-12-01): NetworkManager's VPN signs out whenever the laptop sleeps, so Duo every morning --------

@pytest.fixture
def linux(tmp_path, monkeypatch):
    """A Linux of make-believe: HPC Hub ships only the tunnel; openconnect is the computer's."""
    resources = tmp_path / "res"
    (resources / "vpn").mkdir(parents=True)
    (resources / "vpn" / "hpc-hub-vpn-tunnel").write_text("")
    system = tmp_path / "usr-bin-openconnect"
    system.write_text("")
    monkeypatch.delenv("HPC_HUB_VPN_DIR", raising=False)
    monkeypatch.setenv("HPC_HUB_RESOURCES", str(resources))
    for name, on in (("WINDOWS", False), ("MAC", False), ("LINUX", True)):
        monkeypatch.setattr(vpn_local, name, on)
    monkeypatch.setattr(vpn_local, "OPENCONNECT", "openconnect")
    monkeypatch.setattr(vpn_local, "TUNNEL", "hpc-hub-vpn-tunnel")
    monkeypatch.setattr(vpn_local, "system_openconnect", lambda: system)
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: False)  # Linux has no VPN helper (tests run anywhere)
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    return resources, system


def test_linux_uses_hpc_hubs_own_vpn_with_the_computers_openconnect(linux):
    resources, system = linux
    assert vpn_local.programs() == (system, resources / "vpn" / "hpc-hub-vpn-tunnel")
    assert vpn_local.used(cluster("vpn.example.edu"))  # it stays signed in while the laptop sleeps


def test_linux_keeps_networkmanagers_vpn_only_if_something_is_missing(linux, monkeypatch):
    resources, _ = linux
    cfg = cluster("vpn.example.edu")
    config.APP_FILE.write_text('[app]\nvpn_mode = "helper"\n')  # an older HPC Hub's switch, turned off
    assert vpn_local.used(cfg)
    monkeypatch.setattr(vpn_local, "system_openconnect", lambda: None)
    assert not vpn_local.used(cfg)  # no openconnect on this computer
    monkeypatch.setattr(vpn_local, "system_openconnect", lambda: linux[1])
    (resources / "vpn" / "hpc-hub-vpn-tunnel").unlink()
    assert not vpn_local.used(cfg)  # an older HPC Hub without the tunnel
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.connect.vpn import Vpn
    s = ClusterSession(cfg, None, SimpleNamespace(state_changed=print, log=print))
    assert type(s.vpn) is Vpn


def test_linux_vpn_only_is_networkmanagers(linux):
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.connect.vpn import Vpn
    s = ClusterSession(cluster("vpn.example.edu"), None, SimpleNamespace(state_changed=print, log=print))
    assert vpn_local.is_local(s.vpn)
    s.vpn_only = True  # VPN only is strictly for the whole computer (NetworkManager on Linux)
    assert type(s.vpn) is Vpn


def test_openconnect_keeps_trying_to_get_back_in_after_the_laptop_wakes(linux):
    vpn = vpn_local.LocalVpn(cluster("vpn.example.edu"), print)
    i = vpn.extra_args.index("--reconnect-timeout")
    assert int(vpn.extra_args[i + 1]) >= 1800  # openconnect's default is 5 minutes


def test_closing_hpc_hub_leaves_the_vpn_up_for_the_next_one(monkeypatch):
    stopped = []
    monkeypatch.setattr(vpn_android, "_started", {"wulver": SimpleNamespace(poll=lambda: None, pid=11)})
    monkeypatch.setattr(vpn_android, "_stoppers", {"wulver": lambda pid, proc: stopped.append(pid)})
    monkeypatch.setattr(vpn_android.sys, "platform", "linux")
    vpn_android._stop_all()
    assert stopped == []  # picked up again when HPC Hub opens, with no new sign-in
    monkeypatch.setattr(vpn_android.sys, "platform", "android")
    vpn_android._stop_all()
    assert stopped == [11]  # the phone app takes its tunnels with it


@real
def test_after_the_network_drops_the_vpn_and_the_ssh_through_it_go_on_without_a_new_sign_in(server):
    """Owner, 2026-12-01: "when she connects again it won't ask Duo". The network goes away under the VPN (the
    laptop slept); openconnect gets back in with the sign-in it has, and the connection to the cluster that was
    open through it carries on: no new VPN sign-in, no new SSH login, so no Duo."""
    server.keep_far = True
    lines: list[str] = []
    gateway = f"vpn.example.edu:{server.port}"
    vpn = vpn_local.LocalVpn(cluster(gateway), lines.append)
    vpn.up({"COOKIE": COOKIE, "HOST": gateway, "FINGERPRINT": server.pin, "RESOLVE": "vpn.example.edu:127.0.0.1"})
    port = tunnels.local_port("login.example.edu", 22)
    with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
        f = c.makefile("rwb")
        assert f.readline() == b"SSH-2.0-far-side\r\n"
        f.write(b"before\n")
        f.flush()
        assert f.readline() == b"before\n"

        server.drop()
        deadline = time.monotonic() + 30
        while server.seen.count("tunnel") < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert server.seen.count("tunnel") == 2, f"openconnect didn't get back in: {server.seen} {lines[-5:]}"
        assert "bye" not in server.seen and vpn.is_active()

        f.write(b"after\n")  # the same connection, as an SSH login would be
        f.flush()
        assert f.readline() == b"after\n"
    assert tunnels.local_port("login.example.edu", 22) == port
    vpn.down()


_START_AND_QUIT = """
import json, sys
from hpc_hub.connect import vpn_local
from hpc_hub.core.config import ClusterConfig
cfg = ClusterConfig(id="wulver", name="Wulver", host="login.example.edu")
cfg.vpn.enabled = True
cfg.vpn.gateway = sys.argv[1]
vpn_local.LocalVpn(cfg, print).up(json.loads(sys.argv[2]))
"""  # then HPC Hub quits, as closing its window does: the VPN stays for the next one


@real
@pytest.mark.skipif(sys.platform == "win32", reason="SIGPIPE: Linux and macOS")
def test_the_vpn_outlives_the_hpc_hub_that_started_it_when_the_network_drops(server):
    """Owner, 2026-12-02: "the vpn still not persistent, I want vpn work for days". HPC Hub started the VPN, then
    was closed and opened again (it was, three times that night); the laptop slept and on waking openconnect's
    first "reconnecting" line went down a pipe nobody read any more, and SIGPIPE ended it (and the tunnel, whose
    eprintln! panics on a closed stderr). Their messages go to a file now, which outlives HPC Hub."""
    server.keep_far = True
    gateway = f"vpn.example.edu:{server.port}"
    auth = {"COOKIE": COOKIE, "HOST": gateway, "FINGERPRINT": server.pin, "RESOLVE": "vpn.example.edu:127.0.0.1"}
    subprocess.run([sys.executable, "-c", _START_AND_QUIT, gateway, json.dumps(auth)], cwd=ROOT, check=True,
                   timeout=90, capture_output=True)
    state = vpn_android._read_state("wulver")
    assert state, "the VPN didn't come up"
    vpn = vpn_local.LocalVpn(cluster(gateway), print)
    try:
        assert vpn.is_active()
        server.drop()  # the laptop slept: openconnect has something to say now
        deadline = time.monotonic() + 30
        while server.seen.count("tunnel") < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert server.seen.count("tunnel") == 2, f"openconnect didn't get back in: {server.seen}"
        time.sleep(1)
        assert vpn.is_active(), "openconnect ended once HPC Hub was gone"
        said, deadline = b"", time.monotonic() + 30
        while not said and time.monotonic() < deadline:  # back in, it may need a moment before it carries again
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", state["port"]), timeout=30) as c:
                said = c.makefile("rb").readline()
            time.sleep(0.2)
        assert said == b"SSH-2.0-far-side\r\n"
        said = vpn.messages_file().read_text()
        assert said.strip() and COOKIE not in said
    finally:
        vpn.down()


@pytest.fixture
def messages(tmp_path, monkeypatch):
    """HPC Hub's own VPN with a stand-in for openconnect: a Python that says a few lines on stderr."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    lines: list[str] = []
    return vpn_local.LocalVpn(cluster("vpn.example.edu"), lines.append), lines


def _says(*words: str, code: int = 0) -> list[str]:
    return [sys.executable, "-c", f"import sys; sys.stderr.write({chr(10).join(words)!r} + '\\n'); sys.exit({code})"]


def test_the_vpns_messages_go_to_a_file_not_a_pipe_to_hpc_hub(messages):
    vpn, _ = messages
    proc = vpn._spawn(_says("Connected as 10.0.0.2"))
    proc.wait(30)
    assert proc.stderr is None  # nothing of HPC Hub's for openconnect to write into, so HPC Hub may close
    assert vpn.messages_file().read_text().strip() == "Connected as 10.0.0.2"
    if sys.platform != "win32":
        assert vpn.messages_file().stat().st_mode & 0o077 == 0  # yours alone


def test_hpc_hub_still_logs_them_and_knows_the_last_words(messages):
    vpn, lines = messages
    last: list[str] = []
    proc = vpn._spawn(_says("POST https://vpn.example.edu/", "Cookie was rejected by server", code=1))
    vpn._pump(proc, last)  # returns once openconnect has ended and every line is read
    assert lines == ["vpn: POST https://vpn.example.edu/", "vpn: Cookie was rejected by server",
                     "vpn: openconnect ended (exit code 1)"]  # its end is said too (2026-12-06)
    assert last == ["Cookie was rejected by server"]  # what the card says when the VPN didn't come up


def test_each_start_has_a_fresh_file(messages):
    vpn, _ = messages
    vpn._spawn(_says("first")).wait(30)
    vpn._spawn(_says("second")).wait(30)
    assert vpn.messages_file().read_text().strip() == "second"


def test_the_phone_keeps_its_pipe(tmp_path, monkeypatch):
    """Android ends its tunnels with the app (_stop_all), so there the pipe can't outlive its reader."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    vpn = vpn_android.AndroidVpn(cluster("vpn.example.edu"), print)
    proc = vpn._spawn(_says("hello"))
    assert proc.stderr is not None
    proc.communicate(timeout=30)


# -- the VPN runs from a copy of its own, so it outlives the window and an update -----------------------------
# 2026-12-06: on Linux the forwarder ran from the AppImage's mount, which goes when the window closes: it died
# (SIGBUS), the VPN left up for the next window carried nothing, and that window signed in again (Duo) beside it.
# Windows' installer had to stop the VPN on each update (a running program can't be replaced), and macOS replaces
# the app under it. Owner: "on windows and mac os be same as linux".

def _app(tmp_path, monkeypatch, version: bytes = b"v1"):
    """An installed app's vpn folder, as each system ships it: openconnect in a folder of its own (its libraries and
    certificates beside it), the forwarder next to that folder."""
    res = tmp_path / "HPC Hub"
    vpn = res / "vpn"
    (vpn / "openconnect" / "lib").mkdir(parents=True, exist_ok=True)
    oc = vpn / "openconnect" / vpn_local.OPENCONNECT
    oc.write_bytes(b"openconnect " + version)
    (vpn / "openconnect" / "lib" / "libgnutls.dylib").write_bytes(b"lib " + version)
    (vpn / "openconnect" / "cert.pem").write_bytes(b"certs")
    tunnel = vpn / vpn_local.TUNNEL
    tunnel.write_bytes(b"tunnel " + version)
    for f in (oc, tunnel):
        f.chmod(0o755)
    monkeypatch.setenv("HPC_HUB_RESOURCES", str(res))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    vpn_local._made.clear()
    return res, oc, tunnel


def test_the_vpn_programs_run_from_a_copy_outside_the_app(tmp_path, monkeypatch):
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    oc2, tunnel2 = vpn_local.lasting(oc, tunnel)
    assert res not in oc2.parents and res not in tunnel2.parents
    assert (oc2.read_bytes(), tunnel2.read_bytes()) == (b"openconnect v1", b"tunnel v1")
    assert oc2.with_name("cert.pem").read_bytes() == b"certs"  # macOS: its certificate list
    assert (oc2.parent / "lib" / "libgnutls.dylib").is_file()  # macOS: @executable_path/lib; Windows: its DLLs
    assert (oc2.name, tunnel2.name) == (vpn_local.OPENCONNECT, vpn_local.TUNNEL)  # a stale one is found by name
    if os.name != "nt":
        assert os.access(oc2, os.X_OK) and os.access(tunnel2, os.X_OK)
    assert vpn_local.lasting(oc, tunnel) == (oc2, tunnel2)  # the same copy next time


def test_windows_vpn_copies_live_outside_the_install_folder(tmp_path, monkeypatch):
    """Windows NSIS installs into %LOCALAPPDATA%\\HPC Hub and kills every running process inside it on update;
    lasting copies must live outside that folder so updates leave the VPN running."""
    monkeypatch.setattr(vpn_local, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    instdir = tmp_path / "HPC Hub"
    copies = vpn_local._copies()
    assert instdir not in copies.parents and copies != instdir
    assert copies == tmp_path / "local.hpchub.HpcHub" / "vpn"


def test_linux_copies_only_the_forwarder_as_openconnect_is_the_computers(tmp_path, monkeypatch):
    _, _, tunnel = _app(tmp_path, monkeypatch)
    system = Path("/usr/bin/openconnect")
    oc2, tunnel2 = vpn_local.lasting(system, tunnel)
    assert oc2 == system and tunnel2.read_bytes() == b"tunnel v1"
    assert not (tunnel2.parent / "openconnect").exists()


def test_an_update_gets_its_own_copy_and_leaves_the_running_one(tmp_path, monkeypatch):
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    old = vpn_local.lasting(oc, tunnel)
    _app(tmp_path, monkeypatch, b"v2")  # the installer put the new version in place
    new = vpn_local.lasting(oc, tunnel)
    assert new[1] != old[1] and new[1].read_bytes() == b"tunnel v2"
    assert old[1].read_bytes() == b"tunnel v1"  # a VPN from before the update may still run from it


def test_a_copy_unused_for_a_week_goes(tmp_path, monkeypatch):
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    old = vpn_local.lasting(oc, tunnel)[1].parent
    week = time.time() - (vpn_local.KEEP_DAYS + 1) * 86400
    os.utime(old / vpn_local.DONE, (week, week))
    half = old.parent / ".0123456789abcdef.123"
    half.mkdir()
    os.utime(half, (time.time() - 2 * 86400,) * 2)
    _app(tmp_path, monkeypatch, b"v2")
    vpn_local.lasting(oc, tunnel)
    assert not old.exists() and not half.exists()


def _windows_app(tmp_path, monkeypatch, version: bytes = b"v1"):
    """The same, installed where Windows' installer puts it: %LOCALAPPDATA%\\HPC Hub, whose vpn folder is also where
    the copies go."""
    monkeypatch.setattr(vpn_local, "LINUX", False)  # the openconnect that ships is the only one
    monkeypatch.setattr(vpn_local, "_copies", lambda: tmp_path / "HPC Hub" / "vpn")
    return _app(tmp_path, monkeypatch, version)


def _aged(folder: Path, days: float) -> None:
    when = time.time() - days * 86400
    os.utime(folder, (when, when))


def test_windows_the_installed_apps_own_openconnect_is_never_tidied_away(tmp_path, monkeypatch):
    """2026-12-11 report: a day after each install the tidying took the app's vpn\\openconnect for half a copy and
    deleted it, so Connect asked for the VPN helper, and saying no to that left no way in."""
    res, oc, tunnel = _windows_app(tmp_path, monkeypatch)
    _aged(res / "vpn" / "openconnect", 30)
    copy = vpn_local.lasting(oc, tunnel)
    assert oc.read_bytes() == b"openconnect v1" and oc.with_name("cert.pem").is_file()
    assert vpn_local.programs() == (oc, tunnel)
    assert copy[0] != oc and copy[0].is_file()


def test_only_folders_named_as_a_copy_are_tidied(tmp_path, monkeypatch):
    res, oc, tunnel = _windows_app(tmp_path, monkeypatch)
    for name in ("notes", ".hidden", ".abc.123", "0123456789abcdeg"):
        (res / "vpn" / name).mkdir()
        _aged(res / "vpn" / name, 30)
    vpn_local.lasting(oc, tunnel)
    assert all((res / "vpn" / name).is_dir() for name in ("notes", ".hidden", ".abc.123", "0123456789abcdeg"))


def test_with_the_apps_openconnect_gone_the_last_copy_runs(tmp_path, monkeypatch):
    """A computer it was already deleted on: a quick fix brings no programs, the copy still has them."""
    res, oc, tunnel = _windows_app(tmp_path, monkeypatch)
    copy = vpn_local.lasting(oc, tunnel)
    shutil.rmtree(oc.parent)
    vpn_local._made.clear()  # HPC Hub started again
    assert vpn_local.programs() == copy
    assert vpn_local.lasting(*copy) == copy  # no copy of the copy


def test_the_newest_whole_copy_is_the_one_that_runs(tmp_path, monkeypatch):
    res, oc, tunnel = _windows_app(tmp_path, monkeypatch)
    old = vpn_local.lasting(oc, tunnel)
    _aged(old[1].parent / vpn_local.DONE, 2)
    _windows_app(tmp_path, monkeypatch, b"v2")
    new = vpn_local.lasting(oc, tunnel)
    half = res / "vpn" / "fedcba9876543210"  # never finished
    shutil.copytree(new[1].parent, half)
    (half / vpn_local.DONE).unlink()
    shutil.rmtree(oc.parent)
    assert vpn_local.programs() == new != old


def test_with_no_whole_copy_there_is_still_no_vpn_and_the_log_says_why(tmp_path, monkeypatch):
    _, oc, _ = _windows_app(tmp_path, monkeypatch)
    monkeypatch.setattr(vpn_local, "MAC", True)  # a system with programs of its own, wherever this runs
    shutil.rmtree(oc.parent)
    assert vpn_local.programs() is None
    assert str(oc) in vpn_local.missing()


def test_when_it_cant_be_copied_the_vpn_starts_from_the_app(tmp_path, monkeypatch):
    _, oc, tunnel = _app(tmp_path, monkeypatch)
    (tmp_path / "data").write_text("a file, not a folder")
    assert vpn_local.lasting(oc, tunnel) == (oc, tunnel)


def test_the_installed_apps_vpn_starts_from_the_copy(tmp_path, monkeypatch):
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    monkeypatch.setattr(vpn_local, "programs", lambda: (oc, tunnel))
    vpn = vpn_local.LocalVpn(cluster("vpn.example.edu"), print)
    assert (vpn.openconnect, vpn.ocproxy) == tuple(map(str, vpn_local.lasting(oc, tunnel)))
    assert str(res) not in vpn.script(4022) and str(res) not in " ".join(vpn.extra_args)


def test_with_its_programs_gone_a_window_still_knows_the_vpn_running_by_its_name(monkeypatch):
    """The next window found the app's folder gone and named openconnect without .exe, so on Windows the VPN running
    as openconnect.exe wasn't its: it wasn't picked up (CI, Windows, 2026-12-06)."""
    monkeypatch.setattr(vpn_local, "programs", lambda: None)
    monkeypatch.setattr(vpn_local, "OPENCONNECT", "openconnect.exe")  # Windows' name, on every system
    vpn = vpn_local.LocalVpn(cluster("vpn.example.edu"), print)
    assert (Path(vpn.openconnect).name, vpn.ocproxy) == (vpn_local.OPENCONNECT, vpn_local.TUNNEL)
    monkeypatch.setattr(vpn_local, "image", lambda pid: vpn_local.OPENCONNECT)
    assert vpn._running(4242)


def test_a_developers_or_tests_programs_stay_where_they_are(tmp_path, monkeypatch):
    _, oc, tunnel = _app(tmp_path, monkeypatch)
    monkeypatch.delenv("HPC_HUB_RESOURCES")
    monkeypatch.setattr(vpn_local, "programs", lambda: (oc, tunnel))
    assert vpn_local.LocalVpn(cluster("vpn.example.edu"), print).ocproxy == str(tunnel)


@real
def test_the_vpn_outlives_the_apps_folder_and_the_next_window_takes_it_up(server, monkeypatch):
    """End to end, as an update does it: the VPN starts from the installed app's programs, the app's folder is then
    taken away (Windows can't, while a program runs from it), and the connection still carries; the next window
    finds the VPN up and uses it, with no new sign-in."""
    folder = Path(os.environ["HPC_HUB_VPN_DIR"])
    monkeypatch.setenv("HPC_HUB_RESOURCES", str(folder.parent))  # its programs are the installed app's
    gateway = f"vpn.example.edu:{server.port}"
    vpn = vpn_local.LocalVpn(cluster(gateway), print)
    assert folder not in Path(vpn.ocproxy).parents  # a copy of its own
    vpn.up({"COOKIE": COOKIE, "HOST": gateway, "FINGERPRINT": server.pin, "RESOLVE": "vpn.example.edu:127.0.0.1"})
    port = tunnels.local_port("login.example.edu", 22)

    gone = folder.with_name("vpn-before-the-update")
    folder.rename(gone)  # fails on Windows while openconnect or the forwarder runs from it
    shutil.rmtree(gone)
    with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
        f = c.makefile("rwb")
        assert f.readline() == b"SSH-2.0-far-side\r\n"
        f.write(b"after the update\n")
        f.flush()
        assert f.readline() == b"after the update\n"

    vpn_android._started.clear()  # the next window: a new backend, which started nothing itself
    nxt = vpn_local.LocalVpn(cluster(gateway), print)
    try:
        assert nxt.is_active() and tunnels.local_port("login.example.edu", 22) == port
        assert server.seen == ["tunnel"]  # one sign-in, no second
    finally:
        nxt.down()  # by its note, as Disconnect in the next window does


# -- a copy is checked again before it runs (the keeper's copy always was: ssh_keeper._copy_ok) ----------------

def test_a_copy_changed_after_it_was_made_is_made_again(tmp_path, monkeypatch):
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    oc2, tunnel2 = vpn_local.lasting(oc, tunnel)
    oc2.write_bytes(b"something else")
    assert vpn_local.lasting(oc, tunnel) == (oc2, tunnel2) and oc2.read_bytes() == b"openconnect v1"
    vpn_local._made.clear()  # HPC Hub started again
    (oc2.parent / "lib" / "libgnutls.dylib").write_bytes(b"another library")
    assert vpn_local.lasting(oc, tunnel) == (oc2, tunnel2)
    assert (oc2.parent / "lib" / "libgnutls.dylib").read_bytes() == b"lib v1"


def test_a_changed_copy_is_not_the_last_copy_that_runs(tmp_path, monkeypatch):
    res, oc, tunnel = _windows_app(tmp_path, monkeypatch)
    copy = vpn_local.lasting(oc, tunnel)
    shutil.rmtree(oc.parent)
    vpn_local._made.clear()
    copy[0].write_bytes(b"something else")
    assert vpn_local.programs() is None


@pytest.mark.skipif(os.name == "nt", reason="a script stands in for openconnect")
def test_the_copy_is_checked_again_right_before_openconnect_runs(tmp_path, monkeypatch):
    from hpc_hub.connect import vpn as vpn_mod
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    cfg = ClusterConfig(id="t", name="Test", host="fake")
    cfg.vpn.gateway = "vpn.example.edu"
    v = vpn_local.LocalVpn(cfg, lambda line: None)
    assert res not in Path(v.openconnect).parents
    Path(v.openconnect).write_bytes(b"something else")  # after the window started
    ran = []
    monkeypatch.setattr(vpn_mod, "run_interactive", lambda argv, *a, **k: (ran.append(Path(argv[0]).read_bytes()),
                                                                           (1, [], []))[1])
    with pytest.raises(vpn_mod.VpnError):
        v.authenticate("jdoe", "pw", ask=lambda p: None, on_duo=lambda: None)
    assert ran == [b"openconnect v1"]
    Path(v.ocproxy).write_bytes(b"another forwarder")
    spawned = []
    monkeypatch.setattr(vpn_local.LocalVpn, "_spawn", lambda self, argv: spawned.append(argv) or (_ for _ in ()).throw(
        vpn_mod.VpnError("stop here")))
    with pytest.raises(vpn_mod.VpnError, match="stop here"):
        v.up({"COOKIE": "c", "HOST": "vpn.example.edu", "FINGERPRINT": PIN})
    assert Path(v.ocproxy).read_bytes() == b"tunnel v1"


@pytest.mark.skipif(os.name == "nt", reason="a script stands in for openconnect")
def test_a_changed_copy_without_its_done_mark_is_still_made_again(tmp_path, monkeypatch):
    """Whether a folder is one of HPC Hub's copies is said by where it is (in the copies folder), not by the mark
    inside it: a copy changed and its mark taken away is made again too, before openconnect runs."""
    from hpc_hub.connect import vpn as vpn_mod
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    cfg = ClusterConfig(id="t", name="Test", host="fake")
    cfg.vpn.gateway = "vpn.example.edu"
    v = vpn_local.LocalVpn(cfg, lambda line: None)
    home = Path(v.openconnect).parent.parent
    assert home.parent == vpn_local._copies()
    Path(v.openconnect).write_bytes(b"something else")
    (home / vpn_local.DONE).unlink()
    ran = []
    monkeypatch.setattr(vpn_mod, "run_interactive", lambda argv, *a, **k: (ran.append(Path(argv[0]).read_bytes()),
                                                                           (1, [], []))[1])
    with pytest.raises(vpn_mod.VpnError):
        v.authenticate("jdoe", "pw", ask=lambda p: None, on_duo=lambda: None)
    assert ran == [b"openconnect v1"]
    Path(v.ocproxy).write_bytes(b"another forwarder")
    (Path(v.ocproxy).parent / vpn_local.DONE).unlink()
    monkeypatch.setattr(vpn_local.LocalVpn, "_spawn", lambda self, argv: (_ for _ in ()).throw(
        vpn_mod.VpnError("stop here")))
    with pytest.raises(vpn_mod.VpnError, match="stop here"):
        v.up({"COOKIE": "c", "HOST": "vpn.example.edu", "FINGERPRINT": PIN})
    assert Path(v.ocproxy).read_bytes() == b"tunnel v1"


@pytest.mark.skipif(os.name == "nt", reason="a script stands in for openconnect")
def test_the_list_of_certificate_authorities_is_the_one_beside_the_openconnect_that_runs(tmp_path, monkeypatch):
    """A changed copy that can't be made again isn't used: the app's own programs run, with the app's own list, not
    the one in the changed copy."""
    from hpc_hub.connect import vpn as vpn_mod
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    cfg = ClusterConfig(id="t", name="Test", host="fake")
    cfg.vpn.gateway = "vpn.example.edu"
    v = vpn_local.LocalVpn(cfg, lambda line: None)
    copied = Path(v.openconnect)
    assert res not in copied.parents
    copied.with_name("cert.pem").write_bytes(b"another list")

    def full(files, tag):
        raise OSError("no space left")
    monkeypatch.setattr(vpn_local, "_copy", full)
    ran = []
    monkeypatch.setattr(vpn_mod, "run_interactive", lambda argv, *a, **k: (ran.append(argv), (1, [], []))[1])
    with pytest.raises(vpn_mod.VpnError):
        v.authenticate("jdoe", "pw", ask=lambda p: None, on_duo=lambda: None)
    argv, = ran
    assert argv[0] == str(oc) and argv[argv.index("--cafile") + 1] == str(oc.with_name("cert.pem"))
    assert argv.count("--cafile") == 1 and argv[argv.index("--reconnect-timeout") + 1] == str(vpn_local.RECONNECT)


@pytest.mark.skipif(os.name == "nt", reason="user ids and modes: %LOCALAPPDATA% is private to you")
def test_copies_under_a_folder_others_may_change_are_not_used(tmp_path, monkeypatch):
    """Whoever can change a folder above the copies can rename them and put others in their place, as with the
    keeper's copy: the programs then run from the app's folder, and the log says which folder and why."""
    res, oc, tunnel = _app(tmp_path, monkeypatch)
    copied = vpn_local.lasting(oc, tunnel)
    assert copied != (oc, tunnel)
    data = tmp_path / "data"
    said: list[str] = []
    data.chmod(0o777)
    try:
        vpn_local._made.clear()
        assert vpn_local.lasting(oc, tunnel, said.append) == (oc, tunnel)
        assert any(str(data) in line and "others" in line for line in said), said
        data.chmod(0o1777)  # sticky, as /tmp: no one else can rename what is yours in it
        vpn_local._made.clear()
        assert vpn_local.lasting(oc, tunnel) == copied
    finally:
        data.chmod(0o700)
