"""Studio status (.github/workflows/studio-status.yml, .github/ci/studio_status.py): a merged fix pull request marks
its ledger bugs done in the owner's Studio. The Studio here is a stand-in on 127.0.0.1 (http.server), never a real one;
GitHub is a stand-in object. The workflow is read as text, like tests/test_workflow_pr_bots.py."""

import json
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "ci"))

import studio_status as ss  # noqa: E402

WORKFLOW = (ROOT / ".github" / "workflows" / "studio-status.yml").read_text(encoding="utf-8")
TOKEN = "hhs_" + "A" * 43
SHA = "0123456789abcdef0123456789abcdef01234567"

# --- the ledger ids in a pull request body ---------------------------------------------------------------------------

# every id shape in the hpc-hub ledger of 2026-12 (330 rows), plus the shapes the brief names
REAL_IDS = ["T01", "H11", "E12", "B3", "LT05", "PB-x1", "SC-up3", "ST-io12", "VA-a1", "VA-tv2", "VA-abc4", "TM-C05",
            "TM-T14", "TM-D01", "X-12", "Q12-AB3", "VA-b1"]


@pytest.mark.parametrize("bug_id", REAL_IDS)
def test_real_ledger_ids_are_ids(bug_id):
    assert ss.LEDGER_ID.fullmatch(bug_id)


@pytest.mark.parametrize("text", ["h01", "ABCD1", "H01\n", "H01;", "VA-", "VA-a1-b2-c3", "TM-C05$(id)", "Area",
                                  "ID-" + "x" * 9, "../H01", "H01 ", "[H01](https://example.com)"])
def test_anything_else_is_not(text):
    assert not ss.LEDGER_ID.fullmatch(text)


def test_the_ledger_line_wins_over_the_table():
    body = ("Fix: things\r\n\r\nLedger: H01, VA-a1,TM-C05  `PB-x1`\r\n\n| Bug | Test | Fix |\n|---|---|---|\n"
            "| T99 | t | abc |\n")
    assert ss.ledger_ids(body).ids == ["H01", "VA-a1", "TM-C05", "PB-x1"]


def test_several_ledger_lines_add_up_without_repeats_and_only_at_line_start():
    body = "Ledger: H01 H02\nsee (ledger: \"Mutation testing\")\n  Ledger: H02; T05\nThe Ledger: X01"
    assert ss.ledger_ids(body).ids == ["H01", "H02", "T05"]


def test_without_a_ledger_line_the_bug_tables_first_column_counts():
    body = ("Fix: x\n\n| Bug id | Test | Fix commit | Siblings |\n| --- | --- | --- | --- |\n"
            "| **H01** | tests/a.py | abc1234 | - |\n| `VA-a1`, VA-b1 | tests/b.py | def5678 | none |\n\nAfter\n"
            "| Area | File |\n|---|---|\n| A12 | tests/files.py |\n")
    assert ss.ledger_ids(body).ids == ["H01", "VA-a1", "VA-b1"]  # the Area table is not a bug table


def test_html_comments_do_not_count():
    body = "<!--\nLedger: H01\n-->\nLedger: H02 <!-- Ledger: H03 -->\n<!-- unclosed\nLedger: H04"
    assert ss.ledger_ids(body).ids == ["H02"]


def test_no_ids_at_all():
    assert ss.ledger_ids(None).ids == [] and ss.ledger_ids("Fix: a thing\n").ids == []
    assert ss.ledger_ids("Ledger: none\n").ids == [] and ss.ledger_ids("Ledger: none\n").invalid == 0


def test_bad_entries_are_counted_never_kept_and_the_count_is_capped():
    got = ss.ledger_ids("Ledger: H01, $(curl evil), ::error::x, h02, " + ", ".join(f"T{n}" for n in range(250)))
    assert got.ids[0] == "H01" and len(got.ids) == ss.MAX_IDS and got.over_cap == 251 - ss.MAX_IDS
    assert got.invalid == 4 and all(ss.LEDGER_ID.fullmatch(i) for i in got.ids)


# --- STUDIO_URL ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["https://studio.example.edu", "https://studio.example.edu:8443/",
                                 "https://example.edu/studio/"])
def test_https_urls_are_taken(url):
    assert ss.studio_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://studio.example.edu", "studio.example.edu", "ftp://example.edu", "",
                                 "https://jdoe:pw@example.edu", "https://example.edu/?x=1", "https://example.edu/#a",
                                 "https://example.edu\n", "https:///path", "HTTP://example.edu"])
