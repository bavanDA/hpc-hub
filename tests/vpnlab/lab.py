"""The VPN lab from the tests' side: makes the run's certificates and configs, starts and stops the containers
(compose.yml), and turns the fault switches. Also a command line, for CI and by hand:

    python -m tests.vpnlab.lab hosts          # the lines /etc/hosts needs (CI adds them with sudo)
    python -m tests.vpnlab.lab up | down
    python -m tests.vpnlab.lab logs DIR       # every container's log, for a failed run

Names and addresses are made up (example.edu); the user is jdoe with a password made for each run."""

import datetime
import json
import os
import secrets
import ssl
import string
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
USER = "jdoe"
PROJECT = "hpchub-vpnlab"
IMAGE = os.environ.get("LAB_IMAGE", "hpchub-vpnlab:latest")

# what the laptop's resolver says (/etc/hosts): login.example.edu is the off-campus face of the login node (campus22)
HOSTS = {
    "vpn.example.edu": "172.30.0.10",  # gw-a: ocserv, password and Duo over RADIUS
    "asa.example.edu": "172.30.0.12",  # asa.py: what a Cisco ASA does and ocserv doesn't
    "vpn4.example.edu": "172.30.0.14",  # gw-sso: ocserv, browser sign-in over OIDC (sso-v2)
    "idp.example.edu": "172.30.0.20",  # idp.py
    "duo.example.edu": "172.30.0.21",  # duo.py
    "login.example.edu": "172.30.0.22",  # campus22.py; on the campus DNS it is 10.20.0.11, the real sshd
}
CERT_NAMES = {"vpn": "vpn.example.edu", "vpn4": "vpn4.example.edu", "asa": "asa.example.edu",
              "idp": "idp.example.edu"}
GATEWAYS = ("gw-a", "gw-sso")


class LabError(Exception):
    pass


# -- certificates ----------------------------------------------------------------------------------------------

def make_certs(folder: Path) -> dict[str, str]:
    """A root and an intermediate made for this run, and a leaf for each lab name (with the intermediate after
    it, as servers send it). Returns each leaf's openconnect pin (pin-sha256:...)."""
    import base64
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)

    def name(cn: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "HPC Hub VPN lab"),
                          x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def build(subject, issuer, key, signer, ca: bool, sans: list[str] = ()):
        b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(hours=1))
             .not_valid_after(now + datetime.timedelta(days=7))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
        if ca:
            b = b.add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                              content_commitment=False, key_encipherment=False,
                                              data_encipherment=False, key_agreement=False, encipher_only=False,
                                              decipher_only=False), critical=True)
        else:
            b = (b.add_extension(x509.SubjectAlternativeName([x509.DNSName(s) for s in sans]), critical=False)
                 .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False))
        return b.sign(signer, hashes.SHA256())

    pem = serialization.Encoding.PEM
    root_key, mid_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    root = build(name("VPN lab root"), name("VPN lab root"), root_key, root_key, True)
    mid = build(name("VPN lab intermediate"), root.subject, mid_key, root_key, True)
    (folder / "ca.pem").write_bytes(root.public_bytes(pem))
    pins = {}
    for short, host in CERT_NAMES.items():
        key = ec.generate_private_key(ec.SECP256R1())
        leaf = build(name(host), mid.subject, key, mid_key, False, [host])
        (folder / f"{short}.pem").write_bytes(leaf.public_bytes(pem) + mid.public_bytes(pem))
        (folder / f"{short}.key").write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                                                serialization.NoEncryption()))
        spki = leaf.public_key().public_bytes(serialization.Encoding.DER,
                                              serialization.PublicFormat.SubjectPublicKeyInfo)
        pins[host] = "pin-sha256:" + base64.b64encode(hashlib.sha256(spki).digest()).decode()
    return pins


# -- the run ---------------------------------------------------------------------------------------------------

