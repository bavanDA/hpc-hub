"""VPN on Windows and macOS: sign in as you, then ask the helper service (docs/design/vpn-helper.md) to run the
tunnel."""

import ipaddress
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from urllib.parse import urlsplit

from ..clusters import vpn_domains, vpn_gateways
from ..core import applog
from ..core.config import ClusterConfig
from ..core.paths import WINDOWS, resources_dir
from ..core.text import message, t
from .vpn import CERT_PIN, CERT_SERVER, Vpn, VpnError, is_server_pin, joined, nm_secrets, shipped_ca, split_errors

# the protocol this app speaks (2: a named tunnel per cluster; 3: DNS suffixes and certificate pins only from the
# helper's install; 4: up needs the server's whole certificate pin); an older helper is installed again
VERSION = "4"
PIPE = r"\\.\pipe\hpc-hub-vpn"
SOCKET = "/var/run/hpc-hub-vpn.sock"
UP_TIMEOUT = 90  # seconds from "up" to the tunnel being there
# the built-in clusters' gateways (never ones from your settings) are always allowed, so adding one later needs no
# new prompt
KNOWN_GATEWAYS = vpn_gateways()
KNOWN_DOMAINS = vpn_domains()  # the same for split DNS: the built-in clusters' DNS suffixes
_said: dict[str, str] = {}  # cluster id -> the helper's tunnel error the log last told (each said once)
# a DNS domain the helper takes (validate.rs is_domain): two labels or more, none empty, none starting or ending
# with "-". A single label ("edu") would send a whole top-level domain's names to the VPN's DNS servers.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
DOMAIN = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")


def is_domain(d: str) -> bool:
    return len(d) <= 253 and bool(DOMAIN.fullmatch(d))


class HelperMissing(VpnError):
    """No helper, or one that speaks another version: it has to be installed (once)."""


def request(message: dict, timeout: float = 15, address: str | None = None) -> dict:
    """One request, one answer (a JSON line each way)."""
    line = (json.dumps(message) + "\n").encode()
    try:
        if WINDOWS and not address:
            data = _pipe(line, timeout)
        else:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(address or SOCKET)
                s.sendall(line)
                data = s.makefile("rb").readline()
    except (FileNotFoundError, ConnectionRefusedError) as e:
        raise HelperMissing(t("backend.vpn.helperMissing")) from e
    except OSError as e:
        raise VpnError(t("backend.vpn.helperUnreachable", error=str(e))) from e
    try:
        answer = json.loads(data)
    except ValueError as e:
        raise VpnError(t("backend.vpn.helperUnreadable")) from e
    if not isinstance(answer, dict):
        raise VpnError(t("backend.vpn.helperUnreadable"))
    return answer


def _pipe(line: bytes, timeout: float) -> bytes:
    """Windows: the helper's named pipe. Busy (it is answering someone else): try again for a moment."""
    deadline = time.monotonic() + min(timeout, 5)
    while True:
        try:
            with open(PIPE, "r+b", buffering=0) as pipe:
                pipe.write(line)
                return pipe.readline()
        except OSError as e:
            if getattr(e, "winerror", 0) != 231 or time.monotonic() > deadline:  # ERROR_PIPE_BUSY
                raise
            time.sleep(0.1)


def _checked(answer: dict) -> dict:
    if not answer.get("ok"):
        if answer.get("error"):
            raise VpnError(t("backend.vpn.helperSaid", error=str(answer["error"])))
        raise VpnError(t("backend.vpn.helperRefused"))
    return answer


UNTRUSTED = re.compile(r"\b([a-z0-9.-]+) is not a gateway this helper was set up for")
UNTRUSTED_DOMAIN = re.compile(r"\b([A-Za-z0-9.-]+) is not a DNS domain this helper was set up for")


def untrusted_server(error: str) -> str:
    """The server named by the helper's "not a gateway this helper was set up for" (validate.rs), else ""."""
    m = UNTRUSTED.search(error)
    return m.group(1) if m else ""


def untrusted_domain(error: str) -> str:
    """The domain named by the helper's "not a DNS domain this helper was set up for" (protocol.rs), else ""."""
    m = UNTRUSTED_DOMAIN.search(error)
    return m.group(1) if m else ""


def installed_version(address: str | None = None) -> str | None:
    try:
        return str(request({"op": "version"}, timeout=5, address=address).get("version") or "")
    except HelperMissing:  # quiet: None is the answer, not installed
        return None


# -- installing it (once) ---------------------------------------------------------------------------

def bundle() -> Path:
    """<resources>/vpn: the helper and openconnect that ship with the app."""
    root = resources_dir()
    if not root:
        raise VpnError(t("backend.vpn.noResources"))
    return root / "vpn"


