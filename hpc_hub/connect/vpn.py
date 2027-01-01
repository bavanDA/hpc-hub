"""VPN on Linux: openconnect logs in as you, NetworkManager runs the tunnel from a profile private to you."""

import errno
import getpass
import ipaddress
import os
import queue
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from ..core import applog, browser, ssh_bridge
from ..core.config import ClusterConfig
from ..core.paths import ASKPASS_BIN, SSO_BIN, TEST_APP, WINDOWS, no_window, runtime_dir
from ..core.text import t
from . import prompts
from .messages import duo_said_no

PROMPT_END = re.compile(r"[:?\]]\s*$")
# openconnect's question about a server certificate it couldn't check by itself (main.c validate_peer_cert), after
# 'Certificate from VPN server "host" failed verification.' and the pin to trust it with ("--servercert pin-sha256:")
CERT_QUESTION = re.compile(r"Enter 'yes' to accept, 'no' to abort")
CERT_SERVER = re.compile(r'Certificate from VPN server "([^"]+)" failed verification')
CERT_PIN = re.compile(r"--servercert\s+(pin-sha256:\S+)")
CERT_REASON = re.compile(r"\bReason:\s*(.+)")
NM_ENV = {**os.environ, "LC_ALL": "C"}
# openconnect couldn't start the sign-in's browser: "Failed to spawn external browser for <url>" (9.12, hpke.c), or
# "Failed to spawn browser: <why>" (HPC Hub's Windows build, packaging/vpn/openconnect-windows-external-browser.patch)
NO_BROWSER = re.compile(r"Failed to spawn (?:external )?browser")
# openconnect waits for the sign-in's last page on this port of ::1, and says why when it can't (hpke.c). The words
# after it are the system's: "Address already in use", or "Cannot assign requested address" where IPv6 is off. The
# line is in the computer's language ("Kunne ikke lytte til lokal port 29786: ..."), the number and colon in each
PORT = 29786
NO_PORT = re.compile(rf"\b{PORT}: *(.*)")
IN_USE = "Address already in use"
NO_IPV6 = re.compile(r"Cannot assign requested address|Address family not supported|Can't assign requested address")
MAC = sys.platform == "darwin"


def shipped_ca(openconnect: str, mac: bool | None = None) -> list[str]:
    """openconnect's --cafile: the CA list beside it, which ships with the app. For the shipped openconnect (a full
    path) on macOS always, there or not (check_ca stops a run whose list is gone): without it the shipped GnuTLS
    reads /opt/homebrew/etc/gnutls/cert.pem, a file outside the app. Elsewhere only when there is one: Windows'
    GnuTLS uses the system's store, and an openconnect from PATH (run from source, Linux) is the computer's own."""
    cafile = Path(openconnect).with_name("cert.pem")
    shipped_mac = (MAC if mac is None else mac) and Path(openconnect).is_absolute()
    return ["--cafile", str(cafile)] if shipped_mac or cafile.is_file() else []


# --servercert: the pin the sign-in gave (openconnect's FINGERPRINT, a SHA-256 of the server's key in base64), or a
# whole SHA-256 in hex; nothing shorter, which openconnect would match as a prefix (app/vpn-helper validate.rs too)
SERVER_PIN = re.compile(r"pin-sha256:[A-Za-z0-9+/]{43}=|sha256:[0-9a-f]{64}")


def port_trouble(why: str) -> str:
    """The system's words for why PORT can't be had, in English. openconnect isn't told to speak it: its sign-in window
    takes over its environment, and shows the VPN's page in the language that says. In another language, HPC Hub
    tries the port itself."""
    if IN_USE in why or NO_IPV6.search(why):
        return why
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            if not WINDOWS:  # as openconnect does; there it would share a port that is in use
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("::1", PORT))
    except OSError as e:  # quiet: that is the answer
        if e.errno == errno.EADDRINUSE:
            return IN_USE
        if e.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
            return "Cannot assign requested address"
    return why