def test_anything_but_plain_https_is_refused(url):
    with pytest.raises(ValueError):
        ss.studio_url(url)


# --- a stand-in Studio -----------------------------------------------------------------------------------------------

class FakeStudio:
    def __init__(self, bugs, list_limit=500):
        self.bugs = {b["id"]: {"project": "hpc-hub", "owner_status": "new", "owner_note": "", **b} for b in bugs}
        self.list_limit = list_limit
        self.requests: list[tuple[str, str, dict, dict | None]] = []
        self.fail: list[tuple[int, dict]] = []  # answers to give first: (status, headers)
        self.patch_lands_then_502 = False
        self.redirect = False
        self.key_lookup = True  # GET /api/v1/bugs?project=&key= (exact); False: a Studio that ignores key

    def handle(self, h: BaseHTTPRequestHandler, method: str):
        n = int(h.headers.get("Content-Length") or 0)
        body = json.loads(h.rfile.read(n)) if n else None
        self.requests.append((method, h.path, dict(h.headers), body))
        if self.redirect:
            return h.send_response(302) or h.send_header("Location", "http://127.0.0.1:1/steal") or h.end_headers()
        if self.fail:
            status, headers = self.fail.pop(0)
            return self.answer(h, status, {"ok": False, "message": "busy"}, headers)
        if h.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.answer(h, 401, {"ok": False, "message": "Unauthorized."})
        url = urllib.parse.urlsplit(h.path)
        q = urllib.parse.parse_qs(url.query)
        if method == "GET" and url.path == "/api/v1/bugs":
            rows = [b for b in self.bugs.values() if b["project"] == q["project"][0]
                    and (not q.get("key") or not self.key_lookup or q["key"][0] == b["key"])
                    and (not q.get("q") or q["q"][0].lower() in (b["key"] + b.get("title", "")).lower())]
            out = [{k: v for k, v in b.items() if k != "owner_note"} for b in rows[:self.list_limit]]
            return self.answer(h, 200, {"ok": True, "total": len(rows), "returned": len(out), "bugs": out})
        m = re.fullmatch(r"/api/v1/bugs/(\d+)", url.path)
        if not m or int(m.group(1)) not in self.bugs:
            return self.answer(h, 404, {"ok": False, "message": "Not found."})
        b = self.bugs[int(m.group(1))]
        if method == "PATCH":
            b["owner_status"] = body["owner_status"]
            b["owner_note"] = (b["owner_note"] + "\n\n" if b["owner_note"] else "") + body["owner_note_append"]
            if self.patch_lands_then_502:
                self.patch_lands_then_502 = False
                return self.answer(h, 502, {"ok": False, "message": "Bad gateway"})
        if method == "PATCH":  # the Studio after the review fix: no bug in a PATCH answer
            return self.answer(h, 200, {"ok": True, "id": b["id"]})
        return self.answer(h, 200, {"ok": True, "bug": b})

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
    fake = FakeStudio([{"id": 1, "key": "H01"}, {"id": 2, "key": "VA-a1"}, {"id": 3, "key": "TM-C05"},
                       {"id": 4, "key": "H010", "title": "mentions H01"}, {"id": 5, "key": "H01", "project": "other"},
                       {"id": 6, "key": "T05", "owner_status": "ignored"}])

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            fake.handle(self, "GET")

        def do_PATCH(self):
            fake.handle(self, "PATCH")

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    slept: list[float] = []
    # the stand-in is plain http on loopback: the client is built directly, past studio_url's https check
    client = ss.Studio(f"http://127.0.0.1:{server.server_address[1]}", TOKEN, gap=0, sleep=slept.append)
    yield fake, client, slept
    server.shutdown()
    server.server_close()


def run(client, ids, pr=42):
    return ss.mark_done(client, "hpc-hub", ids, pr, SHA, "2026-12-19T16:00:00Z")


