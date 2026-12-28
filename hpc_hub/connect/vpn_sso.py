"""AnyConnect SAML sign-in done by the app (servers whose SSO openconnect can't drive, e.g. NJIT).

1. init: ask the gateway for its SSO login URL
2. the app shows that page and reads the token cookie when it reaches the final URL
3. finish: trade the token for the VPN session cookie
"""

import base64
import hashlib
import re
import select
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html import unescape
from xml.sax.saxutils import escape

from ..core.text import t
from . import network
from .psl import registrable, same_site
from .vpn import VpnError

VERSION = "4.10.07061"
GATEWAY_WAIT = 5.0  # seconds for the VPN server to answer with its certificate (gateway_answers)


class SsoError(Exception):
    pass


@dataclass
class SsoStart:
    gateway_url: str
    login_url: str
    final_url: str
    token_cookie: str
    error_cookie: str
    opaque: str
    reuse: bool = False  # a token cookie already there counts (a portal's session), not just a new one


def site(host: str) -> str:
    """The registrable domain of host by the Public Suffix List (psl.py): vpn3.its.yale.edu -> yale.edu, "" for a
    public suffix itself; an address stands for itself."""
    return registrable(host)


class _KeepPostRedirect(urllib.request.HTTPRedirectHandler):
    """AnyConnect load balancers (Yale's access.yale.edu -> vpn3-6.its.yale.edu) answer POST / with 302.
    urllib's default handler turns 302 POST into GET, which AnyConnect rejects with HTTP 404. Re-POST the
    same XML body and AnyConnect headers to the redirected gateway (updating <group-access> on init).
    The body holds the SSO token on finish, so a redirect only goes on within the gateway's own site (each hop
    within the one before, so all within the first): never to another domain (review of PR #17)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        if old.scheme.lower() == "https" and new.scheme.lower() != "https":
            raise urllib.error.URLError("Refusing insecure HTTP redirect during VPN sign-in")
        if not new.hostname or not same_site(new.hostname, old.hostname or ""):
            raise VpnError(t("backend.vpn.redirectElsewhere", gateway=old.hostname or "", host=new.hostname or newurl))
        if code in (301, 302, 303, 307, 308) and req.get_method() == "POST":
            data = req.data
            if isinstance(data, (bytes, bytearray)) and b"<group-access>" in data:
                clean = newurl.rstrip("/")
                data = re.sub(
                    rb"<group-access>.*?</group-access>",
                    f"<group-access>{escape(clean)}</group-access>".encode(),
                    data,
                    flags=re.S,
                )
            new_headers = {k: v for k, v in req.header_items() if k.lower() not in ("host", "content-length")}
            return urllib.request.Request(newurl, data=data, method="POST", headers=new_headers)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def tls_context() -> ssl.SSLContext:
    """The TLS every VPN sign-in request uses: certificates and host names checked, TLS 1.2 at least (Python's own
    default since 3.10, said here so the build's Python or OpenSSL can't lower it; every university gateway and
    sign-in page speaks 1.2)."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


_OPENER = urllib.request.build_opener(_KeepPostRedirect, urllib.request.HTTPSHandler(context=tls_context()))


def _post(url: str, body: str, useragent: str) -> tuple[str, str, list[str]]:
    """(the URL that answered, its body, its Set-Cookie headers)."""
    req = urllib.request.Request(url, data=body.encode(), method="POST", headers={
        "User-Agent": useragent, "X-Transcend-Version": "1", "X-Aggregate-Auth": "1",
        "X-Support-HTTP-Auth": "true", "Content-Type": "application/x-www-form-urlencoded", "Accept": "*/*"})
    try:
        with _OPENER.open(req, timeout=30) as r:
            return r.geturl(), r.read().decode(errors="replace"), r.headers.get_all("Set-Cookie") or []
    except OSError as e:
        raise SsoError(t("backend.vpn.cannotReachServer", error=str(e))) from e


def _tag(xml: str, name: str) -> str:
    """What the tag holds, "" when it has no end: then none after it has one either, so the first one tells."""
    m = re.search(rf"<{name}[^>]*(?:>(.*?)(</{name}>|\Z)|\Z)", xml, re.S)
    return unescape(m.group(1).strip()) if m and m.group(2) else ""


def init_body(gateway_url: str) -> str:
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<config-auth client="vpn" type="init" aggregate-auth-version="2">'
            f'<version who="vpn">{VERSION}</version><device-id>linux-64</device-id>'
            f'<group-access>{escape(gateway_url)}</group-access>'
            f'<capabilities><auth-method>single-sign-on-v2</auth-method></capabilities></config-auth>')


