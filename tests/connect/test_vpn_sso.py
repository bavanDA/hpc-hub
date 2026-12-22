import json
import urllib.request
from pathlib import Path

import pytest

from hpc_hub.connect import vpn_sso
from hpc_hub.connect.vpn import VpnError

NJIT = """<?xml version="1.0" encoding="UTF-8"?>
<config-auth client="vpn" type="auth-request" aggregate-auth-version="2">
<opaque is-for="sg"><tunnel-group>NJIT</tunnel-group><config-hash>123</config-hash></opaque>
<auth id="main">
<sso-v2-login>https://mfavpn.njit.edu/+CSCOE+/saml/sp/login?ctx=1&#x26;acsamlcap=v2</sso-v2-login>
<sso-v2-login-final>https://mfavpn.njit.edu/+CSCOE+/saml_ac_login.html</sso-v2-login-final>
<sso-v2-token-cookie-name>acSamlv2Token</sso-v2-token-cookie-name>
<sso-v2-error-cookie-name>acSamlv2Error</sso-v2-error-cookie-name>
</auth></config-auth>"""


def test_parse_start():
    s = vpn_sso.parse_start(NJIT, "https://vpn.njit.edu/")
    assert s.login_url == "https://mfavpn.njit.edu/+CSCOE+/saml/sp/login?ctx=1&acsamlcap=v2"
    assert s.final_url.endswith("saml_ac_login.html") and s.token_cookie == "acSamlv2Token"
    assert s.opaque.startswith('<opaque is-for="sg">') and "NJIT" in s.opaque
    assert vpn_sso.parse_start("<config-auth><auth id='main'></auth></config-auth>", "x") is None


def test_start_keeps_post_across_302_redirect():
    """Yale's access.yale.edu returns 302 to vpn3-6.its.yale.edu; POST + XML body must be preserved."""
    import http.server
    import threading

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(("GET", self.path))
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode()
            seen.append(("POST", self.path, body))
            if self.path == "/":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/node4/")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.end_headers()
            self.wfile.write(NJIT.encode())

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        got = vpn_sso.start(f"http://127.0.0.1:{srv.server_port}/", "AnyConnect Linux_64 4.10.07061")
    finally:
        srv.shutdown()
        srv.server_close()

    assert got is not None
    assert got.gateway_url == f"http://127.0.0.1:{srv.server_port}/node4/"
    assert [x[:2] for x in seen] == [("POST", "/"), ("POST", "/node4/")]
    assert f"<group-access>http://127.0.0.1:{srv.server_port}/node4</group-access>" in seen[1][2]


def test_start_follows_relative_302_redirect():
    import http.server
    import threading

    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode()
            seen.append((self.path, body))
            if self.path == "/":
                self.send_response(302)
                self.send_header("Location", "/group/login")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.end_headers()
            self.wfile.write(NJIT.encode())

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        got = vpn_sso.start(f"http://127.0.0.1:{srv.server_port}/", "AnyConnect Linux_64 4.10.07061")
    finally:
        srv.shutdown()
        srv.server_close()

    assert got is not None
    assert got.gateway_url == f"http://127.0.0.1:{srv.server_port}/group/login"
    assert [p for p, _ in seen] == ["/", "/group/login"]
    assert f"<group-access>http://127.0.0.1:{srv.server_port}/group/login</group-access>" in seen[1][1]


def test_redirect_refuses_https_to_http_downgrade():
    import urllib.error
    import urllib.request

    handler = vpn_sso._KeepPostRedirect()
    req = urllib.request.Request("https://access.yale.edu/", data=b"<xml/>", method="POST")
    with pytest.raises(urllib.error.URLError, match="insecure HTTP redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://vpn3-6.its.yale.edu/")


def test_finish_body_and_session():
    body = vpn_sso.finish_body('<opaque is-for="sg">o</opaque>', "tok&<")
    assert "<sso-token>tok&amp;&lt;</sso-token>" in body and '<opaque is-for="sg">o</opaque>' in body
    ok = '<config-auth type="complete"><auth id="success"></auth><session-token>ABC@123</session-token></config-auth>'
    assert vpn_sso.parse_session(ok) == "webvpn=ABC@123"  # named, as openconnect keeps it
    with pytest.raises(vpn_sso.SsoError, match="Login failed"):
        vpn_sso.parse_session("<config-auth><auth id='main'><error>Login failed</error></auth></config-auth>")


def test_server_pin_format(monkeypatch):
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "vpn.test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    der = cert.public_bytes(serialization.Encoding.DER)

    class FakeTls:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def getpeercert(self, binary_form=False): return der

    class FakeCtx:
        def wrap_socket(self, raw, server_hostname=None): return FakeTls()

    monkeypatch.setattr(vpn_sso.ssl, "create_default_context", lambda: FakeCtx())
    monkeypatch.setattr(vpn_sso.socket, "create_connection", lambda *a, **k: FakeTls())
    import base64
    import hashlib
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    assert vpn_sso.server_pin("vpn.test") == "pin-sha256:" + base64.b64encode(hashlib.sha256(spki).digest()).decode()


def test_sign_in_tls_is_at_least_1_2_and_checks_the_server(monkeypatch):
    """CodeQL alert #7: the sign-in's TLS never allows TLS 1.0 or 1.1, whatever the Python or OpenSSL default."""
    import ssl
    ctx = vpn_sso.tls_context()
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    https = [h for h in vpn_sso._OPENER.handlers if isinstance(h, vpn_sso.urllib.request.HTTPSHandler)]
    assert len(https) == 1 and https[0]._context.minimum_version >= ssl.TLSVersion.TLSv1_2

    class Loose:  # a build whose default still allowed the oldest TLS
        minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED

    monkeypatch.setattr(vpn_sso.ssl, "create_default_context", Loose)
    assert vpn_sso.tls_context().minimum_version == ssl.TLSVersion.TLSv1_2


