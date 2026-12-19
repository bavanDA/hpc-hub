"""The lab's identity provider (idp.example.edu): a tiny OpenID Connect provider for ocserv's browser sign-in
(auth = "oidc[...,mode=browser]", the Cisco sso-v2 flow university SAML VPNs use), with sign-in pages of the same
shape as real ones (no real names, logos or texts) and the fake Duo's page after the password.

Page families, as the fill-in script of HPC Hub's sign-in window meets them (sso.py STEP_JS):
- two-step: a username page (input name=username, button type=submit), then a password page
- one-box: one box at a time with a submit id (input name=loginfmt, input#idSIButton9), then "Stay signed in?"

Faults (POST /ctl/fault): locked (the account is locked after the password), error500 (the sign-in page fails),
remember (a second sign-in in the same browser finishes with no page). Tokens are RS256 JWTs with the nonce ocserv
asked for; the code exchange checks PKCE (S256) and the client secret."""

import base64
import hashlib
import html
import json
import secrets
import threading
import time
import urllib.request
from urllib.parse import urlencode, urlsplit

from common import Handler, env, forever, log, serve
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

NAME = "idp"
ISSUER = env("LAB_IDP_ISSUER", "https://idp.example.edu")
CLIENT_ID = env("LAB_OIDC_CLIENT", "ocserv")
CLIENT_SECRET = env("LAB_OIDC_SECRET", "")
REDIRECTS = [u for u in env("LAB_OIDC_REDIRECTS", "https://vpn4.example.edu/sso/callback").split(",") if u]
USER = env("LAB_USER", "jdoe")
PASSWORD = env("LAB_PASSWORD", "lab-password")
DUO = env("LAB_DUO_URL", "http://duo.example.edu:8080")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "lab-" + secrets.token_hex(4)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt(claims: dict) -> str:
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": KID}).encode())
    body = b64(json.dumps(claims).encode())
    sig = KEY.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64(sig)}"


def jwks() -> dict:
    nums = KEY.public_key().public_numbers()
    n = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
    e = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
    return {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": KID, "n": b64(n), "e": b64(e)}]}


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.family = "two-step"
        self.fault = ""
        self.txns: dict[str, dict] = {}  # sign-in in progress (from /authorize) -> its request
        self.codes: dict[str, dict] = {}  # code -> the request it answers
        self.sessions: set[str] = set()  # "remember": browser sessions that skip the pages
        self.log: list[dict] = []  # what happened, for the tests: page, login, token, error


S = State()


def note(event: str, **more) -> None:
    with S.lock:
        S.log.append({"event": event, "at": time.time(), **more})
    log(NAME, f"{event} {more}")


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
            f"<body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>")


def hidden(txn: str) -> str:
    return f"<input type='hidden' name='txn' value='{html.escape(txn)}'>"


