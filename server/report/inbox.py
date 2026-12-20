"""The bug report inbox behind report.hpchub.staylazy.app: the app posts a report the person has read and sent; only
the owner can read them back, with the key in KEY_FILE. Standard library only. Reports are untrusted text: they are
stored and listed, never run or rendered here.

The bug board (/report/bugs, board.html and board.js beside this file) groups reports into bugs: reports get a bug's
label, so two people describing the same bug differently count as one bug (one report telling of several bugs is
under each). For each it shows how many reports
and people, on which systems and HPC Hub versions, and whether it is fixed (in which version, by which test). The
page itself holds nothing: it shows the community leaderboard (/community's own files and data), and the board's data
comes from /report/board only with the owner's key, typed on the page. A failed key check is never logged here.

Two wrong keys from one address and that address is never let in again, not even with the right key, and it is not
told: it gets the same 401 as any wrong key (see lockout below). Tools on this machine calling 127.0.0.1 directly
(no X-Real-IP from nginx), such as the reports bot, are never locked out. To let every address try again, on the
server: sudo python3 -I /opt/hpchub-report/inbox.py --unblock-all (or delete lockout.db in the state folder).

A report the app sends while its person is signed in to the community site carries that site token in the
X-HPC-Hub-Account header. The token is never kept: only account_of(token), a SHA-256 the reports bot knows its people
by (hpc-hub-report-bot, Store.app_key), so the bot can count the report for them. Only the owner's key lists it."""

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/hpchub-report"))
KEY_FILE = Path(os.environ.get("REPORT_KEY_FILE", "/etc/hpchub-report/key"))
PORT = int(os.environ.get("REPORT_PORT", "8098"))
MAX_BODY = 4_000_000
MAX_SHOT = 2_500_000  # bytes of PNG
LIMITS = {"kind": 10, "text": 4000, "error": 8000, "log": 20000, "page": 100, "app": 40, "platform": 40, "os": 80,
          "contact": 200}
PER_DAY = 40  # reports from one address in a day
FULL = 500_000_000  # bytes the inbox may use before it turns reports away
PNG = "data:image/png;base64,"
HERE = Path(__file__).resolve().parent

_db_lock = threading.Lock()
_lockout_lock = threading.Lock()
LOCK_AFTER = 2  # wrong keys from one address before it is never let in again
LOCKOUT = "lockout.db"  # in STATE: the addresses' wrong tries, kept as keyed hashes only, and the hash's secret
ACCOUNT_HEADER = "X-HPC-Hub-Account"
SITE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,80}$")  # the community site's tokens (the bot's web.TOKEN)
DIGITS = re.compile(r"[0-9]+")  # a Content-Length: ASCII digits only
MOST_DIGITS = 9  # longer is more than any body taken, and int() refuses past 4300 digits
REPORT_ID = re.compile(r"[0-9]{8}-[0-9a-f]{6}")  # what do_POST makes: the day, then 3 random bytes in hex
PAGES = {"/v1/bugs": ("board.html", "text/html; charset=utf-8"), "/v1/board.js": ("board.js", "text/javascript"),
         "/v1/board.css": ("board.css", "text/css")}  # the board's own files, the only files served by name


def account_of(header: str | None) -> str:
    """What is kept for the site token a report came with: its SHA-256 with the bot's prefix, or "" for none (a
    header that isn't a site token is left out, and the report still comes in)."""
    token = (header or "").strip()
    if not SITE_TOKEN.fullmatch(token):
        return ""
    return hashlib.sha256(("hpc-hub-app:" + token).encode()).hexdigest()


def db() -> sqlite3.Connection:
    STATE.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(STATE / "reports.db", check_same_thread=False)
    con.execute("CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, received INTEGER, who TEXT, kind TEXT, "
                "text TEXT, error TEXT, log TEXT, page TEXT, app TEXT, platform TEXT, os TEXT, contact TEXT, "
                "shot INTEGER, done INTEGER DEFAULT 0)")
    con.execute("CREATE INDEX IF NOT EXISTS by_who ON reports (who, received)")
    have = [r[1] for r in con.execute("PRAGMA table_info(reports)")]
    if "label" not in have:
        con.execute("ALTER TABLE reports ADD COLUMN label TEXT DEFAULT ''")
    if "account" not in have:  # who on the community site sent it (account_of), "" for no one
        con.execute("ALTER TABLE reports ADD COLUMN account TEXT DEFAULT ''")
    con.execute("CREATE TABLE IF NOT EXISTS bugs (id TEXT PRIMARY KEY, title TEXT, status TEXT DEFAULT 'open', "
                "fixed_in TEXT DEFAULT '', test TEXT DEFAULT '', note TEXT DEFAULT '', created INTEGER)")
    con.commit()
    return con


LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")
STATUSES = ("open", "fixed", "wontfix")
BUG_LIMITS = {"title": 200, "fixed_in": 40, "test": 200, "note": 2000}


def save_bug(con: sqlite3.Connection, body: dict) -> dict:
    """Make or change a bug: its label (id), title, status, the version that fixed it, the test that keeps it fixed."""
    bug_id = body.get("id", "")
    if not isinstance(bug_id, str) or not LABEL.fullmatch(bug_id):  # fullmatch: "$" takes a final newline too
        raise ValueError("id: a label like windows-ssh-key (a-z, 0-9 and -)")
    old = con.execute("SELECT title, status, fixed_in, test, note FROM bugs WHERE id=?", (bug_id,)).fetchone()
    bug = dict(zip(["title", "status", "fixed_in", "test", "note"], old or ["", "open", "", "", ""]))
    for k, n in BUG_LIMITS.items():
        if k in body:
            if not isinstance(body[k], str):
                raise ValueError(f"{k} must be text")
            bug[k] = text(body[k].strip()[:n])
    if "status" in body:
        if body["status"] not in STATUSES:
            raise ValueError(f"status is one of {', '.join(STATUSES)}")
        bug["status"] = body["status"]
    if not bug["title"]:
        raise ValueError("title: say what the bug is")
    con.execute("INSERT INTO bugs (id, title, status, fixed_in, test, note, created) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET title=excluded.title, status=excluded.status, "
                "fixed_in=excluded.fixed_in, test=excluded.test, note=excluded.note",
                (bug_id, bug["title"], bug["status"], bug["fixed_in"], bug["test"], bug["note"], int(time.time())))
    _refresh_done(con)
    con.commit()
    return {"id": bug_id, **bug}


def labels_of(value: str | None) -> list[str]:
    """A report's bugs: one report can tell of several (labels are kept space separated)."""
    return (value or "").split()


def _refresh_done(con: sqlite3.Connection, rids: list[str] | None = None) -> None:
    """A report is done when every bug it is under is fixed or closed."""
    open_bugs = {b for (b,) in con.execute("SELECT id FROM bugs WHERE status='open'")}
    where = f" WHERE id IN ({','.join('?' * len(rids))})" if rids else ""
    rows = con.execute("SELECT id, label FROM reports" + where, rids or []).fetchall()
    for rid, value in rows:
        mine = labels_of(value)
        con.execute("UPDATE reports SET done=? WHERE id=?", (int(bool(mine) and not set(mine) & open_bugs), rid))


def label(con: sqlite3.Connection, body: dict) -> dict:
    """Put reports under a bug. add: under this one too (a report telling of several bugs); remove: out of this
    one; neither: only this one ("" takes them out of all). The bug must exist."""
    reports, bug_id = body.get("reports"), body.get("bug", "")
    if isinstance(body.get("report"), str):
        reports = [body["report"]]
    if not isinstance(reports, list) or not reports or not all(isinstance(r, str) for r in reports):
        raise ValueError("report: the report's id (or reports: a list of them)")
    if not isinstance(bug_id, str):
        raise ValueError("bug must be text")
    how = "add" if body.get("add") else "remove" if body.get("remove") else "set"
    if bug_id and how != "remove" and not con.execute("SELECT 1 FROM bugs WHERE id=?", (bug_id,)).fetchone():
        raise ValueError(f"No bug labeled {bug_id}: make it first")
    found = []
    for rid in reports:
        row = con.execute("SELECT label FROM reports WHERE id=?", (rid,)).fetchone()
        if not row:
            continue
        mine = labels_of(row[0])
        if how == "add":
            mine = mine + [bug_id] if bug_id not in mine else mine
        elif how == "remove":
            mine = [b for b in mine if b != bug_id]
        else:
            mine = [bug_id] if bug_id else []
        con.execute("UPDATE reports SET label=? WHERE id=?", (" ".join(mine), rid))
        found.append(rid)
    if not found:
        raise ValueError("No such report")
    _refresh_done(con, found)
    con.commit()
    return {"labeled": len(found), "bug": bug_id}


