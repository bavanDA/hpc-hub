"""The report inbox's bug board (server/report/inbox.py): labels group reports into bugs, counted by people,
systems and versions; only the owner's key reads or changes them, and two wrong keys lock an address out for good.
Made-up reports, keys and addresses (192.0.2.x, 198.51.100.x: documentation ranges) only."""

import base64
import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

INBOX = Path(__file__).resolve().parents[2] / "server" / "report" / "inbox.py"
KEY = "test-owner-key"


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    (tmp_path / "key").write_text(KEY)
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    monkeypatch.setenv("REPORT_KEY_FILE", str(tmp_path / "key"))
    spec = importlib.util.spec_from_file_location("inbox_under_test", INBOX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.Inbox.con = mod.db()
    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Inbox)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", mod
    server.shutdown()


def call(base, path, body=None, key=KEY, ip="192.0.2.1"):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"X-Real-IP": ip} if ip else {}),
                                          **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            raw = res.read()
            return res.status, (json.loads(raw) if res.headers.get_content_type() == "application/json" else raw)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def report(base, text, os_name, app, ip):
    code, out = call(base, "/v1/reports", {"kind": "user", "text": text, "os": os_name, "app": app,
                                           "platform": os_name.split()[0].lower()}, key="", ip=ip)
    assert code == 201
    return out["id"]


def test_two_people_saying_one_bug_differently_count_as_one(inbox):
    base, _ = inbox
    a = report(base, "Select needs Shift to copy", "Ubuntu 24.04", "0.2.7-beta.51", "192.0.2.1")
    b = report(base, "can't highlight text in the terminal", "Windows 11", "0.2.7-beta.50", "192.0.2.2")
    c = report(base, "copy only works holding shift", "Ubuntu 24.04", "0.2.7-beta.51", "192.0.2.1")
    other = report(base, "VPN asks for an admin password", "Windows 11", "0.2.7-beta.51", "192.0.2.3")

    assert call(base, "/v1/bugs", {"id": "terminal-drag-select", "title": "Dragging doesn't select text"})[0] == 200
    assert call(base, "/v1/label", {"reports": [a, b, c], "bug": "terminal-drag-select"}) == \
        (200, {"labeled": 3, "bug": "terminal-drag-select"})

    code, board = call(base, "/v1/board")
    assert code == 200 and board["reports"] == 4
    bug = board["bugs"][0]
    assert bug["id"] == "terminal-drag-select" and bug["status"] == "open"
    assert bug["reports"] == 3 and bug["people"] == 2
    assert bug["systems"] == [["Ubuntu 24.04", 2], ["Windows 11", 1]]
    assert bug["versions"] == [["0.2.7-beta.51", 2], ["0.2.7-beta.50", 1]]
    assert [r["id"] for r in board["unlabeled"]] == [other]


def test_fixing_a_bug_marks_its_reports_done(inbox):
    base, mod = inbox
    rid = report(base, "Minimize is far from close", "macOS 15", "0.2.7-beta.51", "192.0.2.9")
    call(base, "/v1/bugs", {"id": "report-minimize", "title": "Minimize far from close"})
    call(base, "/v1/label", {"report": rid, "bug": "report-minimize"})
    code, bug = call(base, "/v1/bugs", {"id": "report-minimize", "status": "fixed", "fixed_in": "0.2.7-beta.51 fix 11",
                                        "test": "app/src/components/e/EDialog.test.tsx"})
    assert code == 200 and bug["title"] == "Minimize far from close"  # what wasn't sent stays
    assert mod.Inbox.con.execute("SELECT done FROM reports WHERE id=?", (rid,)).fetchone()[0] == 1
    board = call(base, "/v1/board")[1]
    assert board["bugs"][0]["fixed_in"] == "0.2.7-beta.51 fix 11"


def test_only_the_owner_reads_or_changes_the_board(inbox):
    base, _ = inbox
    assert call(base, "/v1/board", key="")[0] == 401
    assert call(base, "/v1/board", key="wrong")[0] == 401
    assert call(base, "/v1/bugs", {"id": "x", "title": "y"}, key="")[0] == 401
    assert call(base, "/v1/label", {"report": "x", "bug": ""}, key="wrong")[0] == 401


def test_bad_labels_and_unknown_bugs_are_refused(inbox):
    base, _ = inbox
    rid = report(base, "something", "Windows 11", "0.2.7", "192.0.2.4")
    assert call(base, "/v1/bugs", {"id": "Bad Label!", "title": "x"})[0] == 400
    assert call(base, "/v1/bugs", {"id": "no-title"})[0] == 400
    assert call(base, "/v1/bugs", {"id": "x", "title": "y", "status": "maybe"})[0] == 400
    assert call(base, "/v1/label", {"report": rid, "bug": "never-made"})[0] == 400
    assert call(base, "/v1/label", {"report": "20990101-000000", "bug": ""})[0] == 400


