"""Studio status (.github/workflows/studio-status.yml, .github/ci/studio_status.py): when a pull request merges into
main, the owner's Studio is told its number and merge commit, and nothing else. The Studio here is a stand-in on
127.0.0.1 (http.server), never a real one; GitHub is a stand-in object. The workflow is read as text, like
tests/test_workflow_pr_bots.py.

The Studio's side, as assumed here: POST /api/v1/fix-merges with a bearer token of scope fixes:write and the JSON body
{"repo": "<owner>/<name>", "pr": <number>, "sha": "<40 hex>", "merged_at": "<ISO 8601 UTC>"}; it answers
{"ok": true, ...} and records a merge once, so a resend changes nothing; errors are {"ok": false, "message": "..."}."""

import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "ci"))

import studio_status as ss  # noqa: E402

WORKFLOW = (ROOT / ".github" / "workflows" / "studio-status.yml").read_text(encoding="utf-8")
TOKEN = "hhs_" + "A" * 43
OTHER_SCOPE = "hhs_" + "C" * 43
SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "jdoe/hpc-hub"
PRIVATE = "a bug title only the Studio knows"

# --- STUDIO_URL ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://studio.example.edu",
        "https://studio.example.edu:8443/",
        "https://example.edu/studio/",
        "HTTPS://example.edu",
        "https://example.edu:65535",
    ],
)
def test_https_urls_are_taken(url):
    assert ss.studio_url(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://studio.example.edu",
        "studio.example.edu",
        "ftp://example.edu",
        "",
        "https://jdoe:pw@example.edu",
        "https://example.edu/?x=1",
        "https://example.edu/#a",
        "https://example.edu\n",
        "https:///path",
        "HTTP://example.edu",
        # an empty query or fragment would send the token to the host's / instead
        "https://example.edu?",
        "https://example.edu/#",
        "https://@example.edu",
        "https://example.edu:abc",
        "https://example.edu:99999",
        "https://example.edu:0",
        "https://example.edu:",
        "https://evil\\.example.edu",
        # control, zero-width and bidi characters, non-breaking space
        "https://example.edu\x7f",
        "https://example.edu\x00",
        "https://exa\u200bmple.edu",
        "https://example.edu\u202e",
        "https://example.edu/\u2066a",
        "https://example.edu\ufeff",
        "https://example.edu\u00a0",
        "https://example.edu\u2028",
        "https://ex\u00e4mple.edu",
    ],
)
def test_anything_but_plain_https_is_refused(url):
    with pytest.raises(ValueError):
        ss.studio_url(url)


# --- a stand-in Studio -----------------------------------------------------------------------------------------------


class FakeStudio:
    def __init__(self):
        self.requests: list[tuple[str, str, dict, dict | None]] = []
        self.merges: set[tuple[str, int, str]] = set()
        self.fail: list[tuple[int, dict]] = []  # answers to give first: (status, headers)
        self.redirect = False
        self.known_repos = {REPO}  # the Studio's FIX_REPOS
        self.queue = False  # answer 202: the Studio checks with GitHub before it records
        self.github_disagrees = False  # answer 422
        self.deleted_meanwhile = False  # answer 409

    def handle(self, h: BaseHTTPRequestHandler, method: str):
        n = int(h.headers.get("Content-Length") or 0)
        body = json.loads(h.rfile.read(n)) if n else None
        self.requests.append((method, h.path, dict(h.headers), body))
        if self.redirect:
            return h.send_response(302) or h.send_header("Location", "http://127.0.0.1:1/steal") or h.end_headers()
        if self.fail:
            status, headers = self.fail.pop(0)
            return self.answer(h, status, {"ok": False, "message": "busy"}, headers)
        if h.headers.get("Authorization") == f"Bearer {OTHER_SCOPE}":  # a valid token without fixes:write
            return self.answer(h, 403, {"ok": False, "message": "Forbidden."})
        if h.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.answer(h, 401, {"ok": False, "message": "Unauthorized."})
        if method != "POST" or h.path != "/api/v1/fix-merges":
            return self.answer(h, 404, {"ok": False, "message": "Not found."})
        if not isinstance(body, dict) or set(body) != {"repo", "pr", "sha", "merged_at"}:
            return self.answer(h, 400, {"ok": False, "message": "Bad body."})
        if body["repo"] not in self.known_repos:
            return self.answer(h, 403, {"ok": False, "message": "Not in FIX_REPOS."})
        if self.github_disagrees:
            return self.answer(h, 422, {"ok": False, "message": f"GitHub disagrees {PRIVATE}"})
        if self.deleted_meanwhile:
            return self.answer(h, 409, {"ok": False, "message": f"Deleted {PRIVATE}"})
        if self.queue:
            return self.answer(h, 202, {"ok": True, "queued": True, "bugs": [{"title": PRIVATE}]})
        key = (body["repo"], body["pr"], body["sha"])
        new = key not in self.merges
        self.merges.add(key)
        # the answer may name bugs: the script must never print it
        return self.answer(h, 200, {"ok": True, "recorded": new, "bugs": [{"title": PRIVATE}]})

    @staticmethod
    def answer(h, status, payload, headers=None):
        raw = json.dumps(payload).encode()
        h.send_response(status)
        for k, v in {"Content-Type": "application/json", "Content-Length": str(len(raw)), **(headers or {})}.items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(raw)