def test_marks_each_bug_done_with_a_note_and_sends_only_the_bearer_token(studio):
    fake, client, _ = studio
    report = run(client, ["H01", "VA-a1"])
    assert report.updated == ["H01", "VA-a1"] and not report.not_found
    assert fake.bugs[1]["owner_status"] == "done" and fake.bugs[2]["owner_status"] == "done"
    assert fake.bugs[1]["owner_note"] == "Fixed in PR #42 (0123456), merged 2026-12-19"
    assert fake.bugs[4]["owner_status"] == "new" and fake.bugs[5]["owner_status"] == "new"  # H010, other project
    patches = [r for r in fake.requests if r[0] == "PATCH"]
    assert [r[1] for r in patches] == ["/api/v1/bugs/1", "/api/v1/bugs/2"]
    note = "Fixed in PR #42 (0123456), merged 2026-12-19"
    assert patches[0][3] == {"owner_status": "done", "owner_note_append": note}
    for _, _, headers, _ in fake.requests:
        assert headers["Authorization"] == f"Bearer {TOKEN}" and "Cookie" not in headers
    assert len([r for r in fake.requests if r[0] == "GET"]) == 1  # one list of the project, not one search per id
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(fake.requests[0][1]).query)
    assert q == {"project": ["hpc-hub"], "counted": ["0"], "removed": ["1"], "sort": ["id"]}


def test_ignored_is_left_alone_and_unknown_ids_are_reported(studio):
    fake, client, _ = studio
    report = run(client, ["T05", "Z99", "TM-C05"])
    assert report.ignored == ["T05"] and report.not_found == ["Z99"] and report.updated == ["TM-C05"]
    assert fake.bugs[6]["owner_status"] == "ignored" and fake.bugs[6]["owner_note"] == ""


def test_running_again_does_not_add_the_note_twice(studio):
    fake, client, _ = studio
    run(client, ["H01"])
    report = run(client, ["H01"])
    assert report.already == ["H01"] and fake.bugs[1]["owner_note"].count("Fixed in PR #42") == 1
    assert run(client, ["H01"], pr=43).updated == ["H01"]  # a second fix of the same bug is noted too


@pytest.mark.parametrize("key_lookup", [True, False])
def test_more_bugs_than_one_list_holds_are_found_one_lookup_each(studio, key_lookup):
    fake, client, _ = studio
    fake.list_limit, fake.key_lookup = 2, key_lookup
    report = run(client, ["H01", "TM-C05", "Z99"])
    assert report.updated == ["H01", "TM-C05"] and report.not_found == ["Z99"]
    asked = [urllib.parse.parse_qs(urllib.parse.urlsplit(r[1]).query) for r in fake.requests if r[0] == "GET"]
    assert [a.get("key") for a in asked] == [None, ["H01"], ["TM-C05"], ["Z99"]]
    assert all(a["project"] == ["hpc-hub"] for a in asked)
    assert fake.bugs[4]["owner_status"] == "new"  # the search for H01 also finds H010; only the exact key counts


def test_429_waits_for_retry_after_and_5xx_backs_off(studio):
    fake, client, slept = studio
    fake.fail = [(429, {"Retry-After": "7"}), (503, {})]
    assert run(client, ["H01"]).updated == ["H01"]
    assert slept == [7, 4]


def test_a_patch_that_landed_before_a_502_is_not_sent_again(studio):
    fake, client, _ = studio
    fake.patch_lands_then_502 = True
    assert run(client, ["H01"]).updated == ["H01"]
    assert fake.bugs[1]["owner_note"].count("Fixed in PR #42") == 1
    assert [r[0] for r in fake.requests] == ["GET", "PATCH", "GET"]


def test_a_bad_token_stops_without_retrying(studio):
    fake, _, _ = studio
    client = ss.Studio(fake_base(studio), "hhs_" + "B" * 43, gap=0, sleep=lambda s: None)
    with pytest.raises(ss.StudioError) as e:
        run(client, ["H01"])
    assert e.value.status == 401 and len(fake.requests) == 1 and "hhs_" not in str(e.value)


def test_a_redirect_is_not_followed(studio):
    fake, client, _ = studio
    fake.redirect = True
    with pytest.raises(ss.StudioError) as e:
        run(client, ["H01"])
    assert e.value.status == 302 and len(fake.requests) == 1


def test_giving_up_after_too_many_busy_answers(studio):
    fake, client, slept = studio
    fake.fail = [(429, {"Retry-After": "999"})] * 9
    with pytest.raises(ss.StudioError) as e:
        run(client, ["H01"])
    assert e.value.status == 429 and slept == [120] * 4 and len(fake.requests) == 5


def fake_base(studio) -> str:
    return studio[1].base


# --- the whole run, with a stand-in for GitHub -----------------------------------------------------------------------

class FakeGitHub:
    repo = "jdoe/hpc-hub"

    def __init__(self, pulls):
        self.pulls, self.paths = pulls, []

    def get(self, path):
        self.paths.append(path)
        return self.pulls