def _counts(values) -> list[list]:
    """[[value, how many], ...], most first."""
    seen: dict[str, int] = {}
    for v in values:
        v = (v or "").strip() or "unknown"
        seen[v] = seen.get(v, 0) + 1
    return sorted(([k, n] for k, n in seen.items()), key=lambda x: (-x[1], x[0]))


def board(con: sqlite3.Connection) -> dict:
    """Every bug with its reports, people, systems and versions; and the reports not labeled yet."""
    keys = ["id", "received", "who", "kind", "text", "error", "page", "app", "platform", "os", "shot", "label"]
    rows = [dict(zip(keys, r)) for r in con.execute(
        f"SELECT {', '.join(keys)} FROM reports ORDER BY received DESC")]

    def brief(r: dict) -> dict:
        said = (r["text"] or r["error"] or "").strip()
        return {"id": r["id"], "received": r["received"], "kind": r["kind"], "said": said[:600], "page": r["page"],
                "app": r["app"], "platform": r["platform"], "os": r["os"], "shot": r["shot"],
                "bugs": labels_of(r["label"])}

    bugs = []
    for b in con.execute("SELECT id, title, status, fixed_in, test, note, created FROM bugs"):
        bug = dict(zip(["id", "title", "status", "fixed_in", "test", "note", "created"], b))
        mine = [r for r in rows if bug["id"] in labels_of(r["label"])]
        bug.update(reports=len(mine), people=len({r["who"] for r in mine}),
                   systems=_counts(r["os"] or r["platform"] for r in mine),
                   versions=_counts(r["app"] for r in mine),
                   first=min((r["received"] for r in mine), default=None),
                   last=max((r["received"] for r in mine), default=None),
                   items=[brief(r) for r in mine])
        bugs.append(bug)
    bugs.sort(key=lambda b: (b["status"] != "open", -b["reports"], -(b["last"] or 0)))
    loose = [brief(r) for r in rows if not labels_of(r["label"])]
    return {"bugs": bugs, "unlabeled": loose, "reports": len(rows),
            "systems": _counts(r["os"] or r["platform"] for r in rows),
            "versions": _counts(r["app"] for r in rows)}


def _tag(con: sqlite3.Connection, address: str) -> str:
    """An address as kept in the lockout: HMAC with a secret of this server's own, never the address itself."""
    row = con.execute("SELECT v FROM secret").fetchone()
    if row:
        secret = row[0]
    else:
        secret = secrets.token_bytes(32)
        con.execute("INSERT INTO secret (v) VALUES (?)", (secret,))
    return hmac.new(secret, address.encode(), hashlib.sha256).hexdigest()[:32]


def key_try(address: str, right: bool) -> bool:
    """Whether this address may come in: a right key, and fewer than LOCK_AFTER wrong ones from it so far (a right one
    clears them). A refused try from an address is counted whichever key it was, so a locked out address takes the
    same path as a wrong key. The store is opened each time, so deleting it lets everyone in at once."""
    with _lockout_lock:
        try:
            STATE.mkdir(parents=True, exist_ok=True)
            path = STATE / LOCKOUT
            con = sqlite3.connect(path)
            try:
                path.chmod(0o600)
                con.execute("CREATE TABLE IF NOT EXISTS secret (v BLOB)")
                con.execute("CREATE TABLE IF NOT EXISTS wrong (who TEXT PRIMARY KEY, n INTEGER)")
                tag = _tag(con, address)
                row = con.execute("SELECT n FROM wrong WHERE who=?", (tag,)).fetchone()
                tries = row[0] if row else 0
                if right and tries < LOCK_AFTER:
                    con.execute("DELETE FROM wrong WHERE who=?", (tag,))
                    con.commit()
                    return True
                con.execute("INSERT INTO wrong (who, n) VALUES (?, 1) ON CONFLICT(who) DO UPDATE SET n=min(n+1, 1000)",
                            (tag,))
                con.commit()
                return False
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            return False  # no store, no way in (and nothing in the journal)


def unblock_all() -> None:
    """Every address may try the key again (the owner, from the server's shell)."""
    with _lockout_lock:
        (STATE / LOCKOUT).unlink(missing_ok=True)


def used() -> int:
    return sum(f.stat().st_size for f in STATE.rglob("*") if f.is_file())