@pytest.fixture
def studio():
    fake = FakeStudio()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            fake.handle(self, "GET")

        def do_POST(self):
            fake.handle(self, "POST")

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    slept: list[float] = []
    # the stand-in is plain http on loopback: the client is built directly, past studio_url's https check
    client = ss.Studio(f"http://127.0.0.1:{server.server_address[1]}", TOKEN, sleep=slept.append)
    yield fake, client, slept
    server.shutdown()
    server.server_close()


BODY = {"repo": REPO, "pr": 42, "sha": SHA, "merged_at": "2026-12-19T16:00:00Z"}


def test_posts_only_the_public_facts_with_the_bearer_token(studio):
    fake, client, _ = studio
    client.post(ss.ENDPOINT, BODY)
    [(method, path, headers, body)] = fake.requests
    assert (method, path, body) == ("POST", "/api/v1/fix-merges", BODY)
    assert headers["Authorization"] == f"Bearer {TOKEN}" and headers["Content-Type"] == "application/json"
    assert "Cookie" not in headers
    assert fake.merges == {(REPO, 42, SHA)}


def test_429_waits_for_retry_after_and_5xx_backs_off(studio):
    fake, client, slept = studio
    fake.fail = [(429, {"Retry-After": "7"}), (503, {})]
    client.post(ss.ENDPOINT, BODY)
    assert slept == [7, 4] and fake.merges == {(REPO, 42, SHA)}


def test_giving_up_after_too_many_busy_answers(studio):
    fake, client, slept = studio
    fake.fail = [(429, {"Retry-After": "999"})] * 9
    with pytest.raises(ss.StudioError) as e:
        client.post(ss.ENDPOINT, BODY)
    assert e.value.status == 429 and slept == [120] * 4 and len(fake.requests) == 5


@pytest.mark.parametrize(
    "token, status, words",
    [("hhs_" + "B" * 43, 401, "expired or revoked"), (OTHER_SCOPE, 403, "lacks the fixes:write scope")],
)
def test_a_bad_token_stops_without_retrying(studio, token, status, words):
    fake, client, _ = studio
    other = ss.Studio(client.base, token, sleep=lambda s: None)
    with pytest.raises(ss.StudioError) as e:
        other.post(ss.ENDPOINT, BODY)
    assert e.value.status == status and words in str(e.value) and len(fake.requests) == 1
    assert "hhs_" not in str(e.value)


def test_an_older_studio_without_the_endpoint_says_so(studio):
    fake, client, _ = studio
    with pytest.raises(ss.StudioError) as e:
        client.post("/api/v1/nothing-here", BODY)
    assert e.value.status == 404 and len(fake.requests) == 1


def test_a_redirect_is_not_followed(studio):
    fake, client, _ = studio
    fake.redirect = True
    with pytest.raises(ss.StudioError) as e:
        client.post(ss.ENDPOINT, BODY)
    assert e.value.status == 302 and len(fake.requests) == 1