def test_the_page_has_no_data_and_a_strict_policy(inbox):
    base, _ = inbox
    with urllib.request.urlopen(base + "/v1/bugs", timeout=10) as res:
        page = res.read().decode()
        policy = res.headers["Content-Security-Policy"]
    assert "HPC Hub bugs" in page and "script-src 'self'" in policy and "frame-ancestors 'none'" in policy
    js = (INBOX.parent / "board.js").read_text()
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js  # what people sent is only ever text


def test_the_public_page_is_the_leaderboard_with_no_way_in_shown(inbox):
    base, _ = inbox
    with urllib.request.urlopen(base + "/v1/bugs", timeout=10) as res:
        page = res.read().decode()
        policy = res.headers["Content-Security-Policy"]
    # the community leaderboard's own files, by the site's paths (not copies), so the two stay in step
    for asset in ("/community/static/app.css", "/community/static/common.js", "/community/static/leaderboard.js"):
        assert f'"{asset}"' in page
    assert ">Leaderboard</h1>" in page and "Found a bug?" in page
    assert 'href="/community/send">Report it<' in page and 'href="/community/join">Join the waitlist<' in page
    # nothing shows there is anything more: no key box, no owner words, no hint
    assert "<input" not in page and "password" not in page.lower()
    assert "owner" not in page.lower() and "key" not in page.lower()
    assert "\u2014" not in page and "\u2013" not in page  # no dashes in the page's words
    assert "script-src 'self'" in policy and "style-src 'self'" in policy and "connect-src 'self'" in policy


def test_a_wrong_key_gets_401_and_nothing_is_logged(inbox, capfd, caplog):
    base, _ = inbox
    for n, wrong in enumerate(("", "wrong", "test-owner-ke", "test-owner-key-and-more", "clé fausse")):
        assert call(base, "/v1/board", key=wrong, ip=f"198.51.100.{n + 1}") == (401, {"error": "Not here"})
    assert call(base, "/v1/board", ip="198.51.100.50")[0] == 200  # the right key still opens it
    out, err = capfd.readouterr()
    assert out == "" and err == "" and caplog.records == []


def test_two_wrong_keys_lock_an_address_out_even_for_the_right_key(inbox, capfd, caplog):
    base, mod = inbox
    assert call(base, "/v1/board", ip="198.51.100.7")[0] == 200  # it could get in before
    for wrong in ("made-up-wrong-1", "made-up-wrong-2"):
        assert call(base, "/v1/board", key=wrong, ip="198.51.100.7") == (401, {"error": "Not here"})
    # from now on the right key gets exactly what a wrong key gets, on reads and on changes
    assert call(base, "/v1/board", ip="198.51.100.7") == (401, {"error": "Not here"})
    assert call(base, "/v1/bugs", {"id": "x-bug", "title": "y"}, ip="198.51.100.7") == (401, {"error": "Not here"})
    assert call(base, "/v1/board", ip="198.51.100.8")[0] == 200  # another address is not touched
    # one wrong key, then the right one: still in (the right key clears the wrong one)
    assert call(base, "/v1/board", key="made-up-typo", ip="198.51.100.9")[0] == 401
    assert call(base, "/v1/board", ip="198.51.100.9")[0] == 200
    assert call(base, "/v1/board", key="made-up-typo", ip="198.51.100.9")[0] == 401
    assert call(base, "/v1/board", ip="198.51.100.9")[0] == 200
    # no key at all is not a try
    for _ in range(3):
        assert call(base, "/v1/board", key="", ip="198.51.100.10")[0] == 401
    assert call(base, "/v1/board", ip="198.51.100.10")[0] == 200
    # kept as keyed hashes, never the addresses themselves
    stored = (mod.STATE / mod.LOCKOUT).read_bytes()
    assert b"198.51.100" not in stored and b"192.0.2" not in stored
    out, err = capfd.readouterr()
    assert out == "" and err == "" and caplog.records == []


def test_a_lockout_survives_a_restart_and_the_owner_can_clear_it(inbox, monkeypatch):
    base, _ = inbox
    for wrong in ("made-up-wrong-1", "made-up-wrong-2"):
        call(base, "/v1/board", key=wrong, ip="198.51.100.20")
    spec = importlib.util.spec_from_file_location("inbox_restarted", INBOX)  # a new process: the store, not memory
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.Inbox.con = mod.db()
    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Inbox)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    again = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert call(again, "/v1/board", ip="198.51.100.20")[0] == 401
        assert call(again, "/v1/board", ip="198.51.100.21")[0] == 200
        monkeypatch.setattr(sys, "argv", ["inbox.py", "--unblock-all"])  # sudo python3 -I inbox.py --unblock-all
        mod.main()
        assert call(again, "/v1/board", ip="198.51.100.20")[0] == 200
    finally:
        server.shutdown()


