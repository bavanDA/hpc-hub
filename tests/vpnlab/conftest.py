"""Fixtures of the fake VPN lab (README.md). The lab runs only where it is asked for (HPC_HUB_VPNLAB=1, the VPN lab
workflow) on Linux with Docker: it starts nine containers. Anywhere else every test here is skipped, saying why."""

import os
import shlex
import shutil
import sys
import urllib.request
from pathlib import Path

import pytest

from hpc_hub.connect import vpn as vpn_mod
from hpc_hub.connect import vpn_android, vpn_local, vpn_sso
from hpc_hub.core.config import ClusterConfig

from .lab import HOSTS, Lab

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ASKED = os.environ.get("HPC_HUB_VPNLAB") == "1"  # CI asked for the lab: anything missing is a failure, not a skip


def _tunnel() -> Path | None:
    given = os.environ.get("HPC_HUB_TEST_TUNNEL")
    if given:
        return Path(given).resolve()
    for kind in ("release", "debug"):
        p = ROOT / "app" / "vpn-helper" / "target" / kind / "hpc-hub-vpn-tunnel"
        if p.is_file():
            return p
    return None


def _openconnect() -> str | None:
    return os.environ.get("HPC_HUB_TEST_OPENCONNECT") or shutil.which("openconnect") or next(
        (p for p in ("/usr/sbin/openconnect", "/usr/bin/openconnect") if os.path.isfile(p)), None)


def why_not() -> str:
    if not sys.platform.startswith("linux"):
        return "the VPN lab runs on Linux (Docker containers)"
    if not ASKED:
        return "the VPN lab starts containers: set HPC_HUB_VPNLAB=1 (its workflow, .github/workflows/vpn-lab.yml)"
    missing = [what for what, ok in (("docker", shutil.which("docker")), ("openconnect", _openconnect()),
                                     ("hpc-hub-vpn-tunnel (cargo build in app/vpn-helper)", _tunnel())) if not ok]
    if missing:
        return "the VPN lab needs " + ", ".join(missing)
    import socket
    wrong = []
    for name, ip in HOSTS.items():
        try:
            if socket.gethostbyname(name) != ip:
                wrong.append(name)
        except OSError:
            wrong.append(name)
    if wrong:
        return f"the lab's names aren't in /etc/hosts ({', '.join(wrong)}): python -m tests.vpnlab.lab hosts"
    return ""


@pytest.fixture(scope="session")
def vpn_lab(tmp_path_factory):
    why = why_not()
    if why:
        if ASKED:
            pytest.fail(why)
        pytest.skip(why)
    lab = Lab(tmp_path_factory.mktemp("vpnlab"))
    try:
        lab.start()
        yield lab
    finally:
        logs = os.environ.get("HPC_HUB_VPNLAB_LOGS")
        if logs:
            lab.save_logs(Path(logs))
        lab.stop()


@pytest.fixture
def lab(vpn_lab):
    vpn_lab.reset()
    yield vpn_lab
    vpn_android._stop_all(everywhere=True)  # the tunnels a test started end with it, signed out


class Hub:
    """HPC Hub on the laptop: its own VPN's programs (the computer's openconnect, the tunnel built from
    app/vpn-helper) in a folder of their own with the lab's certificate authority beside them, and the lab's
    browser in place of the sign-in window."""

    def __init__(self, lab: Lab, folder: Path, browser_log: Path):
        self.lab = lab
        self.folder = folder
        self.browser_log = browser_log
        self.sessions: list = []
        self.lines: list[str] = []

    def cluster(self, gateway: str = "vpn.example.edu", cid: str = "lab", **more) -> ClusterConfig:
        cfg = ClusterConfig(id=cid, name="Lab cluster", host="login.example.edu", port=22, org="Lab University",
                            request_node_on_connect=False, **more)
        cfg.vpn.enabled = True
        cfg.vpn.gateway = gateway
        return cfg

    def vpn(self, cfg: ClusterConfig) -> vpn_local.LocalVpn:
        return vpn_local.LocalVpn(cfg, self.lines.append)

    def browser_said(self) -> list[str]:
        try:
            return self.browser_log.read_text().splitlines()
        except OSError:
            return []


@pytest.fixture
def hub(lab, tmp_path, tmp_path_factory, monkeypatch):
    folder = tmp_path / "vpn"
    folder.mkdir()
    (folder / vpn_local.OPENCONNECT).symlink_to(_openconnect())
    (folder / vpn_local.TUNNEL).symlink_to(_tunnel())
    shutil.copy(lab.ca, folder / "cert.pem")  # openconnect's --cafile (vpn_local.LocalVpn)
    monkeypatch.setenv("HPC_HUB_VPN_DIR", str(folder))
    # short: SSH's control socket lives here, and a socket's path has at most 107 bytes
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path_factory.mktemp("run")))
    # the lab's certificate authority, as if it were in the system's store: vpn_sso's checks
    # (ssl.create_default_context), and its opener, made when it was imported
    monkeypatch.setenv("SSL_CERT_FILE", str(lab.ca))
    monkeypatch.setattr(vpn_sso, "_OPENER", urllib.request.build_opener(
        vpn_sso._KeepPostRedirect, urllib.request.HTTPSHandler(context=vpn_sso.tls_context())))
    monkeypatch.setenv("LAB_CA", str(lab.ca))
    browser_log = tmp_path / "browser.log"
    monkeypatch.setenv("LAB_BROWSER_LOG", str(browser_log))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sso = bin_dir / "hpc-hub-sso"  # the name the real window has (vpn.end_stale_sign_ins looks for it)
    sso.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(str(HERE / 'browser.py'))} "
                   '"$@"\n')
    sso.chmod(0o755)
    monkeypatch.setattr(vpn_local, "SSO_BIN", sso)
    monkeypatch.setattr(vpn_mod, "SSO_BIN", sso)
    h = Hub(lab, tmp_path, browser_log)
    yield h
    for s in h.sessions:
        s.close()