@dataclass
class Secrets:
    password: str = field(default_factory=lambda: "lab-" + secrets.token_urlsafe(12))
    radius: str = field(default_factory=lambda: secrets.token_hex(16))
    oidc: str = field(default_factory=lambda: secrets.token_hex(16))


def write_configs(run: Path, s: Secrets) -> None:
    template = string.Template((HERE / "configs" / "ocserv.conf").read_text())
    common = {"MAX_SAME": "4", "COOKIE_TIMEOUT": "120"}
    (run / "gw-a.conf").write_text(template.substitute(
        common, NAME="gw-a", CERT="vpn", POOL="10.30.0.0",
        AUTH="radius[config=/lab/run/radcli/radiusclient.conf,nas-identifier=gw-a]"))
    (run / "gw-sso.conf").write_text(template.substitute(
        common, NAME="gw-sso", CERT="vpn4", POOL="10.31.0.0", AUTH="oidc[config=/lab/run/oidc.json,mode=browser]"))
    radcli = run / "radcli"
    radcli.mkdir(exist_ok=True)
    (radcli / "radiusclient.conf").write_text(
        string.Template((HERE / "configs" / "radiusclient.conf").read_text()).substitute(DUO_IP="172.30.0.21"))
    (radcli / "servers").write_text(f"172.30.0.21\t{s.radius}\n")
    (run / "oidc.json").write_text(json.dumps({
        "openid_configuration_url": "https://idp.example.edu/.well-known/openid-configuration",
        "user_name_claim": "preferred_username",
        "required_claims": {"iss": "https://idp.example.edu", "aud": "ocserv"},
        "client_id": "ocserv", "client_secret": s.oidc,
        "redirect_uri": "https://vpn4.example.edu/sso/callback",
        "sso_login_timeout": 600, "minimum_jwk_refresh_time": 0}, indent=2))