def test_tools_on_the_server_itself_are_never_locked_out(inbox):
    base, _ = inbox  # the reports bot reads the board from 127.0.0.1, with no X-Real-IP from nginx
    for _ in range(5):
        assert call(base, "/v1/board", key="made-up-wrong", ip=None)[0] == 401
    assert call(base, "/v1/board", ip=None)[0] == 200


def test_a_key_with_a_space_works(inbox):
    base, mod = inbox
    mod.KEY_FILE.write_text("made up words as key\n")
    assert call(base, "/v1/board", key="made up words as key")[0] == 200
    assert call(base, "/v1/board", key="made up words")[0] == 401
    assert call(base, "/v1/board", key=KEY)[0] == 401


def test_the_board_data_still_takes_the_key(inbox):
    base, _ = inbox
    rid = report(base, "a made-up report", "Windows 11", "0.2.7", "192.0.2.5")
    for n, path in enumerate(("/v1/board", "/v1/reports", f"/v1/reports/{rid}/screenshot")):
        assert call(base, path, key="")[0] == 401
        assert call(base, path, key="wrong", ip=f"198.51.100.{30 + n}")[0] == 401
    assert call(base, "/v1/reports")[0] == 200


def test_an_older_inbox_gets_the_label_column(tmp_path, monkeypatch):
    import sqlite3
    state = tmp_path / "state"
    state.mkdir()
    old = sqlite3.connect(state / "reports.db")
    old.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, received INTEGER, who TEXT, kind TEXT, text TEXT, "
                "error TEXT, log TEXT, page TEXT, app TEXT, platform TEXT, os TEXT, contact TEXT, shot INTEGER, "
                "done INTEGER DEFAULT 0)")
    old.execute("INSERT INTO reports (id, received, kind, text) VALUES ('20261101-abcdef', 1, 'user', 'old one')")
    old.commit()
    old.close()
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    spec = importlib.util.spec_from_file_location("inbox_upgrade", INBOX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    board = mod.board(mod.db())
    assert [r["id"] for r in board["unlabeled"]] == ["20261101-abcdef"]


def test_one_report_telling_of_two_bugs_counts_for_both(inbox):
    base, mod = inbox
    rid = report(base, "codex doesn't start, and minimize is far from close", "Ubuntu 26.04", "0.2.7-beta.51",
                 "192.0.2.7")
    for bug, title in (("codex-no-node", "Codex without Node.js"), ("report-minimize", "Minimize far from close")):
        call(base, "/v1/bugs", {"id": bug, "title": title})
        call(base, "/v1/label", {"report": rid, "bug": bug, "add": True})
    board = call(base, "/v1/board")[1]
    assert {b["id"]: b["reports"] for b in board["bugs"]} == {"codex-no-node": 1, "report-minimize": 1}
    assert board["unlabeled"] == []
    done = lambda: mod.Inbox.con.execute("SELECT done FROM reports WHERE id=?", (rid,)).fetchone()[0]  # noqa: E731
    call(base, "/v1/bugs", {"id": "codex-no-node", "status": "fixed"})
    assert done() == 0  # one of its bugs is still open
    call(base, "/v1/bugs", {"id": "report-minimize", "status": "fixed"})
    assert done() == 1
    call(base, "/v1/label", {"report": rid, "bug": "codex-no-node", "remove": True})
    assert [b["reports"] for b in call(base, "/v1/board")[1]["bugs"] if b["id"] == "codex-no-node"] == [0]


TOKEN = "tok-jdoe-0123456789abcdef"  # a made-up community site token
# hpc-hub-report-bot's Store.app_key of TOKEN (its tests check the same string): the two must agree
TOKEN_ACCOUNT = "36767e90a3c6a5b79008c062d0c674358fed4b51b4f756ee82b7f6e018d52750"


def send_as(base, header):
    req = urllib.request.Request(base + "/v1/reports", data=json.dumps({"kind": "user", "text": "Papers page empty"})
                                 .encode(), headers={"Content-Type": "application/json", "X-Real-IP": "192.0.2.9",
                                                     **({"X-HPC-Hub-Account": header} if header is not None else {})})
    with urllib.request.urlopen(req, timeout=10) as res:
        assert res.status == 201
        return json.loads(res.read())["id"]


def test_a_signed_in_report_keeps_only_the_tokens_hash_and_only_the_owner_sees_it(inbox, tmp_path):
    base, mod = inbox
    signed = send_as(base, TOKEN)
    plain = send_as(base, None)
    odd = send_as(base, "not a token, but the report still comes in")
    _, listed = call(base, "/v1/reports")
    by = {r["id"]: r for r in listed}
    assert by[signed]["account"] == TOKEN_ACCOUNT == mod.account_of(TOKEN)
    assert by[plain]["account"] == "" and by[odd]["account"] == ""
    stored = b"".join(f.read_bytes() for f in (tmp_path / "state").rglob("*") if f.is_file())
    assert TOKEN.encode() not in stored  # the token itself is never kept
    _, board = call(base, "/v1/board")
    assert TOKEN_ACCOUNT not in json.dumps(board) and TOKEN not in json.dumps(board)
    assert call(base, "/v1/reports", key="")[0] == 401


def test_an_older_inbox_gets_the_account_column_in_place(tmp_path, monkeypatch):
    import sqlite3
    state = tmp_path / "state"
    state.mkdir()
    old = sqlite3.connect(state / "reports.db")
    old.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, received INTEGER, who TEXT, kind TEXT, text TEXT, "
                "error TEXT, log TEXT, page TEXT, app TEXT, platform TEXT, os TEXT, contact TEXT, shot INTEGER, "
                "done INTEGER DEFAULT 0, label TEXT DEFAULT '')")
    old.execute("INSERT INTO reports (id, received, text) VALUES ('20261201-abcdef', 1, 'old one')")
    old.commit()
    old.close()
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    spec = importlib.util.spec_from_file_location("inbox_upgrade", INBOX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    con = mod.db()
    assert con.execute("SELECT text, account FROM reports").fetchall() == [("old one", "")]
    mod.db().close()  # twice is fine
    con.close()


def raw_get(base, path, key=KEY):
    """GET a path exactly as written (urllib could tidy it), the way a hostile request might send it."""
    import http.client
    from urllib.parse import urlparse
    url = urlparse(base)
    con = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    try:
        con.putrequest("GET", path, skip_accept_encoding=True)
        con.putheader("Authorization", f"Bearer {key}")
        con.putheader("X-Real-IP", "192.0.2.1")
        con.endheaders()
        res = con.getresponse()
        return res.status, res.read()
    finally:
        con.close()


def test_a_screenshot_is_served_only_for_a_report_id_inside_the_shots_folder(inbox, tmp_path):
    base, mod = inbox
    png = b"\x89PNG\r\n\x1a\n" + b"made-up image"
    code, out = call(base, "/v1/reports", {"kind": "user", "text": "a made-up report", "screenshot":
                                           "data:image/png;base64," + base64.b64encode(png).decode()}, key="")
    assert code == 201
    assert raw_get(base, f"/v1/reports/{out['id']}/screenshot") == (200, png)
    # a file in the shots folder that is not a report's, and files beside or above it, are never served
    shots = tmp_path / "state" / "shots"
    (shots / "notes.png").write_bytes(png)
    (tmp_path / "state" / "outside.png").write_bytes(png)
    for path in ("/v1/reports/notes/screenshot", "/v1/reports/../outside/screenshot",
                 "/v1/reports/..%2Foutside/screenshot", "/v1/reports/%2e%2e%2foutside/screenshot",
                 f"/v1/reports/{out['id']}/../screenshot", f"/v1/reports/x/{out['id']}/screenshot",
                 "/v1/reports/20261201-ABCDEF/screenshot", "/v1/reports/20261201-abcdef%00/screenshot",
                 "/v1/reports//screenshot"):
        assert raw_get(base, path)[0] == 404, path
    assert mod.shot_file("../../key") is None and mod.shot_file(out["id"] + "/..") is None
    assert mod.shot_file("٢٠٢٦١٢٠١-abcdef") is None  # digits beyond ASCII are not a report id either


def test_only_the_boards_own_files_are_served_by_name(inbox):
    base, _ = inbox
    assert raw_get(base, "/v1/board.js", key="")[0] == 200
    for path in ("/v1/inbox.py", "/v1/../inbox.py", "/v1/board.js/../inbox.py", "/v1/key"):
        assert raw_get(base, path, key="")[0] in (401, 404), path


@pytest.mark.parametrize("bug_id", ["crash\n", "crash ", "crash\nother", "Crash"])
def test_a_bug_label_is_the_whole_value_or_refused(inbox, bug_id):
    """VA-b2: LABEL.match let "crash\\n" in ($ matches before a final newline); labels_of() splits on whitespace,
    so that bug's reports then read as done while it is open."""
    _, mod = inbox
    with pytest.raises(ValueError):
        mod.save_bug(mod.Inbox.con, {"id": bug_id, "title": "it crashes"})