def pull(number=42, body="Fix: x\nLedger: H01, Z99, T05, $(oops)\n", sha=SHA, base="main", merged=True):
    return {"number": number, "body": body, "merge_commit_sha": sha, "base": {"ref": base},
            "merged_at": "2026-12-19T16:00:00Z" if merged else None}


def env(tmp_path, **over):
    e = {"STUDIO_TOKEN": TOKEN, "STUDIO_URL": "https://studio.example.edu", "SHA": SHA, "BRANCH": "main",
         "REPO": "jdoe/hpc-hub", "GH_TOKEN": "x", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")}
    e.update(over)
    return {k: v for k, v in e.items() if v is not None}


def test_the_summary_lists_updated_not_found_and_skipped(studio, tmp_path, capsys):
    fake, client, _ = studio
    gh = FakeGitHub([pull(), pull(7, sha="f" * 40), pull(8, merged=False), pull(9, base="dev")])
    assert ss.main(env(tmp_path), gh=gh, studio=client) == 0
    assert gh.paths == [f"/repos/jdoe/hpc-hub/commits/{SHA}/pulls"]
    text = (tmp_path / "summary.md").read_text()
    assert "### PR #42" in text and "#7" not in text and "#8" not in text and "#9" not in text
    assert "- Updated: H01\n" in text and "- Not found: Z99\n" in text
    assert "- Skipped (owner set ignored): T05\n" in text
    assert "- Skipped 1 entries that are not ledger ids" in text and "oops" not in text
    out = capsys.readouterr().out
    assert "::warning::Z99" in out and "oops" not in out and TOKEN not in out


@pytest.mark.parametrize("unset", ["STUDIO_TOKEN", "STUDIO_URL"])
def test_without_the_secret_or_url_it_skips_successfully(tmp_path, capsys, unset):
    gh = FakeGitHub([pull()])
    assert ss.main(env(tmp_path, **{unset: None}), gh=gh) == 0
    assert gh.paths == [] and "::notice::" in capsys.readouterr().out
    assert "Skipped" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize("over", [{"STUDIO_URL": "http://studio.example.edu"}, {"STUDIO_TOKEN": "hhs_short"},
                                  {"STUDIO_TOKEN": TOKEN + "\nX-Evil: 1"}, {"STUDIO_PROJECT": "a/../b"},
                                  {"SHA": "main"}])
def test_a_bad_setting_fails_before_any_request(tmp_path, capsys, over):
    gh = FakeGitHub([pull()])
    assert ss.main(env(tmp_path, **over), gh=gh) == 1
    out = capsys.readouterr().out
    assert gh.paths == [] and "::error::" in out and "X-Evil" not in out


def test_a_push_that_merged_no_pull_request_does_nothing(tmp_path):
    assert ss.main(env(tmp_path), gh=FakeGitHub([]), studio=object()) == 0


def test_a_studio_failure_fails_the_job(studio, tmp_path):
    fake, _, _ = studio
    client = ss.Studio(fake_base(studio), "hhs_" + "B" * 43, gap=0, sleep=lambda s: None)
    assert ss.main(env(tmp_path), gh=FakeGitHub([pull()]), studio=client) == 1
    assert "Failed for PR #42: HTTP 401" in (tmp_path / "summary.md").read_text()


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
    assert "concurrency:" not in body  # a group would cancel pending runs, and with them their bugs' updates


def test_no_third_party_action_no_cache_and_only_mains_script():
    body = code(WORKFLOW)
    uses = re.findall(r"uses: (\S+)", body)
    assert uses == ["actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"]
    assert "sparse-checkout: .github/ci" in body and "persist-credentials: false" in body
    assert "ref:" not in body and "repository:" not in body and "cache" not in body.lower()
    assert "run: python3 .github/ci/studio_status.py" in body


def test_the_token_is_only_in_the_scripts_env_and_nothing_untrusted_is_interpolated():
    body = code(WORKFLOW)
    assert body.count("secrets.") == 1 and "          STUDIO_TOKEN: ${{ secrets.STUDIO_TOKEN }}\n" in body
    assert "github.event" not in body
    for expr in re.findall(r"\$\{\{(.*?)\}\}", body):
        assert expr.strip() in {"github.token", "github.repository", "github.sha", "github.ref_name",
                                "vars.STUDIO_URL", "vars.STUDIO_PROJECT", "secrets.STUDIO_TOKEN"}, expr
    run_lines = [line for line in body.splitlines() if "run:" in line]
    assert run_lines == ["        run: python3 .github/ci/studio_status.py"]