def shot_file(rid: str) -> Path | None:
    """Where report rid's screenshot is kept, or None for anything that isn't a report id (the id comes from the
    request's path, so it never names a file outside the shots folder)."""
    if not REPORT_ID.fullmatch(rid):
        return None
    shots = os.path.realpath(STATE / "shots")
    f = os.path.realpath(os.path.join(shots, rid + ".png"))
    if not f.startswith(shots + os.sep):
        return None
    return Path(f)


def text(v: str) -> str:
    """v as text sqlite can store: JSON may carry a lone UTF-16 surrogate (\\ud83d, half of a cut emoji, as
    JSON.stringify writes it), which no UTF-8 can hold; it becomes U+FFFD."""
    return v.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def clean(body: dict) -> dict:
    """The fields we keep, as text within their limits; ValueError for a report that isn't one."""
    out = {}
    for k, n in LIMITS.items():
        v = body.get(k, "")
        if not isinstance(v, str):
            raise ValueError(f"{k} must be text")
        out[k] = text(v[:n])
    if out["kind"] not in ("error", "user"):
        raise ValueError("kind must be error or user")
    if not (out["text"].strip() or out["error"].strip()):
        raise ValueError("Say what happened")
    return out


def screenshot(body: dict) -> bytes | None:
    shot = body.get("screenshot")
    if not shot:
        return None
    if not isinstance(shot, str) or not shot.startswith(PNG):
        raise ValueError("screenshot must be a PNG data URL")
    try:
        raw = base64.b64decode(shot[len(PNG):], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("screenshot is not valid base64")
    if len(raw) > MAX_SHOT or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("screenshot is not a PNG under 2.5 MB")
    return raw


class Inbox(BaseHTTPRequestHandler):
    server_version = "hpchub-report"
    sys_version = ""
    con: sqlite3.Connection

    def log_message(self, fmt, *args):  # no addresses or bodies in the journal
        pass

    def answer(self, code: int, data: dict | list) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def who(self) -> str:
        """The sender's address as nginx saw it, hashed with today's date so it is never kept as is."""
        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        return hashlib.sha256(f"{time.strftime('%Y-%m-%d')}|{ip}".encode()).hexdigest()[:16]

    def address(self) -> str | None:
        """Whose key try this is: the address nginx saw (X-Real-IP). None for a tool on this machine or its private
        network calling directly, without nginx (the reports bot): those are never locked out."""
        real = (self.headers.get("X-Real-IP") or "").strip()
        if real:
            return real
        ip = self.client_address[0]
        try:
            direct = ipaddress.ip_address(ip)
        except ValueError:
            return ip
        return None if direct.is_loopback or direct.is_private else ip

    def owner(self) -> bool:
        """The owner's key, from an address not locked out. Every refusal looks the same and none is logged."""
        key = KEY_FILE.read_text().strip() if KEY_FILE.exists() else ""
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        # as bytes: a header with letters beyond ASCII is a wrong key, not an error in the journal
        right = bool(key) and hmac.compare_digest(given.encode("latin-1", "replace"), key.encode())
        address = self.address()
        if address is None or not given:  # no key given is not a try
            return right
        return key_try(address, right)

    def file(self, page: str) -> None:
        """The board's page, script or style (no data in them), by its path in PAGES. The page also loads
        /community/static/*, the same site: 'self' covers it."""
        name, kind = PAGES[page]
        data = (HERE / name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' blob:; base-uri 'none'; form-action 'none'; "
                         "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self, most: int, too_big: str) -> dict | None:
        """The request's JSON object, or None after answering why not. Every step on what the client sent is in
        here, so none can end the handler without an answer: a Content-Length that is no number (411), too big
        (413), JSON nested deeper than Python's recursion limit, or no object (400)."""
        length = (self.headers.get("Content-Length") or "").strip()
        if not DIGITS.fullmatch(length):  # not str.isdigit(): "\u00b2" is a digit to it, and int() refuses it
            self.answer(411 if not length else 400, {"error": "Say the body's length in Content-Length"})
            return None
        try:
            n = int(length) if len(length) <= MOST_DIGITS else most + 1
        except ValueError:  # int() has limits of its own (sys.set_int_max_str_digits): too big all the same
            n = most + 1
        if n <= 0 or n > most:
            self.answer(413, {"error": too_big})
            return None
        try:
            body = json.loads(self.rfile.read(n))
        except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
            self.answer(400, {"error": "Send a JSON object"})
            return None
        if not isinstance(body, dict):
            self.answer(400, {"error": "Send a JSON object"})
            return None
        return body

    def owner_post(self) -> None:
        """The board's changes: a bug (/v1/bugs) or a report's label (/v1/label)."""
        if not self.owner():
            return self.answer(401, {"error": "Not here"})
        body = self.body(100_000, "Too big")
        if body is None:
            return None
        try:
            with _db_lock:
                try:
                    done = save_bug(self.con, body) if self.path == "/v1/bugs" else label(self.con, body)
                except (sqlite3.Error, OSError):  # a full disk: still an answer, and the board says to try again
                    self.con.rollback()
                    return self.answer(503, {"error": "The change could not be kept. Try again later"})
        except ValueError as e:  # sqlite's UnicodeEncodeError too
            return self.answer(400, {"error": str(e)})
        self.answer(200, done)

    def do_POST(self):
        if self.path in ("/v1/bugs", "/v1/label"):
            return self.owner_post()
        if self.path != "/v1/reports":
            return self.answer(404, {"error": "Not here"})
        body = self.body(MAX_BODY, "The report is too big")
        if body is None:
            return None
        try:
            fields, shot = clean(body), screenshot(body)
        except ValueError as e:
            return self.answer(400, {"error": str(e)})
        who, now = self.who(), int(time.time())
        with _db_lock:
            if self.con.execute("SELECT count(*) FROM reports WHERE who=? AND received>?",
                                (who, now - 86400)).fetchone()[0] >= PER_DAY:
                return self.answer(429, {"error": "Too many reports today. Try again tomorrow"})
            if used() > FULL:
                return self.answer(507, {"error": "The inbox is full. Try again later"})
            rid = time.strftime("%Y%m%d-") + secrets.token_hex(3)
            shot_path = STATE / "shots" / f"{rid}.png"
            try:  # a full disk or a taken id: still an answer, and the app says to try again
                if shot:
                    shot_path.parent.mkdir(exist_ok=True)
                    shot_path.write_bytes(shot)
                self.con.execute("INSERT INTO reports (id, received, who, kind, text, error, log, page, app, platform, "
                                 "os, contact, shot, account) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (rid, now, who, *[fields[k] for k in LIMITS], int(bool(shot)),
                                  account_of(self.headers.get(ACCOUNT_HEADER))))
                self.con.commit()
            except (sqlite3.Error, OSError):
                self.con.rollback()
                if shot:  # no report keeps it: the screenshot goes too
                    try:
                        shot_path.unlink(missing_ok=True)
                    except OSError as e:  # the journal says which file stays
                        print(f"inbox: {shot_path.name} stays, of a report not kept: {e.strerror}", file=sys.stderr)
                return self.answer(503, {"error": "The report could not be kept. Try again later"})
        self.answer(201, {"id": rid})

    def do_GET(self):
        if self.path == "/health":
            return self.answer(200, {"ok": True})
        if self.path in PAGES:
            return self.file(self.path)
        if not self.owner():
            return self.answer(401 if self.path.startswith("/v1/") else 404, {"error": "Not here"})
        if self.path.startswith("/v1/reports/") and self.path.endswith("/screenshot"):
            parts = self.path.split("/")
            f = shot_file(parts[3]) if len(parts) == 5 else None
            if f is None or not f.is_file():
                return self.answer(404, {"error": "No screenshot"})
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if self.path.split("?")[0] == "/v1/reports":
            rows = self.con.execute("SELECT id, received, kind, text, error, log, page, app, platform, os, contact, "
                                    "shot, done, label, account FROM reports ORDER BY received DESC "
                                    "LIMIT 200").fetchall()
            keys = ["id", "received", "kind", "text", "error", "log", "page", "app", "platform", "os", "contact",
                    "shot", "done", "label", "account"]
            return self.answer(200, [dict(zip(keys, r)) for r in rows])
        if self.path == "/v1/board":
            with _db_lock:
                return self.answer(200, board(self.con))
        self.answer(404, {"error": "Not here"})


def main() -> None:
    if "--unblock-all" in sys.argv[1:]:
        unblock_all()
        return print("Every address may try the key again.")
    Inbox.con = db()
    ThreadingHTTPServer(("127.0.0.1", PORT), Inbox).serve_forever()


if __name__ == "__main__":
    main()