def helper_program() -> Path:
    return bundle() / ("hpc-hub-vpn-helper.exe" if WINDOWS else "hpc-hub-vpn-helper")


def _user_id() -> str:
    """Who may ask the helper: your Windows SID, or your macOS uid."""
    if not WINDOWS:
        return str(os.getuid())
    try:
        res = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15,
                             creationflags=0x0800_0000)  # CREATE_NO_WINDOW
    except (OSError, subprocess.SubprocessError) as e:  # not there, or it hung
        applog.note(f"vpn: whoami couldn't say who you are: {type(e).__name__}: {e}")
        raise VpnError(t("backend.vpn.noWindowsId")) from e
    sid = res.stdout.strip().rsplit(",", 1)[-1].strip().strip('"')
    if not sid.startswith("S-1-"):
        applog.note(f"vpn: whoami gave no user id (exit code {res.returncode}): {res.stderr.strip()[:200]}")
        raise VpnError(t("backend.vpn.noWindowsId"))
    return sid


def install_args(gateways: list[str], user: str, source: Path, domains: Iterable[str] = (),
                 pins: Iterable[tuple[str, str]] = ()) -> list[str]:
    """The helper takes only what these record: the gateways, the DNS suffixes split DNS may name (the
    built-in clusters' and `domains`), and certificate pins you accepted for a gateway (`pins`: (host, pin))."""
    args = ["install", "--user", user, "--from", str(source)]
    for g in dict.fromkeys(h.lower() for h in [*KNOWN_GATEWAYS, *gateways] if h):
        args += ["--gateway", g]
    for d in dict.fromkeys(d.lower() for d in [*KNOWN_DOMAINS, *domains] if is_domain(d)):
        args += ["--domain", d]
    for host, pin in dict.fromkeys((h.lower(), p) for h, p in pins):
        args += ["--pin", f"{host}={pin}"]
    return args


def install(gateways: list[str], domains: Iterable[str] = (), pins: Iterable[tuple[str, str]] = ()) -> None:
    """Install (or upgrade) the helper as admin: Windows shows its UAC prompt, macOS asks your password. Blocking."""
    program = helper_program()
    if not program.exists():
        raise VpnError(t("backend.vpn.helperNotShipped", program=str(program)))
    args = install_args(gateways, _user_id(), bundle(), domains, pins)
    said = ""
    if WINDOWS:
        code, said = _run_as_admin_windows(program, args)
    else:
        line = " ".join(shlex.quote(a) for a in [str(program), *args])
        script = f'do shell script "{_applescript(line)}" with administrator privileges'
        try:
            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300)
            code, said = res.returncode, res.stderr.strip()[:300]
        except (OSError, subprocess.SubprocessError) as e:  # no osascript, or nobody typed the password in 5 minutes
            code, said = -1, f"{type(e).__name__}: {e}"
    if code != 0:
        applog.note(f"vpn: installing the VPN helper failed (exit code {code})" + (f": {said}" if said else ""))
        # report 20261215-c3f7fe: "permission was not given, or it failed" said neither; say which it was
        if declined(code, said):
            raise VpnError(t("backend.vpn.helperDeclined"))
        raise VpnError(t("backend.vpn.helperFailed", why=said or t("backend.vpn.exitCode", code=code)))
    for _ in range(20):  # the service needs a moment to start
        if installed_version() == VERSION:
            return
        time.sleep(0.5)
    raise VpnError(t("backend.vpn.helperSilent"))


def standard_user() -> bool:
    """Windows: this account isn't an administrator, so its permission prompt asks for an administrator's name and
    password, which most students don't have. (An administrator with UAC only clicks Yes.)"""
    if not WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes
    try:
        token = wintypes.HANDLE()
        if not ctypes.windll.advapi32.OpenProcessToken(ctypes.windll.kernel32.GetCurrentProcess(), 0x0008,  # QUERY
                                                       ctypes.byref(token)):
            return False
        kind, size = ctypes.c_int(), wintypes.DWORD()
        ok = ctypes.windll.advapi32.GetTokenInformation(token, 18, ctypes.byref(kind), ctypes.sizeof(kind),  # Type
                                                         ctypes.byref(size))
        ctypes.windll.kernel32.CloseHandle(token)
        # 1 default (no split token): a standard account, unless this already runs as admin; 3 limited: an admin
        return bool(ok) and kind.value == 1 and not ctypes.windll.shell32.IsUserAnAdmin()
    except (AttributeError, OSError) as e:  # taken as an account that can set up the helper: it asks then
        applog.note(f"vpn: couldn't tell whether this Windows account is a standard one: {type(e).__name__}: {e}")
        return False