def is_server_pin(pin: str) -> bool:
    return bool(SERVER_PIN.fullmatch(pin))


def check_ca(argv: list[str]) -> None:
    """VpnError when argv names a --cafile that isn't there: openconnect must not fall back to another list."""
    for i, arg in enumerate(argv[:-1]):
        if arg == "--cafile" and not Path(argv[i + 1]).is_file():
            raise VpnError(t("backend.vpn.noCaList", path=argv[i + 1]))


class VpnError(Exception):
    pass


class NeedsWebLogin(VpnError):
    """Server wants the embedded-browser SAML flow, which openconnect's CLI can't do."""


_waiting: dict[int, Callable[[], bool]] = {}  # this app's sign-ins that wait -> whether that attempt was given up


def end_stale_sign_ins() -> list[int]:
    """A sign-in left waiting by an app that quit keeps openconnect's browser port, so the next one fails with
    "Address already in use": end ours before starting. The ones run_interactive noted, each only while its number
    still has the start noted with it, and only when nobody waits for it: its app has gone, or it is this app's and
    that attempt was given up. And the ones without a note (an earlier HPC Hub's) whose app has gone. The numbers of
    those that still wait: another HPC Hub's or another cluster's, or ones that couldn't be ended."""
    if not hasattr(os, "killpg"):  # Windows: its sign-in opens no window of HPC Hub's, so none is noted
        return []
    left, ended = [], []
    for path in runtime_dir().glob(f"{SIGN_IN}*"):
        try:
            pid, (since, app, app_since, host) = int(path.name[len(SIGN_IN):]), _read_note(path)
            if host and host != socket.gethostname():
                continue  # its numbers are that computer's
            if pid > 1 and since and not _gone(pid, since):
                if why := _waited_for(pid, app, app_since):
                    applog.note(f"vpn: another sign-in still waits (program {pid}) and wasn't ended: {why}")
                    left.append(pid)
                    continue
                try:
                    os.killpg(pid, signal.SIGTERM)  # a session of its own: openconnect and its window
                    ended.append(pid)
                except PermissionError:
                    left.append(pid)
                    raise
            path.unlink(missing_ok=True)
        except ProcessLookupError:  # quiet: it ended meanwhile
            path.unlink(missing_ok=True)
        except (OSError, ValueError) as e:  # a sign-in left waiting may then hold the port
            applog.note(f"vpn: a sign-in left waiting ({path.name}) couldn't be ended: {type(e).__name__}: {e}")
    for pid, parent, since in _sign_ins():
        if pid in left or pid in ended:  # its note told
            continue
        why = f"program {parent} started it"
        if _adopts(parent):
            try:
                if pid <= 1 or _began(pid) != since:
                    continue
                if os.getpgid(pid) == pid:
                    os.killpg(pid, signal.SIGTERM)
                else:
                    os.kill(pid, signal.SIGTERM)
                applog.note(f"vpn: ended a sign-in that an earlier HPC Hub left waiting (program {pid})")
                continue
            except ProcessLookupError:  # quiet: it ended meanwhile
                continue
            except OSError as e:
                why = f"{type(e).__name__}: {e}"
        applog.note(f"vpn: another sign-in still waits (program {pid}) and wasn't ended: {why}")
        left.append(pid)
    return left


# openconnect as authenticate() starts it, with HPC Hub's own window or the helper that gives the server engine the
# link; a script of that name has its shell in front
SIGN_IN_LINE = re.compile(r"(?:\S+ )?(?:\S*/)?openconnect --authenticate .*hpc-hub-(?:sso|askpass)\b")