class Lab:
    """A running lab. Every switch is undone by reset(), which the tests' fixture runs before each test."""

    def __init__(self, run: Path):
        self.run = run
        self.secrets = Secrets()
        self.pins: dict[str, str] = {}
        self.ca = run / "certs" / "ca.pem"

    # -- compose --
    def env(self) -> dict[str, str]:
        return {**os.environ, "LAB_SRC": str(HERE), "LAB_RUN": str(self.run), "LAB_IMAGE": IMAGE,
                "LAB_PASSWORD": self.secrets.password, "LAB_RADIUS_SECRET": self.secrets.radius,
                "LAB_OIDC_SECRET": self.secrets.oidc}

    def compose(self, *args: str, check: bool = True, timeout: float = 600) -> subprocess.CompletedProcess:
        argv = ["docker", "compose", "-p", PROJECT, "-f", str(HERE / "compose.yml"), *args]
        res = subprocess.run(argv, env=self.env(), capture_output=True, text=True, timeout=timeout)
        if check and res.returncode != 0:
            raise LabError(f"{' '.join(args)} failed ({res.returncode}): {res.stderr.strip()[-2000:]}")
        return res

    def exec(self, service: str, *cmd: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.compose("exec", "-T", service, *cmd, check=check, timeout=60)

    def start(self) -> None:
        self.run.mkdir(parents=True, exist_ok=True)
        self.pins = make_certs(self.run / "certs")
        write_configs(self.run, self.secrets)
        if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
            subprocess.run(["docker", "build", "-t", IMAGE, str(HERE / "image")], check=True, timeout=1200)
        self.compose("down", "-v", "--remove-orphans", check=False)
        res = self.compose("up", "-d", "--wait", "--wait-timeout", "180", check=False)
        if res.returncode != 0:
            raise LabError(f"the lab didn't come up: {res.stderr.strip()[-1500:]}\n{self.logs_text(200)}")

    def stop(self) -> None:
        self.compose("down", "-v", "--remove-orphans", check=False)

    def logs_text(self, tail: int = 0) -> str:
        args = ["logs", "--no-color", "--timestamps"] + (["--tail", str(tail)] if tail else [])
        return self.compose(*args, check=False).stdout

    def save_logs(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for service in ("duo", "idp", "asa", "campus22", "dns", "login", *GATEWAYS):
            res = self.compose("logs", "--no-color", "--timestamps", service, check=False)
            (folder / f"{service}.log").write_text(res.stdout + res.stderr)

    # -- talking to the fakes --
    def _tls(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(self.ca))

    def http(self, url: str, data: dict | None = None) -> dict:
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method="POST" if body is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        ctx = self._tls() if url.startswith("https:") else None
        with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
            return json.loads(r.read() or b"{}")

    def duo(self, path: str, data: dict | None = None) -> dict:
        return self.http(f"http://duo.example.edu:8080{path}", data)

    def duo_mode(self, mode: str, origin: str = "", user: str = USER) -> None:
        """duo:<mode> for every Duo question of user's, or only those of one origin (vpn, ssh, web)."""
        self.duo("/mode", {"user": user, "mode": mode, "origin": origin})

    def duo_style(self, origin: str, style: str) -> None:
        self.duo("/style", {"origin": origin, "style": style})

    def pushes(self, origin: str | None = None) -> list[dict]:
        found = self.duo("/pushes")["pushes"]
        return [p for p in found if origin is None or p["origin"] == origin]

    def tries(self, origin: str | None = None) -> list[dict]:
        return [t for t in self.duo("/pushes")["tries"] if origin is None or t["origin"] == origin]

    def idp(self, path: str, data: dict | None = None) -> dict:
        return self.http(f"https://idp.example.edu{path}", data)

    def asa_mode(self, mode: str) -> None:
        self.http("https://asa.example.edu/ctl/mode", {"mode": mode})

    def campus22(self, mode: str) -> None:
        self.http("http://login.example.edu:8080/ctl/mode", {"mode": mode})

    # -- the gateways' own view --
    def users(self, gateway: str = "gw-a", signed_in: bool = True) -> list[dict]:
        """occtl's list of connected VPN sessions (a second one for jdoe means a sign-in wasn't reused). signed_in:
        only those past the sign-in; occtl also lists a connection still signing in, as user "(none)"."""
        res = self.exec(gateway, "occtl", "-s", "/run/ocserv/occtl.socket", "--json", "show", "users", check=False)
        try:
            found = json.loads(res.stdout or "[]")
        except ValueError:
            raise LabError(f"occtl said: {res.stdout[:300]} {res.stderr[:300]}") from None
        found = found if isinstance(found, list) else []
        return [u for u in found if u.get("Username") not in (None, "", "(none)")] if signed_in else found

    def wait_users(self, count: int, gateway: str = "gw-a", timeout: float = 20) -> list[dict]:
        deadline = time.monotonic() + timeout
        while True:
            found = self.users(gateway)
            if len(found) == count or time.monotonic() > deadline:
                return found
            time.sleep(0.5)

    def sessions_log(self, gateway: str = "gw-a") -> list[str]:
        return self.exec(gateway, "cat", "/run/lab/sessions.log", check=False).stdout.splitlines()

    # -- fault switches --
    def iptables(self, gateway: str, *rule: str) -> None:
        self.exec(gateway, "iptables", *rule)

    def no_data(self, gateway: str = "gw-a", one_way: bool = False, until_restart: bool = True) -> None:
        """no-data / no-data-one-way: the tunnel stays up (TLS, DPD answered) but carries nothing (both ways, or
        only campus to laptop). until_restart: a tunnel started again carries data again (gw on-connect.sh)."""
        if until_restart:
            self.exec(gateway, "touch", "/run/lab/no-data-until-restart")
        self.iptables(gateway, "-A", "LAB", "-o", "vpns+", "-j", "DROP")
        if not one_way:
            self.iptables(gateway, "-A", "LAB", "-i", "vpns+", "-j", "DROP")

    def unreachable(self, gateway: str = "gw-a", how: str = "drop") -> None:
        """gateway-unreachable:rst|drop: new and old connections to 443 are refused at once, or never answered."""
        target = ["REJECT", "--reject-with", "tcp-reset"] if how == "rst" else ["DROP"]
        self.iptables(gateway, "-A", "LABIN", "-p", "tcp", "--dport", "443", "-j", *target)
        self.iptables(gateway, "-A", "LABIN", "-p", "udp", "--dport", "443", "-j", "DROP")

    def blip(self, seconds: float, gateway: str = "gw-a") -> None:
        """wifi-blip:N: the gateway hears nothing from the laptop for N s (the Wi-Fi dropped), then all is back."""
        self.unreachable(gateway, "drop")
        time.sleep(seconds)
        self.reachable(gateway)

    def reachable(self, gateway: str = "gw-a") -> None:
        self.iptables(gateway, "-F", "LABIN")

    def dtls_blocked(self, gateway: str = "gw-a") -> None:
        self.iptables(gateway, "-A", "LABIN", "-p", "udp", "--dport", "443", "-j", "DROP")

    def kick(self, user: str = USER, gateway: str = "gw-a", end_sign_in: bool = True) -> None:
        """kick: the server ends the session (an admin, a session limit). end_sign_in: its cookie is no good
        either (occtl terminate); else the client may come back with it (occtl disconnect)."""
        verb = "terminate" if end_sign_in else "disconnect"
        self.exec(gateway, "occtl", "-s", "/run/ocserv/occtl.socket", verb, "user", user)

    def dns(self, on: bool) -> None:
        """dns:off: the campus DNS server stops (the VPN's DNS doesn't answer)."""
        self.compose("start" if on else "stop", "dns")

    def maintenance(self, text: str = "") -> None:
        """maintenance: the login node's banner says it is down, and the sign-in refuses every password."""
        self.exec("login", "sh", "-c", 'printf "%s\\n" "$1" > /run/lab/banner', "sh", text)
        self.duo("/maintenance", {"on": bool(text)})

    def reset(self) -> None:
        self.duo("/reset", {})
        self.idp("/ctl/reset", {})
        self.http("https://asa.example.edu/ctl/reset", {})
        self.http("http://login.example.edu:8080/ctl/reset", {})
        for gw in GATEWAYS:
            self.exec(gw, "sh", "-c", "iptables -F LAB; iptables -F LABIN; rm -f /run/lab/no-data-until-restart",
                      check=False)
            for session in self.users(gw, signed_in=False):  # by ID: one still signing in has no user name
                self.exec(gw, "occtl", "-s", "/run/ocserv/occtl.socket", "terminate", "id", str(session.get("ID")),
                          check=False)
        if self.compose("ps", "--status", "running", "-q", "dns", check=False).stdout.strip() == "":
            self.dns(True)
        self.exec("login", "sh", "-c", ": > /run/lab/banner", check=False)


def hosts_lines() -> str:
    return "".join(f"{ip} {name}\n" for name, ip in HOSTS.items())


def main(argv: list[str]) -> int:
    run = Path(os.environ.get("LAB_RUN_DIR") or HERE / ".run")
    cmd = argv[0] if argv else ""
    if cmd == "hosts":
        sys.stdout.write(hosts_lines())
        return 0
    lab = Lab(run)
    if cmd == "up":
        lab.start()
        # its password isn't printed or written anywhere new: the duo container has it (LAB_PASSWORD)
        print(f"lab up; user jdoe, password: docker compose -p {PROJECT} exec duo printenv LAB_PASSWORD")
        return 0
    if cmd == "down":
        lab.stop()
        return 0
    if cmd == "logs" and len(argv) > 1:
        lab.save_logs(Path(argv[1]))
        return 0
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
