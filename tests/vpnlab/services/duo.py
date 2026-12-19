"""The lab's fake Duo: one brain behind every Duo question, so a test can count every push wherever it came from.

- RADIUS (UDP 1812), as a Duo authentication proxy speaks it: the VPN gateway (ocserv, gw-a) and the login node's
  sshd (pam_radius_auth) send the username and password here. The password is checked, then either a push goes out
  at once ("auto", Duo's automatic push) or an Access-Challenge carries Duo's menu ("challenge"), whose answer
  (1 push, 2 phone call, 3 texts, or a passcode) comes back in the next Access-Request.
- The web sign-in's Duo page (idp.py) asks over HTTP: POST /web/push, GET /web/status.
- Tests steer it and read it over HTTP (port 8080): /mode, /style, /maintenance, /pushes, /reset. The login
  node's PAM reads /said: why Duo last refused, which pam_duo shows and pam_radius_auth doesn't.

Modes per user, or per user and origin (vpn, ssh, web): approve, deny, after:N (approve after N s), timeout:N (no
answer, refused after N s), disabled, locked, passcode:CODE (only that passcode is taken; pushes are approved).
Made-up user and texts only."""

import hashlib
import hmac
import os
import secrets
import socket
import struct
import threading
import time

from common import Handler, env, log, serve

NAME = "duo"
USER = env("LAB_USER", "jdoe")
PASSWORD = env("LAB_PASSWORD", "lab-password")
SECRET = env("LAB_RADIUS_SECRET", "lab-radius-secret").encode()

ACCESS_REQUEST, ACCESS_ACCEPT, ACCESS_REJECT, ACCESS_CHALLENGE = 1, 2, 3, 11
USER_NAME, USER_PASSWORD, REPLY_MESSAGE, STATE, NAS_IDENTIFIER, MESSAGE_AUTHENTICATOR = 1, 2, 18, 24, 32, 80

MENU = ("Duo two-factor login for {user}\n\nEnter a passcode or select one of the following options:\n\n"
        " 1. Duo Push to XXX-XXX-1234\n 2. Phone call to XXX-XXX-1234\n 3. SMS passcodes to XXX-XXX-1234\n\n"
        "Passcode or option (1-3): ")
DENIED = "Login request denied."
TIMED_OUT = "Login request timed out."
DISABLED = "Your account is disabled and cannot access this application. Please contact your IT help desk."
LOCKED = "Your account has been locked out due to excessive authentication failures."


class Brain:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.modes: dict[str, str] = {}  # "user" or "user@origin" (vpn, ssh, web) -> mode
            self.styles = {"vpn": "auto", "ssh": "challenge"}
            self.maintenance = False
            self.pushes: list[dict] = []  # every push or call: user, origin (vpn, ssh, web), kind, at, result
            self.tries: list[dict] = []  # every first-factor try: user, origin, ok
            self.challenges: dict[bytes, str] = {}  # RADIUS State -> user
            self.web: dict[str, dict] = {}  # web push transaction -> its state
            self.said: dict[str, str] = {}  # "user@origin" -> why Duo last refused (not a wrong password)

    def mode(self, user: str, origin: str) -> str:
        with self.lock:
            return self.modes.get(f"{user}@{origin}") or self.modes.get(user, "approve")

    def first_factor(self, user: str, password: str, origin: str) -> tuple[bool, str]:
        ok = user == USER and password == PASSWORD
        with self.lock:
            self.tries.append({"user": user, "origin": origin, "ok": ok, "at": time.time()})
            refuse = self.maintenance and origin == "ssh"
        return ok and not refuse, "" if ok else "Wrong username or password"

    def account_off(self, user: str, origin: str) -> str:
        mode = self.mode(user, origin)
        return DISABLED if mode == "disabled" else LOCKED if mode == "locked" else ""

    def push(self, user: str, origin: str, kind: str = "push") -> tuple[bool, str]:
        """Send a push (or call) and wait for its answer, as the mode says."""
        mode = self.mode(user, origin)
        entry = {"user": user, "origin": origin, "kind": kind, "at": time.time(), "result": "waiting"}
        with self.lock:
            self.pushes.append(entry)
        log(NAME, f"{kind} to {user} for {origin} (mode {mode})")
        ok, said = True, ""
        if mode.startswith("after:"):
            time.sleep(float(mode.split(":", 1)[1]))
        elif mode.startswith("timeout:"):
            time.sleep(float(mode.split(":", 1)[1]))
            ok, said = False, TIMED_OUT
        elif mode == "deny":
            time.sleep(0.5)
            ok, said = False, DENIED
        else:
            time.sleep(0.5)
        with self.lock:
            entry["result"] = "approved" if ok else ("timeout" if said == TIMED_OUT else "denied")
        return ok, said

    def passcode(self, user: str, origin: str, code: str) -> bool:
        mode = self.mode(user, origin)
        return mode.startswith("passcode:") and code == mode.split(":", 1)[1]

    def snapshot(self) -> dict:
        with self.lock:
            return {"pushes": list(self.pushes), "tries": list(self.tries), "modes": dict(self.modes),
                    "styles": dict(self.styles), "maintenance": self.maintenance}