def _sign_ins() -> list[tuple[int, int, str]]:
    """Your sign-ins that wait on this computer: number, parent, start."""
    try:
        res = subprocess.run(["ps", "-A", "-ww", "-o", "pid=", "-o", "ppid=", "-o", "uid=", "-o", "stat=", "-o",
                              "args="], capture_output=True, text=True, errors="replace", timeout=10, **no_window())
    except (OSError, subprocess.SubprocessError) as e:  # one left waiting may then hold the port
        applog.note(f"vpn: sign-ins left waiting couldn't be looked for (ps: {type(e).__name__}: {e})")
        return []
    found = []
    for line in res.stdout.splitlines():
        words = line.split(None, 4)
        if (len(words) == 5 and words[2] == str(os.getuid()) and not words[3].startswith("Z")
                and SIGN_IN_LINE.match(words[4]) and (since := _began(int(words[0])))):
            found.append((int(words[0]), int(words[1]), since))
    return found


def _adopts(pid: int) -> bool:
    """Is pid what gets the programs whose own parent has gone: the first program, or your systemd (or WSL's init)?"""
    if pid == 1:
        return True
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip() in ("systemd", "init")
    except OSError:  # quiet: no /proc (macOS: always 1), or it ended just now: the next sign-in looks again
        return False


SIGN_IN = "sign-in-"  # + the process id: the note of a sign-in that waits, in runtime_dir()


def _began(pid: int) -> str:
    """When pid started, with the boot it was in where the system tells it: a note can outlive a restart in /tmp."""
    from . import vpn_local  # it needs VpnError from here
    since = vpn_local.started(pid)
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:  # quiet: no /proc (macOS): the start is a date there
        boot = ""
    return f"{boot} {since}".strip() if since else ""


def _gone(pid: int, since: str) -> bool:
    """Has the program with this number and start ended? False too when the system can't tell."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:  # quiet: that is the answer
        return True
    except OSError:  # quiet: somebody else's program: its start tells
        pass
    now = _began(pid)
    return bool(now) and now != since


def _waited_for(pid: int, app: int, app_since: str) -> str:
    """Who waits for the noted sign-in pid ("": nobody). A note that names no app: the program's parent tells."""
    if not app:
        try:
            parent = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                                        timeout=10, **no_window()).stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return f"who started it is unknown ({type(e).__name__}: {e})"
        return "" if _adopts(parent) else f"program {parent} started it"
    if _gone(app, app_since):
        return ""
    if app != os.getpid():
        return f"the HPC Hub that started it runs (program {app})"
    given_up = _waiting.get(pid)
    return "this HPC Hub waits for it" if given_up and not given_up() else ""


def _read_note(path: Path) -> tuple[str, int, str, str]:
    """A note's sign-in start, app, that app's start, and computer. Only the start is in an earlier HPC Hub's."""
    since, app, app_since, host = (path.read_text().strip().split("\n") + ["", "", ""])[:4]
    return since, int(app or 0), app_since, host


def _note_sign_in(pid: int) -> Path | None:
    """Written while it waits, so the next HPC Hub can end it (end_stale_sign_ins)."""
    try:
        path, since, ours = runtime_dir() / f"{SIGN_IN}{pid}", _began(pid), _began(os.getpid())
        if since:
            new = path.with_name(f".{path.name}")  # another cluster's sign-in reads it whole or not at all
            new.write_text("\n".join([since, str(os.getpid()), ours, socket.gethostname()] if ours else [since]))
            os.replace(new, path)
            return path
    except OSError as e:  # the sign-in goes on; left waiting, it would hold the port until it ends by itself
        applog.note(f"vpn: the sign-in's note couldn't be written: {type(e).__name__}: {e}")
    return None