def test_no_answer_backs_off_then_gives_up():
    slept: list[float] = []
    client = ss.Studio("http://127.0.0.1:1", TOKEN, tries=3, sleep=slept.append)  # nothing listens on port 1
    with pytest.raises(ss.StudioError) as e:
        client.post(ss.ENDPOINT, BODY)
    assert e.value.status == 0 and "reachable" in str(e.value) and slept == [2, 4]


# --- the whole run, with a stand-in for GitHub -----------------------------------------------------------------------


class FakeGitHub:
    repo = REPO

    def __init__(self, pulls):
        self.pulls, self.paths = pulls, []

    def get(self, path):
        self.paths.append(path)
        return self.pulls


def pull(number=42, sha=SHA, base="main", merged=True, merged_at="2026-12-19T16:00:00Z"):
    return {
        "number": number,
        "body": f"Fix: {PRIVATE}",
        "title": "Fix: x",
        "merge_commit_sha": sha,
        "base": {"ref": base},
        "merged_at": merged_at if merged else None,
    }


def env(tmp_path, **over):
    e = {
        "STUDIO_TOKEN": TOKEN,
        "STUDIO_URL": "https://studio.example.edu",
        "SHA": SHA,
        "BRANCH": "main",
        "REPO": REPO,
        "GH_TOKEN": "x",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    e.update(over)
    return {k: v for k, v in e.items() if v is not None}


def test_sends_the_pull_request_this_commit_merged_and_nothing_else(studio, tmp_path, capsys):
    fake, client, _ = studio
    gh = FakeGitHub([pull(), pull(7, sha="f" * 40), pull(8, merged=False), pull(9, base="dev")])
    assert ss.main(env(tmp_path), gh=gh, studio=client) == 0
    assert gh.paths == [f"/repos/{REPO}/commits/{SHA}/pulls"]
    assert [r[3] for r in fake.requests] == [BODY]  # no title, no body, nothing about bugs
    text = (tmp_path / "summary.md").read_text()
    out = capsys.readouterr().out
    assert "Sent PR #42 (0123456)" in text and "#7" not in text and "#8" not in text and "#9" not in text
    assert PRIVATE not in text + out and TOKEN not in out


def test_running_again_sends_the_same_facts(studio, tmp_path):
    fake, client, _ = studio
    for _ in range(2):
        assert ss.main(env(tmp_path), gh=FakeGitHub([pull()]), studio=client) == 0
    assert fake.merges == {(REPO, 42, SHA)} and len(fake.requests) == 2


def test_an_odd_merge_time_is_not_sent_and_fails_the_run(studio, tmp_path, capsys):
    fake, client, _ = studio
    gh = FakeGitHub([pull(merged_at="soon; drop table")])
    assert ss.main(env(tmp_path), gh=gh, studio=client) == 1
    assert fake.requests == [] and "drop" not in capsys.readouterr().out
    assert "not sent (unexpected merge time)" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize("unset", ["STUDIO_TOKEN", "STUDIO_URL"])
def test_without_the_secret_or_url_it_skips_successfully(tmp_path, capsys, unset):
    gh = FakeGitHub([pull()])
    assert ss.main(env(tmp_path, **{unset: None}), gh=gh) == 0
    assert gh.paths == [] and "::notice::" in capsys.readouterr().out
    assert "Skipped" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize(
    "over",
    [
        {"STUDIO_URL": "http://studio.example.edu"},
        {"STUDIO_TOKEN": "hhs_short"},
        {"STUDIO_TOKEN": TOKEN + "\nX-Evil: 1"},
        {"SHA": "main"},
        {"REPO": "jdoe/hpc-hub/../x"},
    ],
)
def test_a_bad_setting_fails_before_any_request(tmp_path, capsys, over):
    gh = FakeGitHub([pull()])
    assert ss.main(env(tmp_path, **over), gh=gh) == 1
    out = capsys.readouterr().out
    assert gh.paths == [] and "::error::" in out and "X-Evil" not in out


def test_a_push_that_merged_no_pull_request_sends_nothing(tmp_path):
    assert ss.main(env(tmp_path), gh=FakeGitHub([]), studio=object()) == 0


def test_queued_counts_as_sent_and_says_so(studio, tmp_path, capsys):
    fake, client, _ = studio
    fake.queue = True
    assert ss.main(env(tmp_path), gh=FakeGitHub([pull()]), studio=client) == 0
    out = capsys.readouterr().out
    want = "Sent PR #42 (0123456) to the Studio; queued: the Studio will confirm with GitHub"
    assert want in out and PRIVATE not in out
    assert (
        "- Sent PR #42 (0123456); queued: the Studio will confirm with GitHub." in (tmp_path / "summary.md").read_text()
    )
    assert len(fake.requests) == 1  # no retry


@pytest.mark.parametrize(
    "setup, status, reason",
    [
        (
            "known_repos",
            403,
            "the token lacks the fixes:write scope, or this repository is not in the Studio's FIX_REPOS",
        ),
        ("deleted_meanwhile", 409, "the Studio's owner deleted this record while it was being checked"),
        ("github_disagrees", 422, "GitHub does not show this pull request merged with this commit and time"),
    ],
)
def test_a_studio_refusal_fails_the_job_with_its_fixed_reason(studio, tmp_path, capsys, setup, status, reason):
    fake, client, slept = studio
    if setup == "known_repos":
        fake.known_repos = set()
    else:
        setattr(fake, setup, True)
    assert ss.main(env(tmp_path), gh=FakeGitHub([pull()]), studio=client) == 1
    out = capsys.readouterr().out
    assert f"::error::PR #42: HTTP {status}: {reason}" in out and PRIVATE not in out
    assert f"PR #42: not sent (HTTP {status}: {reason})" in (tmp_path / "summary.md").read_text()
    assert len(fake.requests) == 1 and slept == []  # refusals are not retried


def test_a_malformed_request_gets_the_plain_400_reason(studio):
    fake, client, _ = studio
    with pytest.raises(ss.StudioError) as e:
        client.post(ss.ENDPOINT, {"repo": REPO})
    assert str(e.value) == "HTTP 400: the Studio could not read the request" and len(fake.requests) == 1
    assert "repo" not in ss.REASONS[400] and "FIX_REPOS" not in ss.REASONS[400]


# --- the workflow --------------------------------------------------------------------------------------------------


def code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_runs_on_push_to_main_only_in_the_studio_environment_with_read_permissions():
    body = code(WORKFLOW)
    assert "\non:\n  push:\n    branches: [main]\n\npermissions: {}\n" in body
    assert "pull_request" not in body and "workflow_dispatch" not in body
    assert "    environment: studio\n" in body
    assert "    permissions:\n      contents: read\n      pull-requests: read\n    steps:" in body
    assert ": write" not in body and "id-token" not in body
    assert "concurrency:" not in body  # a group would cancel pending runs, and with them their merges' messages


def test_no_third_party_action_no_cache_and_only_mains_script():
    body = code(WORKFLOW)
    assert re.findall(r"uses: (\S+)", body) == ["actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"]
    assert "sparse-checkout: .github/ci" in body and "persist-credentials: false" in body
    assert "ref:" not in body and "repository:" not in body and "cache" not in body.lower()
    assert [line.strip() for line in body.splitlines() if "run:" in line] == [
        "run: python3 .github/ci/studio_status.py"
    ]


def test_the_token_is_only_in_the_scripts_env_and_nothing_untrusted_is_interpolated():
    body = code(WORKFLOW)
    assert body.count("secrets.") == 2 and "          STUDIO_TOKEN: ${{ secrets.STUDIO_TOKEN }}\n" in body
    assert "github.event" not in body
    for expr in re.findall(r"\$\{\{(.*?)\}\}", body):
        assert expr.strip() in {
            "github.token",
            "github.repository",
            "github.sha",
            "github.ref_name",
            "secrets.STUDIO_URL",
            "secrets.STUDIO_TOKEN",
        }, expr
    # a variable's value is printed in the step's env block of the public log; a secret's is masked
    assert "vars." not in body and "          STUDIO_URL: ${{ secrets.STUDIO_URL }}\n" in body


def test_the_script_reads_no_pull_request_text():
    script = (ROOT / ".github" / "ci" / "studio_status.py").read_text(encoding="utf-8")
    assert '"body"' not in script and '"title"' not in script and "print(r.read" not in script


# --- nothing private in the public log ------------------------------------------------------------------------------

HOST = "studio-private-host.example.edu"


class RaisingStudio:
    def __init__(self, exc):
        self.exc = exc

    def post(self, path, body):
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [
        __import__("http.client").client.BadStatusLine(f"HTTP/1.1 abc {PRIVATE} {HOST}"),
        ValueError(f"{PRIVATE} {HOST}"),
        ss.StudioError(409, ss.REASONS[409]),
    ],
)
def test_a_failure_prints_a_fixed_message_no_answer_text_no_url_no_traceback(tmp_path, capsys, exc):
    e = env(tmp_path, STUDIO_URL=f"https://{HOST}/studio")
    assert ss.main(e, gh=FakeGitHub([pull()]), studio=RaisingStudio(exc)) == 1
    out = capsys.readouterr()
    text = out.out + out.err + (tmp_path / "summary.md").read_text()
    assert "::error::" in out.out and "Traceback" not in text
    assert PRIVATE not in text and HOST not in text and TOKEN not in text