def finish_body(opaque: str, token: str) -> str:
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<config-auth client="vpn" type="auth-reply" aggregate-auth-version="2">'
            f'<version who="vpn">{VERSION}</version><device-id>linux-64</device-id>'
            f'<session-token/><session-id/>{opaque}'
            f'<auth><sso-token>{escape(token)}</sso-token></auth></config-auth>')


def parse_start(xml: str, gateway_url: str) -> SsoStart | None:
    login = _tag(xml, "sso-v2-login")
    if not login:
        return None
    m = re.search(r"<opaque is-for=\"sg\">.*?</opaque>", xml[:xml.rfind("</opaque>") + len("</opaque>")], re.S)
    return SsoStart(gateway_url, login, _tag(xml, "sso-v2-login-final"),
                    _tag(xml, "sso-v2-token-cookie-name") or "acSamlv2Token",
                    _tag(xml, "sso-v2-error-cookie-name") or "acSamlv2Error", m.group(0) if m else "")


def webvpn_cookie(set_cookies: list[str]) -> str:
    """The session in "Set-Cookie: webvpn=...", the last one that isn't empty (ocserv clears it first, then sets it)."""
    found = ""
    for header in set_cookies:
        name, _, rest = header.partition("=")
        if name.strip().lower() == "webvpn":
            value = rest.split(";", 1)[0].strip()
            found = value or found
    return found


def parse_session(xml: str, set_cookies: list[str] = ()) -> str:
    """The VPN session: an ASA's <session-token>, or ocserv's, which comes only as Set-Cookie: webvpn=."""
    token = _tag(xml, "session-token") or webvpn_cookie(list(set_cookies))
    if token:
        # named: openconnect splits the cookie it's given on its first '=', and ocserv's is base64, often ending in
        # one; "webvpn=<token>" is what openconnect itself keeps a session-token as, so an ASA's is the same to it
        return f"webvpn={token}"
    msg = _tag(xml, "message") or _tag(xml, "error") or t("backend.vpn.signInRefused")
    raise SsoError(msg)


def start(gateway: str, useragent: str) -> SsoStart | None:
    url = gateway if "://" in gateway else f"https://{gateway}/"
    final_url, xml, _ = _post(url, init_body(url.rstrip("/")), useragent)
    return parse_start(xml, final_url)


def server_pin(host: str, port: int = 443) -> str:
    """openconnect-style pin-sha256 of the server's public key (NetworkManager needs it)."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    ctx = tls_context()
    try:
        with (socket.create_connection((host, port), timeout=20) as raw,
              ctx.wrap_socket(raw, server_hostname=host) as tls):
            der = tls.getpeercert(binary_form=True)
    except OSError as e:
        raise SsoError(t("backend.vpn.cannotCheckCertificate", error=str(e))) from e
    public = x509.load_der_x509_certificate(der).public_key()
    spki = public.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return "pin-sha256:" + base64.b64encode(hashlib.sha256(spki).digest()).decode()


def gateway_answers(host: str, port: int = 443, timeout: float | None = None) -> bool:
    """The VPN's own server is there: it finishes a TLS handshake with a trusted certificate for its name. An open
    port isn't enough: a Wi-Fi's sign-in page takes every connection, and some answer TLS with their own certificate.
    False too when it can't be told. timeout: for the whole handshake; stops within ~0.1 s (network.cancel_with)."""
    timeout = GATEWAY_WAIT if timeout is None else timeout
    try:
        ctx = tls_context()
        with (network.connect_socket(host, port, timeout=timeout) as raw,
              ctx.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False) as tls):
            tls.setblocking(False)
            deadline = time.monotonic() + timeout
            while not network.is_cancelled() and time.monotonic() < deadline:
                try:
                    tls.do_handshake()
                    return True
                except ssl.SSLWantReadError:
                    select.select([tls], [], [], 0.1)
                except ssl.SSLWantWriteError:
                    select.select([], [tls], [], 0.1)
    except (OSError, ValueError):  # quiet: not that server, or it can't be told: the VPN isn't blamed
        pass
    return False


def finish(s: SsoStart, token: str, useragent: str) -> tuple[str, str]:
    """Returns (session cookie, host to connect to): the one that answered, if the gateway sent it on."""
    final_url, xml, cookies = _post(s.gateway_url, finish_body(s.opaque, token), useragent)
    host = urllib.parse.urlsplit(final_url or "").hostname or urllib.parse.urlsplit(s.gateway_url).hostname
    return parse_session(xml, cookies), host or ""