def run_interactive(
    argv: list[str],
    answer: Callable[[str], str | None],
    log: Callable[[str], None],
    timeout: float = 180,
    cancelled: Callable[[], bool] = lambda: False,
    env: dict | None = None,
    with_window: bool = False,
) -> tuple[int, list[str], list[str]]:
    """Run a prompting program, answering prompts. Returns (code, stdout lines, stderr lines).
    with_window: it opens HPC Hub's sign-in window (or gives the engine the link), which goes with it when the sign-in
    is stopped.
    answer or log may raise VpnError to end the sign-in with that error (a password refused, a browser that can't
    start): the program is stopped first. answer returning None ends it as cancelled.

    Stdout is not logged: openconnect prints the session cookie there.
    """
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True, env=ssh_bridge.clean_env(env), creationflags=0x0800_0000 if WINDOWS else 0,
    )
    _waiting[proc.pid] = cancelled
    note = _note_sign_in(proc.pid) if with_window and hasattr(os, "killpg") else None
    chunks: queue.Queue = queue.Queue()

    def pump(stream, name):
        try:
            while data := os.read(stream.fileno(), 4096):
                chunks.put((name, data.decode(errors="replace")))
        except (OSError, ValueError) as e:  # the stream counts as ended, so the wait below doesn't run to its timeout
            log(f"vpn: reading the sign-in's output failed: {type(e).__name__}: {e}")
        finally:
            chunks.put((name, None))

    for stream, name in ((proc.stdout, "out"), (proc.stderr, "err")):
        threading.Thread(target=pump, args=(stream, name), daemon=True).start()

    deadline = time.monotonic() + timeout

    def end() -> None:
        if with_window and hasattr(os, "killpg"):  # a session of its own (above): openconnect and the window
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:  # quiet: ended by itself meanwhile
                pass
        try:
            proc.kill()
        except OSError:  # quiet: ended by itself before kill
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # quiet: don't hang cancel/timeout on a stuck child
            pass

    try:
        return _talk(proc, chunks, answer, log, deadline, cancelled)
    except BaseException:  # stopped (cancelled, timed out, answer/log said why, or a fault): the program goes with it
        end()
        raise
    finally:
        _waiting.pop(proc.pid, None)
        if note:
            note.unlink(missing_ok=True)


def _talk(proc, chunks: queue.Queue, answer, log, deadline: float, cancelled) -> tuple[int, list[str], list[str]]:
    """run_interactive's loop: reads both streams, answers each question that waits, until both end."""
    lines = {"out": [], "err": []}
    partial = {"out": "", "err": ""}
    open_streams = 2
    last_data = time.monotonic()
    while open_streams:
        if cancelled():
            raise VpnError(t("backend.vpn.cancelled"))
        if time.monotonic() > deadline:
            raise VpnError(t("backend.vpn.loginTimedOut"))
        try:
            name, data = chunks.get(timeout=0.1)
            last_data = time.monotonic()
        except queue.Empty:  # quiet: nothing new, so look for a question waiting for its answer
            if time.monotonic() - last_data < 0.3:
                continue
            for name in ("err", "out"):
                text = partial[name]
                if text.strip() and PROMPT_END.search(text) and "=" not in text.split(":")[0]:
                    partial[name] = ""
                    reply = answer(text.strip())
                    if reply is None:
                        raise VpnError(t("backend.vpn.loginCancelled"))
                    if cancelled():  # stopped while it asked: the answer may send a push
                        raise VpnError(t("backend.vpn.cancelled"))
                    try:
                        proc.stdin.write((reply + "\n").encode())
                        proc.stdin.flush()
                    # OSError, not just BrokenPipeError: Windows says EINVAL for that pipe (2026-12-06)
                    except OSError:  # quiet: it ended already; its exit code and messages, read below, say why
                        pass
                    break
            continue
        if data is None:
            open_streams -= 1
            continue
        *done, partial[name] = (partial[name] + data).split("\n")
        for line in done:
            lines[name].append(line)
            if name == "err" and line.strip():
                log(f"vpn: {line.strip()}")
    for name in ("out", "err"):
        if partial[name]:
            lines[name].append(partial[name])
    return proc.wait(), lines["out"], lines["err"]


def parse_auth_output(lines: list[str]) -> dict[str, str]:
    result = {}
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key.isupper():
            parts = shlex.split(value) if value else [""]
            result[key] = parts[0] if parts else ""
    return result