# Other ways in that need no administrator, said when this computer's account can't set up the helper
NO_ADMIN = t("backend.vpn.noAdmin")


def _applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


CANCELLED = 1223  # Windows' ERROR_CANCELLED: No at the UAC prompt


def declined(code: int, said: str) -> bool:
    """You said No at the permission prompt: Windows' UAC (CANCELLED), or macOS's password prompt (osascript's
    "User canceled. (-128)")."""
    return code == CANCELLED or "(-128)" in said


def admin_result(started: bool, last_error: int, exit_code: int) -> tuple[int, str]:
    """What _run_as_admin_windows says: the program's exit code, or why Windows didn't start it."""
    if started:
        return exit_code, ""
    if last_error == CANCELLED:
        return CANCELLED, ""
    return last_error or 1, f"Windows didn't start it (error {last_error})"


def _run_as_admin_windows(program: Path, args: list[str]) -> tuple[int, str]:
    """ShellExecuteEx with "runas" (the UAC prompt), then wait for it: its exit code, or CANCELLED if you said No,
    or Windows' error if it didn't start (admin_result)."""
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]
    info = Info(cbSize=ctypes.sizeof(Info), fMask=0x40, lpVerb="runas", lpFile=str(program),  # NOCLOSEPROCESS
                lpParameters=subprocess.list2cmdline(args), nShow=0)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        return admin_result(False, ctypes.get_last_error(), 0)  # No at the prompt, or it didn't start
    kernel = ctypes.windll.kernel32
    kernel.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD()
    kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel.CloseHandle(info.hProcess)
    return admin_result(True, 0, code.value)


# -- the tunnel -----------------------------------------------------------------------------------------

def tunnel_name(cluster_id: str) -> str:
    """The helper's name for a cluster's tunnel: 1 to 32 of a-z, 0-9 and -."""
    name = re.sub(r"[^a-z0-9-]+", "-", cluster_id.lower()).strip("-")[:32].strip("-")
    return name or "vpn"


def side_by_side(cfg: ClusterConfig) -> bool:
    """Can this cluster's VPN run beside another one? Its traffic and its DNS must both stay to itself: split
    tunnel with routes, and (where the helper runs it) the domains its DNS servers answer for."""
    v = cfg.vpn
    return v.split_tunnel and bool(v.routes.split()) and (not needs_helper() or bool(v.domains.split()))


def split_domains(cfg: ClusterConfig) -> list[str]:
    """The DNS domains a split tunnel sends to the VPN's DNS servers (none for a full tunnel)."""
    return [d.lstrip("~") for d in cfg.vpn.domains.split()] if cfg.vpn.split_tunnel else []


def domain_errors(cfg: ClusterConfig) -> list[str]:
    """The split DNS domains the helper would refuse (validate.rs is_domain), said before it is asked or set up."""
    return [t("backend.vpn.notDomain", domain=d) for d in split_domains(cfg) if not is_domain(d)]


def certificate_to_trust(log: list, url: str, pin: str) -> str:
    """openconnect in the helper couldn't check `url`'s server certificate by itself (its trust store lacks the root,
    as at sign-in on Windows: vpn.Vpn._certificate) and said the pin to trust it with. That pin, when it is the
    sign-in's (`pin`, which the sign-in's checks vouched for); else ""."""
    lines = [str(line) for line in log or []]
    server = next((m.group(1) for line in reversed(lines) if (m := CERT_SERVER.search(line))), "")
    said = next((m.group(1) for line in reversed(lines) if (m := CERT_PIN.search(line))), "")
    host = urlsplit(url).hostname or ""
    return said if pin and said == pin and server.lower() == host.lower() else ""


def up_request(cfg: ClusterConfig, auth: dict[str, str]) -> dict:
    """What the helper gets for "up": the gateway, the sign-in's cookie and certificate pin, the split routes."""
    v = cfg.vpn
    secrets = nm_secrets(auth, v.gateway)
    # the helper refuses an up without a whole pin. It gives openconnect the pin only when an administrator recorded it
    # (config.json); otherwise openconnect checks the certificate against the certificate authorities
    if not is_server_pin(secrets["gwcert"]):
        raise VpnError(t("backend.vpn.noServerPin"))
    url = secrets["gateway"] if "://" in secrets["gateway"] else f"https://{secrets['gateway']}"
    routes = [str(ipaddress.ip_network(n, strict=False)) for n in v.routes.split()] if v.split_tunnel else []
    domains = split_domains(cfg)
    return {"op": "up", "name": tunnel_name(cfg.id), "url": url, "cookie": secrets["cookie"],
            "servercert": secrets["gwcert"], "useragent": v.useragent, "protocol": v.protocol,
            "resolve": secrets["resolve"],
            "routes": routes, "domains": domains}