def test_a_non_http_answer_is_retried_then_reported_without_its_text():
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)

    def answer():
        for _ in range(3):
            conn, _ = srv.accept()
            conn.recv(65536)
            conn.sendall(f"HTTP/1.1 abc {PRIVATE}\r\n\r\n".encode())
            conn.close()

    threading.Thread(target=answer, daemon=True).start()
    slept: list[float] = []
    client = ss.Studio(f"http://127.0.0.1:{srv.getsockname()[1]}", TOKEN, tries=3, sleep=slept.append)
    with pytest.raises(ss.StudioError) as e:
        client.post(ss.ENDPOINT, BODY)
    srv.close()
    assert slept == [2, 4] and PRIVATE not in str(e.value)


@pytest.mark.parametrize("unset", [None, "STUDIO_TOKEN"])
def test_the_url_never_appears_in_output(studio, tmp_path, capsys, unset):
    fake, client, _ = studio
    e = env(tmp_path, STUDIO_URL=f"https://{HOST}/studio", **({unset: None} if unset else {}))
    ss.main(e, gh=FakeGitHub([pull()]), studio=client)
    fake.known_repos = set()
    ss.main(e, gh=FakeGitHub([pull()]), studio=client)
    out = capsys.readouterr()
    assert HOST not in out.out + out.err + (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize(
    "url",
    [
        f"http://{HOST}",
        # urllib's own errors quote the host for these (NFKC look-alikes of / # @ :, a bad IPv6 literal)
        "https://h\uff0fsecrethost.example",
        "https://h\uff03secrethost.example",
        "https://h\ufe6bsecrethost.example",
        "https://h\uff1asecrethost.example",
        "https://[secrethost]",
        "https://secrethost.example:99999",
        "https://secrethost.example:abc",
        "https://[secrethost",
    ],
)
def test_a_bad_url_error_does_not_echo_it(tmp_path, capsys, url):
    with pytest.raises(ss.BadUrl) as e:
        ss.studio_url(url)
    assert "secrethost" not in str(e.value) and HOST not in str(e.value) and e.value.__cause__ is None
    assert ss.main(env(tmp_path, STUDIO_URL=url)) == 1
    out = capsys.readouterr()
    assert "::error::STUDIO_URL" in out.out and "Traceback" not in out.out + out.err
    assert "secrethost" not in out.out + out.err and HOST not in out.out + out.err


def test_an_unexpected_error_in_the_url_check_is_not_echoed(tmp_path, capsys, monkeypatch):
    def boom(raw):
        raise ValueError(f"odd {raw}")

    monkeypatch.setattr(ss, "studio_url", boom)
    assert ss.main(env(tmp_path, STUDIO_URL=f"https://{HOST}")) == 1
    assert capsys.readouterr().out == "::error::STUDIO_URL could not be checked\n"