def nm_vpn_data(cfg: ClusterConfig) -> str:
    v = cfg.vpn
    data = {
        "gateway": v.gateway,
        "protocol": v.protocol,
        "authtype": "password",
        "cookie-flags": "2",
        "gateway-flags": "2",
        "gwcert-flags": "2",
        "resolve-flags": "2",
    }
    if v.useragent:
        data["useragent"] = v.useragent
    return ", ".join(f"{k} = {val.replace(',', '\\,')}" for k, val in data.items())


def nm_secrets(auth: dict[str, str], gateway: str, lookup=socket.gethostbyname) -> dict[str, str]:
    """Secrets NetworkManager's openconnect plugin needs; it asks for all four."""
    cookie = auth.get("COOKIE") or ""
    if not cookie:
        raise VpnError(t("backend.vpn.loginFailedPlain"))
    gw = auth.get("CONNECT_URL") or auth.get("HOST") or gateway
    host = urlsplit(gw if "://" in gw else f"//{gw}").hostname or ""
    resolve = auth.get("RESOLVE", "")
    if not resolve and host:
        try:
            resolve = f"{host}:{lookup(host)}"
        except OSError:  # quiet: no pinned address then; the VPN program looks the name up itself
            resolve = ""
    return {"cookie": cookie, "gateway": gw, "gwcert": auth.get("FINGERPRINT", ""), "resolve": resolve}


def split_errors(cfg: ClusterConfig) -> list[str]:
    errors = []
    for net in cfg.vpn.routes.split():
        try:
            ipaddress.ip_network(net, strict=False)
        except ValueError:  # quiet: returned, and shown as the reason
            errors.append(t("backend.vpn.notNetwork", net=net))
    for dom in cfg.vpn.domains.split():
        if not re.fullmatch(r"~?[A-Za-z0-9.-]+", dom):
            errors.append(t("backend.vpn.notDomain", domain=dom))
    return errors


def joined(errors: list[str]) -> str:
    """The errors as one message, "a; b; c", each keeping its key (a Text glued with "; " would lose them)."""
    said = errors[-1]
    for error in reversed(errors[:-1]):
        said = t("backend.vpn.errors", first=error, rest=said)
    return said


def nm_ip_args(cfg: ClusterConfig) -> list[str]:
    """Split tunnel: no default route, DNS only for its domains, explicit routes."""
    v = cfg.vpn
    if not v.split_tunnel:
        return ["ipv4.never-default", "no", "ipv6.never-default", "no",
                "ipv4.dns-search", "", "ipv4.routes", "", "ipv6.routes", ""]
    nets = [ipaddress.ip_network(n, strict=False) for n in v.routes.split()]
    domains = ",".join("~" + d.lstrip("~") for d in v.domains.split())
    return ["ipv4.never-default", "yes", "ipv6.never-default", "yes",
            "ipv4.dns-search", domains,
            "ipv4.routes", ",".join(str(n) for n in nets if n.version == 4),
            "ipv6.routes", ",".join(str(n) for n in nets if n.version == 6)]


