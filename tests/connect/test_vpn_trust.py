"""Every openconnect that reaches a gateway checks its certificate against something HPC Hub chose: the sign-in
against the CA list that ships beside it (macOS: always, as its GnuTLS would otherwise read a file under
/opt/homebrew) or the computer's own store, and each tunnel against the server's pin from the sign-in."""

import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.connect import vpn, vpn_android, vpn_helper
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core import config

PIN = "pin-sha256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="  # as openconnect gives it: a SHA-256, in base64
AUTH = {"COOKIE": "webvpn=abc", "HOST": "vpn.example.edu", "FINGERPRINT": PIN,
        "RESOLVE": "vpn.example.edu:192.0.2.1"}


@pytest.fixture
def wulver():
    cfg = config.default_clusters()[0]
    cfg.vpn.enabled = True
    return cfg


def test_a_tunnel_needs_the_servers_pin(wulver):
    argv = vpn_android.tunnel_argv(wulver, AUTH, "/x/openconnect", "/x/forward", [])
    assert argv[argv.index("--servercert") + 1] == PIN
    no_pin = {k: v for k, v in AUTH.items() if k != "FINGERPRINT"}
    with pytest.raises(VpnError):
        vpn_android.tunnel_argv(wulver, no_pin, "/x/openconnect", "/x/forward", [])
    with pytest.raises(VpnError):
        vpn_android.tunnel_argv(wulver, {**AUTH, "FINGERPRINT": " "}, "/x/openconnect", "/x/forward", [])


def test_the_helper_is_asked_for_a_tunnel_only_with_the_servers_pin(wulver):
    assert vpn_helper.up_request(wulver, AUTH)["servercert"] == PIN
    with pytest.raises(VpnError):
        vpn_helper.up_request(wulver, {k: v for k, v in AUTH.items() if k != "FINGERPRINT"})


def test_the_shipped_openconnect_on_macos_always_gets_its_ca_list(tmp_path):
    exe = tmp_path / "openconnect"
    ca = tmp_path / "cert.pem"
    assert vpn.shipped_ca(str(exe), mac=True) == ["--cafile", str(ca)]  # even when the file is gone
    assert vpn.shipped_ca(str(exe), mac=False) == []  # the computer's store (Windows, Linux)
    assert vpn.shipped_ca("openconnect", mac=True) == []  # from PATH (run from source): its own settings
    ca.write_text("certs")
    assert vpn.shipped_ca(str(exe), mac=False) == ["--cafile", str(ca)]


def test_a_missing_ca_list_stops_a_tunnel_before_it_starts(wulver, tmp_path):
    with pytest.raises(VpnError, match="cert.pem"):
        vpn_android.tunnel_argv(wulver, AUTH, "/x/openconnect", "/x/forward", ["--cafile", str(tmp_path / "cert.pem")])


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for openconnect")
def test_a_missing_ca_list_stops_the_sign_in_before_openconnect_runs(tmp_path, wulver, monkeypatch):
    monkeypatch.setenv("HPC_HUB_RESOURCES", str(tmp_path))
    monkeypatch.setattr(vpn, "MAC", True)
    exe = tmp_path / "vpn" / "openconnect" / "openconnect"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\necho \"$@\" > \"$(dirname \"$0\")/args\"\necho COOKIE=abc\n")
    exe.chmod(0o755)
    v = vpn_helper.HelperVpn(wulver, lambda line: None, address=str(tmp_path / "none.sock"))
    with pytest.raises(VpnError, match="cert.pem"):
        v.authenticate("jdoe", "pw", ask=lambda p: None, on_duo=lambda: None)
    assert not (exe.parent / "args").exists(), "openconnect ran without a CA list"
    (exe.parent / "cert.pem").write_text("certs")
    v = vpn_helper.HelperVpn(wulver, lambda line: None, address=str(tmp_path / "none.sock"))
    v.authenticate("jdoe", "pw", ask=lambda p: None, on_duo=lambda: None)
    assert f"--cafile {exe.parent / 'cert.pem'}" in (exe.parent / "args").read_text()


@pytest.mark.parametrize("pin", ["pin-sha256:abc=", PIN[:-1], PIN + "A", PIN.replace("4", " "), "sha1:" + "a" * 40,
                                 "sha256:" + "a" * 63, PIN + ",sha256:" + "a" * 64, "--cafile=/tmp/x"])
def test_only_a_whole_pin_is_a_pin(wulver, pin):
    assert not vpn.is_server_pin(pin)
    with pytest.raises(VpnError):
        vpn_android.tunnel_argv(wulver, {**AUTH, "FINGERPRINT": pin}, "/x/openconnect", "/x/forward", [])
    with pytest.raises(VpnError):
        vpn_helper.up_request(wulver, {**AUTH, "FINGERPRINT": pin})


def test_a_whole_pin_is_one():
    assert vpn.is_server_pin(PIN) and vpn.is_server_pin("sha256:" + "0123456789abcdef" * 4)


@pytest.mark.parametrize("pin", [None, "", "pin-sha256:abc=", "sha1:" + "a" * 40])
def test_networkmanagers_tunnel_needs_the_servers_pin_too(wulver, monkeypatch, tmp_path, pin):
    asked = []

    def nmcli(self, *args, timeout=0):
        asked.append(open(args[-1], encoding="utf-8").read())
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(vpn, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn.Vpn, "_nmcli", nmcli)
    v = vpn.Vpn(wulver, lambda line: None)
    v.up(AUTH)
    assert len(asked) == 1 and f"vpn.secrets.gwcert:{PIN}\n" in asked[0]
    with pytest.raises(VpnError, match="pin"):
        v.up({k: x for k, x in {**AUTH, "FINGERPRINT": pin}.items() if x is not None})
    assert len(asked) == 1  # NetworkManager was not asked


def test_an_installed_helper_from_before_the_pin_check_is_replaced():
    rust = (Path(__file__).parents[2] / "app/vpn-helper/src/protocol.rs").read_text(encoding="utf-8")
    assert f'pub const VERSION: &str = "{vpn_helper.VERSION}";' in rust  # another version is installed again
    assert int(vpn_helper.VERSION) >= 4  # 2 took a request with no pin