class Idp(Handler):
    NAME = NAME

    # -- OpenID Connect ------------------------------------------------------------------------------------
    def do_GET(self):
        path = self.path_only
        if path == "/health":
            return self.send(200, "ok")
        if path == "/.well-known/openid-configuration":
            return self.send_json({
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks",
                "response_types_supported": ["code"], "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"], "scopes_supported": ["openid", "profile"],
                "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic", "none"],
                "code_challenge_methods_supported": ["S256"], "claims_supported": ["sub", "preferred_username"]})
        if path == "/jwks":
            return self.send_json(jwks())
        if path == "/authorize":
            return self.authorize()
        if path == "/duo":
            return self.duo_page(self.query.get("txn", ""))
        if path == "/ctl/log":
            with S.lock:
                return self.send_json({"log": list(S.log), "family": S.family, "fault": S.fault})
        self.send(404, "not found")

    def authorize(self):
        q = self.query
        with S.lock:
            fault = S.fault
        note("authorize", client=q.get("client_id"))
        if fault == "error500":
            return self.html(page("Something went wrong", "<p>Sign-in is not available right now.</p>"), 500)
        if q.get("client_id") != CLIENT_ID or q.get("redirect_uri") not in REDIRECTS:
            return self.html(page("Unknown application", "<p>This application is not registered.</p>"), 400)
        if q.get("response_type") != "code":
            return self.html(page("Unsupported request", "<p>Only the code flow is offered.</p>"), 400)
        txn = secrets.token_urlsafe(12)
        request = {k: q.get(k, "") for k in ("redirect_uri", "state", "nonce", "code_challenge",
                                             "code_challenge_method")}
        with S.lock:
            S.txns[txn] = request
            remembered = fault == "remember" and self.cookies().get("idp_session") in S.sessions
        if remembered:
            note("remembered")
            return self.give_code(txn)
        self.user_page(txn)

    def user_page(self, txn: str, error: str = ""):
        with S.lock:
            family = S.family
        err = f"<p class='error' role='alert'>{html.escape(error)}</p>" if error else ""
        if family == "one-box":
            body = (f"{err}<form method='post' action='/login/user'>{hidden(txn)}"
                    "<input type='email' name='loginfmt' placeholder='someone@example.edu'>"
                    "<input type='submit' id='idSIButton9' value='Next'></form>")
        else:
            body = (f"{err}<form method='post' action='/login/user'>{hidden(txn)}"
                    "<label>Username <input type='text' name='username' autocomplete='username'></label>"
                    "<button type='submit'>Next</button></form>")
        note("page", page="user", family=family)
        self.html(page("Sign in", body))

    def password_page(self, txn: str, user: str, error: str = ""):
        with S.lock:
            family = S.family
        err = f"<p class='error' role='alert'>{html.escape(error)}</p>" if error else ""
        name = "passwd" if family == "one-box" else "password"
        button = ("<input type='submit' id='idSIButton9' value='Sign in'>" if family == "one-box"
                  else "<button type='submit'>Sign in</button>")
        body = (f"{err}<p>{html.escape(user)}</p><form method='post' action='/login/pass'>{hidden(txn)}"
                f"<input type='password' name='{name}' autocomplete='current-password'>{button}</form>")
        note("page", page="password", family=family)
        self.html(page("Enter password", body))

    def do_POST(self):
        path = self.path_only
        if path.startswith("/ctl/"):
            return self.control(path, self.json_in())
        if path == "/token":
            return self.token()
        form = self.form()
        txn = form.get("txn", "")
        with S.lock:
            request = S.txns.get(txn)
        if request is None:
            return self.html(page("Sign-in expired", "<p>Start again from the VPN.</p>"), 400)
        if path == "/login/user":
            user = (form.get("username") or form.get("loginfmt") or "").strip()
            if not user:
                return self.user_page(txn, "Enter your username.")
            request["user"] = user.split("@")[0] if user.endswith("@example.edu") else user
            return self.password_page(txn, user)
        if path == "/login/pass":
            password = form.get("password") or form.get("passwd") or ""
            note("login", user=request.get("user"), ok=password == PASSWORD and request.get("user") == USER)
            if request.get("user") != USER or password != PASSWORD:
                return self.password_page(txn, request.get("user", ""), "Your username or password is incorrect.")
            with S.lock:
                fault = S.fault
            if fault == "locked":
                return self.html(page("Account locked", "<p>Your account is locked. Contact your IT help desk.</p>"))
            return self.start_duo(txn, request["user"])
        if path == "/login/kmsi":
            return self.give_code(txn, remember=form.get("remember") == "yes")
        self.send(404, "not found")

    # -- Duo, then the code ---------------------------------------------------------------------------------
    def start_duo(self, txn: str, user: str):
        req = urllib.request.Request(f"{DUO}/web/push", data=json.dumps({"user": user}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            push = json.loads(r.read())
        with S.lock:
            S.txns[txn]["duo"] = push["txn"]
        self.redirect(f"/duo?txn={txn}")

    def duo_page(self, txn: str):
        with S.lock:
            request = S.txns.get(txn)
        if not request or "duo" not in request:
            return self.html(page("Sign-in expired", "<p>Start again from the VPN.</p>"), 400)
        with urllib.request.urlopen(f"{DUO}/web/status?txn={request['duo']}", timeout=10) as r:
            status = json.loads(r.read())
        state = status.get("state")
        if state == "approved":
            with S.lock:
                family = S.family
            if family == "one-box":
                body = (f"<form method='post' action='/login/kmsi'>{hidden(txn)}<p>Stay signed in?</p>"
                        "<input type='hidden' name='remember' value='yes'>"
                        "<input type='submit' id='idSIButton9' value='Yes'>"
                        "<input type='button' id='idBtn_Back' value='No'></form>")
                return self.html(page("Stay signed in?", body))
            return self.give_code(txn)
        if state in ("denied", "disabled"):
            note("duo", result=state)
            return self.back_with_error(txn, "access_denied", status.get("message") or "Duo denied the sign-in")
        body = ("<p>Duo Push sent. Approve it on your phone.</p>"
                f"<meta http-equiv='refresh' content='1;url=/duo?txn={html.escape(txn)}'>")
        self.html(page("Check your phone", body), headers=[("X-Lab-Duo", "waiting")])

    def back_with_error(self, txn: str, error: str, said: str):
        with S.lock:
            request = S.txns.pop(txn, None) or {}
        query = urlencode({"error": error, "error_description": said, "state": request.get("state", "")})
        self.redirect(f"{request.get('redirect_uri', REDIRECTS[0])}?{query}")

    def give_code(self, txn: str, remember: bool = False):
        code = secrets.token_urlsafe(24)
        with S.lock:
            request = S.txns.pop(txn)
            S.codes[code] = {**request, "at": time.time()}
            session = ""
            if remember or S.fault == "remember":
                session = secrets.token_urlsafe(16)
                S.sessions.add(session)
        note("code", user=request.get("user"))
        cookie = [("Set-Cookie", f"idp_session={session}; Path=/; Secure; HttpOnly")] if session else []
        query = urlencode({"code": code, "state": request.get("state", "")})
        self.redirect(f"{request['redirect_uri']}?{query}", headers=cookie)

    def token(self):
        form = self.form()
        basic = self.headers.get("Authorization", "")
        client_id, secret = form.get("client_id", ""), form.get("client_secret", "")
        if basic.lower().startswith("basic "):
            client_id, _, secret = base64.b64decode(basic[6:]).decode().partition(":")
        with S.lock:
            request = S.codes.pop(form.get("code", ""), None)
        def refuse(why: str):
            note("token", ok=False, why=why)
            return self.send_json({"error": "invalid_grant", "error_description": why}, 400)
        if form.get("grant_type") != "authorization_code" or request is None:
            return refuse("unknown or used code")
        if client_id != CLIENT_ID or (CLIENT_SECRET and secret != CLIENT_SECRET):
            return refuse("client")
        if form.get("redirect_uri") != request["redirect_uri"]:
            return refuse("redirect_uri")
        if request.get("code_challenge"):
            digest = b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
            if digest != request["code_challenge"]:
                return refuse("PKCE")
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": f"sub-{request['user']}", "aud": CLIENT_ID, "azp": CLIENT_ID, "iat": now,
                  "nbf": now, "exp": now + 3600, "preferred_username": request["user"]}
        if request.get("nonce"):
            claims["nonce"] = request["nonce"]
        note("token", ok=True, user=request["user"])
        self.send_json({"access_token": jwt(claims), "id_token": jwt(claims), "token_type": "Bearer",
                        "expires_in": 3600, "scope": "openid profile"})

    def control(self, path: str, data: dict):
        with S.lock:
            if path == "/ctl/reset":
                S.reset()
            elif path == "/ctl/family":
                S.family = str(data.get("family") or "two-step")
            elif path == "/ctl/fault":
                S.fault = str(data.get("fault") or "")
            else:
                return self.send(404, "not found")
        self.send_json({"ok": True})


def main() -> None:
    serve(Idp, int(env("LAB_IDP_PORT", "443")), env("LAB_CERT"), env("LAB_KEY"))
    host = urlsplit(ISSUER).hostname
    log(NAME, f"issuer {ISSUER} ({host}), client {CLIENT_ID}, redirects {REDIRECTS}")
    forever()


if __name__ == "__main__":
    main()