BRAIN = Brain()


# -- RADIUS ----------------------------------------------------------------------------------------------------

def attributes(data: bytes) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i + 2 <= len(data):
        kind, size = data[i], data[i + 1]
        if size < 2:
            break
        out.append((kind, data[i + 2:i + size]))
        i += size
    return out


def hidden_password(value: bytes, authenticator: bytes) -> str:
    """User-Password (RFC 2865 5.2): 16-byte blocks XORed with MD5(secret + the previous block)."""
    out, last = b"", authenticator
    for i in range(0, len(value), 16):
        block = value[i:i + 16]
        # RFC 2865 fixes MD5 here, so the fake RADIUS server has to use it too (a test-only fake, no real secret)
        pad = hashlib.md5(SECRET + last).digest()
        out += bytes(a ^ b for a, b in zip(block, pad))
        last = block
    return out.rstrip(b"\0").decode(errors="replace")


def packet(code: int, ident: int, request_auth: bytes, attrs: list[tuple[int, bytes]]) -> bytes:
    """A reply with a Message-Authenticator (RFC 3579; clients fixed for BlastRADIUS may insist) and its Response
    Authenticator."""
    body = b"".join(struct.pack("BB", k, len(v) + 2) + v for k, v in attrs)
    body += struct.pack("BB", MESSAGE_AUTHENTICATOR, 18) + b"\0" * 16
    head = struct.pack("!BBH", code, ident, 20 + len(body))
    mac = hmac.new(SECRET, head + request_auth + body, hashlib.md5).digest()
    body = body[:-16] + mac
    # RFC 2865 3's Response Authenticator is MD5 by definition: a test-only fake server, no real secret
    response_auth = hashlib.md5(head + request_auth + body + SECRET).digest()
    return head + response_auth + body


def messages(text: str) -> list[tuple[int, bytes]]:
    data = text.encode()
    return [(REPLY_MESSAGE, data[i:i + 253]) for i in range(0, len(data), 253)] if data else []


def origin_of(nas: str) -> str:
    return "vpn" if nas.startswith("gw") else "ssh"


def answer(data: bytes) -> bytes | None:
    if len(data) < 20 or data[0] != ACCESS_REQUEST:
        return None
    ident, request_auth = data[1], data[4:20]
    attrs = dict(attributes(data[20:]))
    user = attrs.get(USER_NAME, b"").decode(errors="replace")
    password = hidden_password(attrs.get(USER_PASSWORD, b""), request_auth)
    origin = origin_of(attrs.get(NAS_IDENTIFIER, b"").decode(errors="replace"))
    state = attrs.get(STATE)

    def reply(code: int, text: str = "", extra: list[tuple[int, bytes]] | None = None, duo: bool = True) -> bytes:
        log(NAME, f"RADIUS {origin} {user}: {({2: 'accept', 3: 'reject', 11: 'challenge'})[code]} {text[:40]!r}")
        if code == ACCESS_REJECT and duo and text:
            with BRAIN.lock:  # for the login node's PAM to show, as pam_duo does (image/login.sh)
                BRAIN.said[f"{user}@{origin}"] = text
        return packet(code, ident, request_auth, [*(extra or []), *messages(text)])

    if state is None:
        ok, why = BRAIN.first_factor(user, password, origin)
        if not ok:
            return reply(ACCESS_REJECT, why, duo=False)  # the password's no: nothing of Duo's to show
        if off := BRAIN.account_off(user, origin):
            return reply(ACCESS_REJECT, off)
        with BRAIN.lock:
            style = BRAIN.styles.get(origin, "challenge")
        if style == "auto":
            ok, said = BRAIN.push(user, origin)
            return reply(ACCESS_ACCEPT if ok else ACCESS_REJECT, said)
        token = secrets.token_bytes(16)
        with BRAIN.lock:
            BRAIN.challenges[token] = user
        return reply(ACCESS_CHALLENGE, MENU.format(user=user), [(STATE, token)])

    with BRAIN.lock:
        owner = BRAIN.challenges.pop(state, None)
    if owner != user:
        return reply(ACCESS_REJECT, "Unknown sign-in")
    choice = password.strip()
    if choice in ("1", "push", "2", "phone"):
        ok, said = BRAIN.push(user, origin, "push" if choice in ("1", "push") else "phone")
        return reply(ACCESS_ACCEPT if ok else ACCESS_REJECT, said)
    if choice in ("3", "sms"):
        token = secrets.token_bytes(16)
        with BRAIN.lock:
            BRAIN.challenges[token] = user
            BRAIN.pushes.append({"user": user, "origin": origin, "kind": "sms", "at": time.time(), "result": "sent"})
        return reply(ACCESS_CHALLENGE, "New SMS passcodes sent.\n" + MENU.format(user=user), [(STATE, token)])
    if BRAIN.passcode(user, origin, choice):
        return reply(ACCESS_ACCEPT)
    return reply(ACCESS_REJECT, "Incorrect passcode. Please try again.")