def test_password_only_goes_to_the_sign_in_site():
    pytest.importorskip("gi")
    from hpc_hub.connect.sso import may_fill, site
    start = "https://vpn.uni.edu/+CSCOE+/saml/sp/login?tgname=x"
    assert site("vpn.uni.edu") == "uni.edu" and site("vpn.ox.ac.uk") == "ox.ac.uk"
    assert may_fill("https://idp.uni.edu/login", start)
    assert may_fill("https://login.microsoftonline.com/abc/saml2", start)
    assert not may_fill("http://idp.uni.edu/login", start)  # not https
    assert not may_fill("https://uni.edu.evil.example/login", start)
    assert not may_fill("https://evil.example/?next=uni.edu", start)
    assert may_fill("https://uni.okta.com/app/saml", start)
    assert not may_fill("https://other.okta.com/app/saml", start)  # anyone can make an Okta tenant


def test_redirect_stays_within_the_gateways_domain():
    """Review of PR #17: POST and its body (the SSO token, on finish) followed a 30x to any https host. A gateway on
    access.example.edu may send it on to vpn3.example.edu, never to evil.example.com."""
    import urllib.request

    from hpc_hub.connect.vpn import VpnError

    handler = vpn_sso._KeepPostRedirect()
    req = urllib.request.Request("https://access.example.edu/", data=b"<sso-token>t</sso-token>", method="POST")
    ok = handler.redirect_request(req, None, 302, "Found", {}, "https://vpn3.its.example.edu/")
    assert ok.full_url == "https://vpn3.its.example.edu/" and ok.data == req.data
    for elsewhere in ("https://evil.example.com/", "https://example.edu.evil.example.com/",
                      "https://notexample.edu/", "https://10.0.0.1/"):
        with pytest.raises(VpnError, match="evil.example.com|notexample.edu|10.0.0.1"):
            handler.redirect_request(req, None, 302, "Found", {}, elsewhere)
    uk = urllib.request.Request("https://vpn.ox.example.ac.uk/", data=b"x", method="POST")
    with pytest.raises(VpnError):
        handler.redirect_request(uk, None, 307, "Found", {}, "https://other.ac.uk/")
    assert handler.redirect_request(uk, None, 307, "Found", {}, "https://vpn2.example.ac.uk/") is not None


# Hosts on a shared suffix belong to different owners (any school under k12.tx.us, any page on
# github.io). The site is the registrable domain by the Public Suffix List, not the last two or three labels.
# tests/connect/psl_cases.json: the list's own tests and HPC Hub's cases, checked by the Rust copies too.
PSL_CASES = json.loads(Path(__file__).with_name("psl_cases.json").read_text(encoding="utf-8"))
NEIGHBOURS = [  # start page, a neighbour on the same public suffix, a page of the start page's own site
    ("https://vpn.uni.k12.tx.us/", "https://other.k12.tx.us/login", "https://idp.uni.k12.tx.us/"),
    ("https://vpn.uni.gob.mx/", "https://other.gob.mx/", "https://sso.uni.gob.mx/"),
    ("https://jdoe.github.io/vpn", "https://other.github.io/", "https://jdoe.github.io/idp"),
    ("https://sso.uni.herokuapp.com/", "https://other.herokuapp.com/", "https://idp.uni.herokuapp.com/"),
    ("https://uni.okta.com/app/vpn", "https://other.okta.com/", "https://uni.okta.com/login"),
    ("https://github.io/", "https://other.github.io/", "https://github.io/login"),
    # a public suffix under the university's own domain (student pages): someone else's site, not the university's
    ("https://vpn.rit.edu/", "https://other.git-pages.rit.edu/login", "https://idp.rit.edu/"),
    ("https://vpn.amazonaws.com/", "https://other.us-east-1.elb.amazonaws.com/", "https://sso.amazonaws.com/"),
]


@pytest.mark.parametrize(("host", "want"), PSL_CASES["official"] + PSL_CASES["ours"])
def test_site_is_the_registrable_domain(host, want):
    assert vpn_sso.site(host) == want


@pytest.mark.parametrize(("start", "neighbour", "own"), NEIGHBOURS)
def test_redirect_never_goes_to_a_neighbour_on_a_shared_suffix(start, neighbour, own):
    handler = vpn_sso._KeepPostRedirect()
    req = urllib.request.Request(start, data=b"<sso-token>t</sso-token>", method="POST")
    with pytest.raises(VpnError):
        handler.redirect_request(req, None, 307, "Found", {}, neighbour)
    assert handler.redirect_request(req, None, 307, "Found", {}, own) is not None


@pytest.mark.parametrize(("start", "neighbour", "own"), NEIGHBOURS)
def test_password_never_goes_to_a_neighbour_on_a_shared_suffix(start, neighbour, own):
    pytest.importorskip("gi")
    from hpc_hub.connect.sso import may_fill
    assert not may_fill(neighbour, start)
    assert may_fill(own, start)


def test_finish_reports_the_host_it_was_redirected_to(monkeypatch):
    s = vpn_sso.SsoStart("https://access.example.edu/", "", "", "acSamlv2Token", "acSamlv2Error", "")
    ok = '<config-auth type="complete"><session-token>ABC@123</session-token></config-auth>'
    monkeypatch.setattr(vpn_sso, "_post", lambda url, body, ua: ("https://vpn3.example.edu/node", ok, []))
    assert vpn_sso.finish(s, "tok", "ua") == ("webvpn=ABC@123", "vpn3.example.edu")