class Vpn:
    """Linux: NetworkManager runs the tunnel. Windows and macOS: vpn_helper.HelperVpn."""

    def __init__(self, cfg: ClusterConfig, log: Callable[[str], None]):
        self.cfg = cfg
        self.log = log
        self.name = cfg.vpn_connection_name
        self.openconnect = "openconnect"
        self.external_browser = str(SSO_BIN)  # SAML gateways: the sign-in window (bin/hpc-hub-sso)
        self.without_port: Callable[[str], None] | None = None  # told why, it signs in without NO_PORT's port
        self.extra_args: list[str] = []
        self.sms_sent = False  # the last sign-in answered Duo "sms" on a VPN without a menu (see authenticate)
        self.password_refused = False  # the last sign-in was asked for the password a second time

    def _nmcli(self, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
        """nmcli's answer. Not installed (no NetworkManager, or not Linux): an answer that says so, exit code 127, so
        "is a VPN of NetworkManager's up?" is no instead of an error. Picking up the connection from before asked
        it, and with no nmcli that stopped HPC Hub from picking up its own VPN (2026-12-06, CI)."""
        try:
            return subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout, env=NM_ENV)
        except FileNotFoundError:  # quiet: the answer says so (exit code 127), and its callers log that
            return subprocess.CompletedProcess(["nmcli", *args], 127, "", "nmcli isn't installed (no NetworkManager)")

    def ensure_profile(self) -> None:
        if not self.cfg.vpn.gateway:
            raise VpnError(t("backend.vpn.addressEmpty"))
        if TEST_APP:  # two whole-computer VPNs would take each other's cluster away
            up = self._nmcli("-t", "-g", "NAME", "connection", "show", "--active").stdout.splitlines()
            if any(name.startswith("HPC Hub - ") for name in up):
                raise VpnError(t("backend.vpn.upInTheApp"))
        data = nm_vpn_data(self.cfg)
        names = self._nmcli("-t", "-g", "NAME", "connection", "show").stdout.splitlines()
        errors = split_errors(self.cfg)
        if errors:
            raise VpnError(joined(errors))
        ip = nm_ip_args(self.cfg)
        if self.name in names:
            res = self._nmcli("connection", "modify", "id", self.name, "vpn.data", data, *ip)
        else:
            res = self._nmcli(
                "connection", "add", "type", "vpn", "con-name", self.name,
                "vpn-type", "openconnect", "connection.autoconnect", "no",
                "connection.permissions", f"user:{getpass.getuser()}", "vpn.data", data, *ip,
            )
        if res.returncode != 0:
            raise VpnError(res.stderr.strip() or t("backend.vpn.noProfile"))

    def is_active(self) -> bool:
        res = self._nmcli("-t", "-g", "NAME", "connection", "show", "--active")
        if res.returncode != 0:  # NetworkManager not answering looks like a VPN that is down: say which it is
            self.log(f"vpn: nmcli couldn't list the active connections (exit code {res.returncode}): "
                     f"{res.stderr.strip()[:200]}")
        return self.name in res.stdout.splitlines()

    def authenticate(
        self,
        username: str,
        password: str | Callable[[], str],
        ask: Callable[[str], str | None],
        on_duo: Callable[[], None],
        cancelled: Callable[[], bool] = lambda: False,
        env: dict | None = None,
        duo: Callable[[str, int], str | None] | None = None,
    ) -> dict[str, str]:
        """Log in. Browser (SAML) gateways open the in-app sign-in window via env's askpass. duo(prompt, times):
        the answer to Duo's n-th question (the session's, from Settings' Duo method); without it, a push."""
        v = self.cfg.vpn
        argv = [self.openconnect, "--authenticate", "--protocol", v.protocol]
        if username:
            argv += ["--user", username]
        ext = self.external_browser or ("" if sys.platform.startswith("linux") else browser.vpn_external_browser())
        waiting: list[int] = []
        if ext:
            waiting = end_stale_sign_ins() or []
            argv += ["--external-browser", ext]
        argv += self.extra_args
        if v.useragent:
            argv += ["--useragent", v.useragent]
        if v.authgroup:
            argv += ["--authgroup", v.authgroup]
        argv.append(v.gateway)
        check_ca(argv)

        asked = {prompts.PASSWORD: 0, prompts.DUO: 0}
        self.sms_sent = False
        self.password_refused = False
        no_user = []  # the VPN asked for a username and none is saved (a web sign-in never asks: for_connect)
        said: list[str] = []  # openconnect's messages so far: the certificate question's server and pin
        unchecked: list[str] = []  # a server whose certificate HPC Hub's own check didn't vouch for
        since: list[str] = []  # openconnect's messages since the last question: a form's message (Duo's menu)

        def log(line: str) -> None:
            said.append(line)
            since.append(line.removeprefix("vpn: "))
            self.log(line)
            # openconnect 9.12 says so and then waits for the browser anyway (hpke.c), until the sign-in's 300 s run
            # out: the app's own sign-in page takes over now
            if NO_BROWSER.search(line):
                raise NeedsWebLogin("VPN wants web sign-in")

        def answer(prompt: str) -> str | None:
            message = "\n".join(since)
            since.clear()
            if CERT_QUESTION.search(prompt):
                return self._certificate(said, unchecked)
            kind = prompts.classify(prompt)
            if kind == prompts.PASSWORD and asked[prompts.PASSWORD] and prompts.duo_menu(message):
                kind = prompts.DUO  # ocserv labels a RADIUS challenge's field "Password:": Duo's menu says what it is
            if kind == prompts.CHANGE and asked[prompts.PASSWORD]:  # the password was right, but it has expired
                raise VpnError(t("backend.vpn.passwordExpired"))
            if kind == prompts.USERNAME:
                if not username:
                    no_user.append(prompt)
                    raise VpnError(t("backend.vpn.needsUsername", name=self.cfg.name))
                return username
            if kind == prompts.GROUP:
                return prompts.group_choice(prompt, v.authgroup)
            if kind == prompts.DUO:
                asked[kind] += 1
                on_duo()
                # ocserv shows a RADIUS challenge's text (Duo's menu) as the form's message, before "Password2:"
                prompt = f"{message}\n{prompt}" if message.strip() else prompt
                if duo:
                    reply = duo(prompt, asked[kind])
                else:
                    action, reply = prompts.duo_action(prompt, self.cfg.duo_answer, asked[kind])
                    reply = reply if action == prompts.SEND else None
                if reply and reply.lower() == "sms":
                    self.sms_sent = True  # a VPN without a menu fails now, having texted the codes
                return reply
            if kind in asked:
                asked[kind] += 1
                if asked[kind] > 1:  # rejected once; don't hammer the account
                    if self.sms_sent:  # a VPN without a menu fails on "sms": the session signs in again with a code
                        return None
                    no = [why for line in message.splitlines() if (why := duo_said_no(line))]
                    if no:  # Duo said no in its own words, after the right password: it is kept
                        raise VpnError(t("backend.connect.duoTooSlow") if no[-1] == "timeout"
                                       else t("backend.vpn.duoDenied"))
                    if asked[prompts.DUO]:  # no word from Duo: its no, or a password refused by a server that asks
                        raise VpnError(t("backend.vpn.duoOrPassword"))  # Duo even after a wrong one: neither blamed
                    self.password_refused = True
                    raise VpnError(t("backend.vpn.rejectedPassword"))
                if callable(password):  # asked only now that the VPN wants it (Remember password off)
                    return password() or None
                return password
            return ask(prompt)

        code, out, err = run_interactive(argv, answer, log, timeout=300, cancelled=cancelled, env=env,
                                         with_window=self.external_browser in (str(SSO_BIN), str(ASKPASS_BIN)))
        result = parse_auth_output(out)
        if code != 0 or "COOKIE" not in result:
            if unchecked:
                raise VpnError(t("backend.vpn.certUnchecked", server=unchecked[0], who=self.cfg.who))
            no_port = next((m.group(1) for line in err if (m := NO_PORT.search(line))), None)
            if no_port is not None and self.without_port:
                self.without_port(no_port)
                raise NeedsWebLogin("VPN wants web sign-in")
            no_port = port_trouble(no_port) if no_port else ""
            if waiting and (IN_USE in no_port or any(IN_USE in line for line in err)):
                raise VpnError(t("backend.vpn.otherSignIn", number=waiting[0]))
            if IN_USE in no_port:
                raise VpnError(t("backend.vpn.portTaken"))
            if NO_IPV6.search(no_port):
                raise VpnError(t("backend.vpn.portNoIpv6"))
            if no_port:
                raise VpnError(t("backend.vpn.loginFailed", reason=f"port {PORT}: {no_port}"))
            if any("No SSO handler" in line or NO_BROWSER.search(line) for line in err):
                raise NeedsWebLogin("VPN wants web sign-in")
            if no_user:
                raise VpnError(t("backend.vpn.needsUsername", name=self.cfg.name))
            if asked[prompts.PASSWORD] > 1:
                raise VpnError(t("backend.vpn.rejectedPassword"))
            tail = next((line for line in reversed(err) if line.strip()), "")
            raise VpnError(t("backend.vpn.loginFailed", reason=tail) if tail else t("backend.vpn.loginFailedPlain"))
        return result

    def _certificate(self, said: list[str], unchecked: list[str]) -> str:
        """openconnect couldn't check the server's certificate by itself and asks to type yes (2026-12-16, the owner:
        "when I wanted to connect Yale VPN, I had to write yes"; the question went to the prompt box). Its trust
        store can lack a root this computer has (Windows' own store fills in roots when they are first needed).
        HPC Hub checks the server itself, as the VPN's web sign-in does (vpn_sso.server_pin: the system's
        certificate authorities and the server's name): yes only for exactly the key that check vouches for, else
        no, and the card says why. Never asked, never yes without that check."""
        server = next((m.group(1) for line in reversed(said) if (m := CERT_SERVER.search(line))), "")
        pin = next((m.group(1) for line in reversed(said) if (m := CERT_PIN.search(line))), "")
        reason = next((m.group(1).strip() for line in reversed(said) if (m := CERT_REASON.search(line))), "")
        if not server or not pin:
            self.log("vpn: openconnect asked to accept a certificate without saying whose, so HPC Hub said no")
            unchecked.append(server or self.cfg.vpn.gateway)
            return "no"
        gw = urlsplit(self.cfg.vpn.gateway if "//" in self.cfg.vpn.gateway else "//" + self.cfg.vpn.gateway)
        port = (gw.port or 443) if gw.hostname == server else 443
        from . import vpn_sso  # it needs VpnError from here
        try:
            ours = vpn_sso.server_pin(server, port)
        except (vpn_sso.SsoError, OSError, ValueError) as e:
            ours, why = "", str(e)
        else:
            why = "its key is another one" if ours != pin else ""
        if ours == pin:
            self.log(f"vpn: openconnect couldn't check {server}'s certificate by itself ({reason or 'no reason'}); "
                     "HPC Hub's own check of it passed, so it goes on")
            return "yes"
        self.log(f"vpn: {server}'s certificate didn't pass HPC Hub's check either ({why}), so the VPN stops")
        unchecked.append(server)
        return "no"

    def up(self, auth: dict[str, str], cancelled: Callable[[], bool] = lambda: False) -> None:
        if cancelled():
            raise VpnError(t("backend.vpn.cancelled"))
        secrets = nm_secrets(auth, self.cfg.vpn.gateway)
        if not is_server_pin(secrets["gwcert"]):  # the tunnel checks the server against the sign-in's pin, always
            raise VpnError(t("backend.vpn.noServerPin"))
        body = "".join(f"vpn.secrets.{k}:{v}\n" for k, v in secrets.items())
        fd, path = tempfile.mkstemp(dir=runtime_dir(), prefix="nm-")
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(body)
            res = self._nmcli("connection", "up", "id", self.name, "passwd-file", path, timeout=120)
        finally:
            os.unlink(path)
        if res.returncode != 0:
            raise VpnError(res.stderr.strip() or t("backend.vpn.tunnelDown"))

    def resume(self, cancelled: Callable[[], bool] = lambda: False) -> bool:
        """Start a VPN that is up but carries nothing again, asking nothing. Only HPC Hub's own tunnels can
        (vpn_android); False: it has to sign in again."""
        return False

    def nudge(self) -> bool:
        """Tell the VPN to reconnect now with the sign-in it has. False: this one can't be told (only HPC Hub's own)."""
        return False

    def down(self) -> None:
        if self.is_active():
            res = self._nmcli("connection", "down", "id", self.name)
            if res.returncode != 0:
                self.log(f"vpn: nmcli couldn't stop the VPN (exit code {res.returncode}): {res.stderr.strip()[:200]}")