def radius(port: int = 1812, addresses: str = "127.0.0.1") -> None:
    """RADIUS on udp port of each of addresses (comma-separated): the container's own address on each lab network
    (compose.yml LAB_DUO_ADDRS), not every interface. Each socket answers on its own thread."""
    socks = []
    for address in [a.strip() for a in addresses.split(",") if a.strip()]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((address, port))
        socks.append(sock)
        log(NAME, f"RADIUS on udp {address}:{port}")
    for sock in socks[1:]:
        threading.Thread(target=answer_on, args=(sock,), daemon=True).start()
    answer_on(socks[0])


def answer_on(sock: socket.socket) -> None:
    seen: dict[tuple, bytes | None] = {}  # (client, id, authenticator) -> the reply, None while it is worked out
    lock = threading.Lock()

    def work(data: bytes, peer, key) -> None:
        try:
            out = answer(data)
        except Exception as e:  # noqa: BLE001 - a lab server: say it and drop that request
            log(NAME, f"RADIUS request failed: {type(e).__name__}: {e}")
            out = None
        with lock:
            seen[key] = out
        if out:
            sock.sendto(out, peer)

    while True:
        data, peer = sock.recvfrom(4096)
        key = (peer, data[1:2], data[4:20])
        with lock:
            if key in seen:  # a retransmit: the answer again, or nothing while the push still waits
                if seen[key]:
                    sock.sendto(seen[key], peer)
                continue
            seen[key] = None
        threading.Thread(target=work, args=(data, peer, key), daemon=True).start()


# -- HTTP: the web sign-in's Duo page, and the tests' controls -------------------------------------------------

class Control(Handler):
    NAME = NAME

    def do_GET(self):
        if self.path_only == "/health":
            return self.send(200, "ok")
        if self.path_only == "/pushes":
            return self.send_json(BRAIN.snapshot())
        if self.path_only == "/said":  # why Duo refused last, once (the login node's PAM shows it)
            with BRAIN.lock:
                text = BRAIN.said.pop(f"{self.query.get('user', '')}@{self.query.get('origin', 'ssh')}", "")
            return self.send(200, text + "\n" if text else "")
        if self.path_only == "/web/status":
            with BRAIN.lock:
                txn = BRAIN.web.get(self.query.get("txn", ""))
            return self.send_json(txn or {"state": "unknown"}, 200 if txn else 404)
        self.send(404, "not found")

    def do_POST(self):
        data = self.json_in()
        if self.path_only == "/reset":
            BRAIN.reset()
            return self.send_json({"ok": True})
        if self.path_only == "/mode":
            with BRAIN.lock:
                who = str(data.get("user") or USER) + (f"@{data['origin']}" if data.get("origin") else "")
                BRAIN.modes[who] = str(data.get("mode") or "approve")
            return self.send_json({"ok": True})
        if self.path_only == "/style":
            with BRAIN.lock:
                BRAIN.styles[str(data.get("origin"))] = str(data.get("style"))
            return self.send_json({"ok": True})
        if self.path_only == "/maintenance":
            with BRAIN.lock:
                BRAIN.maintenance = bool(data.get("on"))
            return self.send_json({"ok": True})
        if self.path_only == "/web/push":
            user = str(data.get("user") or "")
            txn = secrets.token_urlsafe(12)
            off = BRAIN.account_off(user, "web")
            state = {"state": "disabled" if off else "waiting", "message": off}
            with BRAIN.lock:
                BRAIN.web[txn] = state
            if not off:
                def wait():
                    ok, said = BRAIN.push(user, "web")
                    with BRAIN.lock:
                        state.update(state="approved" if ok else "denied", message=said)
                threading.Thread(target=wait, daemon=True).start()
            return self.send_json({"txn": txn})
        self.send(404, "not found")


def main() -> None:
    serve(Control, int(os.environ.get("LAB_DUO_HTTP", "8080")))
    radius(int(os.environ.get("LAB_DUO_RADIUS", "1812")), os.environ.get("LAB_DUO_ADDRS", "127.0.0.1"))


if __name__ == "__main__":
    main()