class HelperVpn(Vpn):
    """Vpn for Windows and macOS: same sign-in (with the openconnect that ships with the app), the tunnel through
    the helper. confirm(title, text) asks you before the one-time install; False: you said no. Used for VPN only
    (vpn_only: the computer's other programs), and to connect a cluster when this HPC Hub lacks its own VPN
    (vpn_local)."""

    def __init__(self, cfg: ClusterConfig, log: Callable[[str], None],
                 confirm: Callable[[str, str], bool] = lambda title, text: False, address: str | None = None,
                 vpn_only: bool = False):
        super().__init__(cfg, log)
        self.confirm = confirm
        self.vpn_only = vpn_only
        self.address = address  # tests: a socket of their own
        self.openconnect = str(openconnect_program())
        self.external_browser = ""  # SAML gateways use the in-app sign-in (vpn_sso), not an external browser
        # macOS: the shipped openconnect knows no system certificates, so it gets the list beside it
        self.extra_args = shipped_ca(self.openconnect)

    def ensure_profile(self) -> None:
        if not self.cfg.vpn.gateway:
            raise VpnError(t("backend.vpn.addressEmpty"))
        errors = split_errors(self.cfg) or domain_errors(self.cfg)
        if errors:
            raise VpnError(joined(errors))
        if installed_version(self.address) == VERSION:
            return
        host = urlsplit(self.cfg.vpn.gateway if "//" in self.cfg.vpn.gateway else "//" + self.cfg.vpn.gateway)
        system = "Windows" if WINDOWS else "macOS"
        standard = standard_user()
        if standard:
            text = t("backend.vpn.askAdmin", ways=NO_ADMIN)
        elif self.vpn_only:
            text = t("backend.vpn.askVpnOnly", system=system)
        else:
            text = t("backend.vpn.askOnce", system=system)
        if not self.confirm(t("backend.vpn.confirmTitle"), text):  # Not now: no VPN this time, nothing else changes
            if self.vpn_only:
                raise VpnError(t("backend.vpn.vpnOnlyNeedsHelperNoAdmin", ways=NO_ADMIN) if standard
                               else t("backend.vpn.vpnOnlyNeedsHelper"))
            if standard:
                raise VpnError(t("backend.vpn.needsHelperNoAdmin", ways=NO_ADMIN))
            raise VpnError(t("backend.vpn.needsHelper"))
        self.log("Installing the VPN helper")
        try:
            install([host.hostname or self.cfg.vpn.gateway], domains=split_domains(self.cfg))
        except VpnError as e:
            if self.vpn_only:
                raise VpnError(t("backend.vpn.vpnOnlyInstallFailedNoAdmin", error=message(e), ways=NO_ADMIN)
                               if standard else t("backend.vpn.vpnOnlyInstallFailed", error=message(e))) from e
            raise VpnError(t("backend.vpn.installFailedNoAdmin", error=message(e), ways=NO_ADMIN)) if standard else e
        self.log("VPN helper installed")

    def _set_up_again(self, text: str, refused: str, said: str, hosts: tuple[str, ...] = (),
                      pins: tuple[tuple[str, str], ...] = ()) -> None:
        """Install the helper again for this cluster (its gateway and DNS suffixes, and `hosts` and `pins`), which
        asks your permission once more: `text` says why. No: VpnError(refused)."""
        if not self.confirm(t("backend.vpn.confirmTitle"), text):
            raise VpnError(refused)
        self.log(said)
        host_of = urlsplit(self.cfg.vpn.gateway if "//" in self.cfg.vpn.gateway else "//" + self.cfg.vpn.gateway)
        gateways = list(dict.fromkeys([host_of.hostname or self.cfg.vpn.gateway, *hosts]))
        install(gateways, domains=split_domains(self.cfg), pins=pins)

    def _trust_again(self, host: str) -> None:
        """The helper was set up before HPC Hub knew the server the gateway handed you to (Yale's vpn3-6): set it up
        again with the servers known now, which asks your permission once more."""
        self._set_up_again(t("backend.vpn.askAgain", name=self.cfg.short or self.cfg.name, host=host, system=_system()),
                           t("backend.vpn.helperNeedsHost", host=host), f"Setting the VPN helper up again for {host}",
                           hosts=(host,))

    def _trust_domain(self, domain: str) -> None:
        """The helper was set up (for another cluster) without this cluster's DNS suffix: set it up again with them."""
        self._set_up_again(t("backend.vpn.askAgainDomain", name=self.cfg.short or self.cfg.name, domain=domain,
                             system=_system()),
                           t("backend.vpn.helperNeedsDomain", domain=domain),
                           f"Setting the VPN helper up again for the DNS domain {domain}")

    def _trust_certificate(self, url: str, pin: str) -> None:
        """The helper's openconnect can't check the gateway's certificate by itself: set the helper up again with the
        sign-in's pin for it, which an administrator then accepts (the helper takes no pin from a request)."""
        host = (urlsplit(url).hostname or "").lower()
        self._set_up_again(t("backend.vpn.askAgainCert", name=self.cfg.short or self.cfg.name, host=host,
                             system=_system()),
                           t("backend.vpn.helperNeedsCert", host=host),
                           "Setting the VPN helper up again to trust the gateway's certificate",
                           hosts=(host,), pins=((host, pin),))

    def _status(self) -> dict:
        return _checked(request({"op": "status", "name": tunnel_name(self.cfg.id)}, address=self.address))

    def is_active(self) -> bool:
        try:
            status = self._status()
        except VpnError as e:  # taken as down: the log says it was the helper that didn't answer
            self.log(f"vpn: couldn't ask the VPN helper whether the tunnel is up: {e}")
            return False
        error = str(status.get("error") or "")
        if status.get("state") != "up" and error and _said.get(self.cfg.id) != error:
            _said[self.cfg.id] = error
            self.log(f"vpn: the VPN helper says the tunnel is {status.get('state') or 'not up'}: {error}")
        return status.get("state") == "up"

    def _start(self, req: dict) -> None:
        """Ask the helper for the tunnel. Refused for a server or DNS domain it wasn't set up for: set it up again
        (asking you) when HPC Hub knows the server, or the domain is this cluster's, and ask once more."""
        try:
            _checked(request(req, address=self.address))
        except VpnError as e:
            host, domain = untrusted_server(str(e)), untrusted_domain(str(e))
            if host and host in KNOWN_GATEWAYS:
                self._trust_again(host)
            elif domain and domain in req["domains"]:
                self._trust_domain(domain)
            else:
                raise
            _checked(request(req, address=self.address))

    def up(self, auth: dict[str, str], cancelled: Callable[[], bool] = lambda: False) -> None:
        if cancelled():
            raise VpnError(t("backend.vpn.cancelled"))
        req = up_request(self.cfg, auth)
        self._start(req)
        pin = self._wait_up(req, cancelled)
        if pin:  # its openconnect couldn't check the certificate: once more with the pin recorded (if you say yes)
            self._trust_certificate(req["url"], pin)
            self._start(req)
            self._wait_up(req, cancelled, trust=False)

    def _wait_up(self, req: dict, cancelled: Callable[[], bool], trust: bool = True) -> str:
        """Wait for the tunnel to be up: "" then. The pin to set the helper up with, when `trust` and the helper's
        openconnect couldn't check the sign-in's server certificate by itself (certificate_to_trust)."""
        deadline = time.monotonic() + UP_TIMEOUT
        while time.monotonic() < deadline:
            if cancelled():
                self.down()
                raise VpnError(t("backend.vpn.cancelled"))
            status = self._status()
            if status.get("state") == "up":
                return ""
            if status.get("state") == "down":
                for line in status.get("log") or []:
                    self.log(f"vpn: {line}")
                pin = certificate_to_trust(status.get("log") or [], req["url"], req["servercert"]) if trust else ""
                if pin:
                    return pin
                why = str(status.get("error") or "") or t("backend.vpn.openconnectStopped")
                raise VpnError(t("backend.vpn.tunnelDownWhy", why=why))
            time.sleep(0.5)
        self.down()
        raise VpnError(t("backend.vpn.tunnelLate"))

    def down(self) -> None:
        try:
            _checked(request({"op": "down", "name": tunnel_name(self.cfg.id)}, timeout=30, address=self.address))
        except HelperMissing:  # quiet: no helper, so no tunnel of its own to stop
            pass


def openconnect_program() -> Path:
    """The openconnect that ships with the app (for signing in), else the one on PATH."""
    try:
        name = "openconnect.exe" if WINDOWS else "openconnect"
        shipped = bundle() / "openconnect" / name
        if shipped.exists():
            return shipped
    except VpnError:  # quiet: no app resources (run from source): the one on PATH
        pass
    return Path("openconnect")


def needs_helper() -> bool:
    return WINDOWS or sys.platform == "darwin"


def _system() -> str:
    return "Windows" if WINDOWS else "macOS"
