"""The weekly check of test.yml's Fedora digest and lint toolchain and of the built-in Public Suffix List
(.github/ci/pins_outdated.py, .github/workflows/pins.yml), with made-up answers in place of hub.docker.com,
static.rust-lang.org and publicsuffix.org."""

import http.client
import http.server
import io
import json
import socket
import sys
import threading
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "ci"))

import pins_outdated  # noqa: E402

OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64
YML = (f'env:\n  RUST_LINT_TOOLCHAIN: "1.100.1"\njobs:\n  f:\n    container:\n'
       f'      image: mirror.gcr.io/library/fedora:latest@{OLD}\n')
PINS = (ROOT / ".github" / "workflows" / "pins.yml").read_text(encoding="utf-8")
DAY = 86400
NOW = 1_800_000_000.0


def gives(value):
    return lambda: value


def fails(message):
    def fetch():
        raise pins_outdated.FetchError(message)
    return fetch


def test_test_yml_has_both_pins_where_the_check_reads_them():
    digest, toolchain = pins_outdated.pins(pins_outdated.TEST_YML.read_text(encoding="utf-8"))
    assert pins_outdated.DIGEST.fullmatch(digest) and pins_outdated.VERSION.fullmatch(toolchain)


def test_a_test_yml_without_the_pins_is_an_error_not_a_pass():
    with pytest.raises(ValueError):
        pins_outdated.pins(YML.replace(":latest@", ":45@"))
    with pytest.raises(ValueError):
        pins_outdated.pins(YML.replace('"1.100.1"', "stable"))


# Fedora

def test_the_pin_still_latest_is_current():
    assert pins_outdated.check_fedora(YML, gives((OLD, NOW - 90 * DAY)), NOW) == (
        0, f"Fedora: fedora:latest is still test.yml's {OLD}")


def test_latest_moved_on_less_than_14_days_ago_is_still_current():
    assert pins_outdated.check_fedora(YML, gives((NEW, NOW - 13.5 * DAY)), NOW) == (
        0, f"Fedora: fedora:latest moved on from test.yml's {OLD} to {NEW} 13.5 days ago; called behind after 14 days")


def test_latest_moved_on_more_than_14_days_ago_is_behind_with_the_line_to_write():
    assert pins_outdated.check_fedora(YML, gives((NEW, NOW - 15 * DAY)), NOW) == (
        1, f"::error::Fedora: fedora:latest moved on from test.yml's {OLD} to {NEW} 15 days ago. "
           f"Change python-fedora's image to mirror.gcr.io/library/fedora:latest@{NEW}")


def test_docker_hub_not_answering_is_its_own_failure():
    assert pins_outdated.check_fedora(YML, fails("timed out"), NOW) == (
        2, "::error::Fedora: couldn't check the latest digest, hub.docker.com didn't answer: timed out")


# Rust

def test_rust_current_passes():
    assert pins_outdated.check_rust(YML, gives("1.100.1")) == (
        0, "Rust: RUST_LINT_TOOLCHAIN 1.100.1 is the newest stable (1.100.1)")


def test_a_newer_stable_fails_with_the_version_to_set():
    assert pins_outdated.check_rust(YML, gives("1.101.0")) == (
        1, "::error::Rust: stable is now 1.101.0, test.yml's RUST_LINT_TOOLCHAIN is 1.100.1. "
           'Set RUST_LINT_TOOLCHAIN: "1.101.0" and fix the lints it brings')


def test_a_pin_ahead_of_stable_is_current():
    assert pins_outdated.check_rust(YML, gives("1.100.0"))[0] == 0


def test_rust_not_answering_is_its_own_failure():
    assert pins_outdated.check_rust(YML, fails("HTTP 503")) == (
        2, "::error::Rust: couldn't check the newest stable, static.rust-lang.org didn't answer: HTTP 503")


def test_versions_compare_as_numbers():
    assert pins_outdated.newer("1.100.10", "1.100.9") and pins_outdated.newer("2.0.0", "1.200.0")
    assert not pins_outdated.newer("1.100.1", "1.100.1") and not pins_outdated.newer("1.99.9", "1.100.0")


# the requests

class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def open(self, url, timeout):
        self.asked.append((url, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def test_docker_hub_is_asked_for_fedora_latest_and_its_digest_and_push_time_are_read(monkeypatch):
    tag = {"name": "latest", "digest": NEW, "tag_last_pushed": "2026-11-02T21:05:50.794553Z", "tag_status": "active"}
    opener = Opener(Answer(json.dumps(tag).encode()))
    monkeypatch.setattr(pins_outdated, "OPENER", opener)
    assert pins_outdated.hub_latest() == (NEW, 1793653550.794553)
    url, timeout = opener.asked[0]
    assert url == "https://hub.docker.com/v2/namespaces/library/repositories/fedora/tags/latest" and 0 < timeout <= 60


@pytest.mark.parametrize("body", [
    b"<html>503</html>", b'{"message": "rate limited"}', b"[]", b"\xff",
    b'{"digest": "latest", "tag_last_pushed": "2026-11-02T21:05:50Z"}',
    b'{"digest": "sha256:' + b"2" * 64 + b'", "tag_last_pushed": "soon"}',
    b'{"digest": "sha256:' + b"2" * 64 + b'", "tag_last_pushed": 5}',
])
def test_a_tag_that_is_not_one_is_a_fetch_error(monkeypatch, body):
    monkeypatch.setattr(pins_outdated, "OPENER", Opener(Answer(body)))
    with pytest.raises(pins_outdated.FetchError):
        pins_outdated.hub_latest()


NETWORK_FAILURES = [
    urllib.error.URLError("no route"),
    urllib.error.HTTPError("https://hub.docker.com", 503, "Service Unavailable", {}, None),
    socket.timeout("timed out"),
    http.client.IncompleteRead(b"partial", 100),
    http.client.BadStatusLine("garbage"),
]


@pytest.mark.parametrize("problem", NETWORK_FAILURES)
@pytest.mark.parametrize("fetch", ["hub_latest", "rust_stable", "psl_upstream"])
def test_network_errors_and_broken_answers_are_fetch_errors(monkeypatch, problem, fetch):
    monkeypatch.setattr(pins_outdated, "OPENER", Opener(problem))
    with pytest.raises(pins_outdated.FetchError):
        getattr(pins_outdated, fetch)()


@pytest.mark.parametrize("problem", [http.client.IncompleteRead(b"partial", 100), http.client.BadStatusLine("x")])
def test_a_broken_answer_is_a_could_not_check_not_a_crash(monkeypatch, problem):
    monkeypatch.setattr(pins_outdated, "OPENER", Opener(problem))
    code, line = pins_outdated.check_fedora(YML, pins_outdated.hub_latest, NOW)
    assert code == 2 and line.startswith("::error::Fedora: couldn't check the latest digest")
    monkeypatch.setattr(pins_outdated, "OPENER", Opener(problem))
    code, line = pins_outdated.check_rust(YML, pins_outdated.rust_stable)
    assert code == 2 and line.startswith("::error::Rust: couldn't check the newest stable")


MANIFEST = b'manifest-version = "2"\ndate = "2026-11-25"\n[pkg.cargo]\nversion = "0.101.0 (abc 2026-11-20)"\n' \
           b'[pkg.rust]\nversion = "1.100.1 (20ddd0171 2026-11-25)"\n'


def test_the_stable_version_is_pkg_rust_of_the_channel_manifest(monkeypatch):
    opener = Opener(Answer(MANIFEST))
    monkeypatch.setattr(pins_outdated, "OPENER", opener)
    assert pins_outdated.rust_stable() == "1.100.1"
    url, timeout = opener.asked[0]
    assert url == "https://static.rust-lang.org/dist/channel-rust-stable.toml" and 0 < timeout <= 60


@pytest.mark.parametrize("body", [b"<html>503</html>", b'[pkg.cargo]\nversion = "0.1.0"\n',
                                  b'[pkg.rust]\nversion = "nightly"\n', b"\xff\xfe"])
def test_a_manifest_that_is_not_one_is_a_fetch_error(body):
    with pytest.raises(pins_outdated.FetchError):
        pins_outdated.stable_from_manifest(body)


@pytest.fixture
def redirecting_server():
    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://example.com/elsewhere")
            self.end_headers()

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()
    server.server_close()


def test_a_redirect_is_refused_not_followed(redirecting_server):
    with pytest.raises(pins_outdated.FetchError, match="redirects are not followed"):
        pins_outdated.OPENER.open(redirecting_server, timeout=5)


def test_a_redirect_from_docker_hub_is_a_could_not_check(monkeypatch, redirecting_server):
    monkeypatch.setattr(pins_outdated, "HUB_TAG", redirecting_server)
    code, line = pins_outdated.check_fedora(YML, pins_outdated.hub_latest, NOW)
    assert code == 2 and line.startswith("::error::Fedora: couldn't check") and line.endswith(
        "answered 302 to http://example.com/elsewhere; redirects are not followed")


def test_main_runs_the_pin_it_is_named_and_returns_its_code(monkeypatch, capsys):
    monkeypatch.setattr(pins_outdated, "hub_latest", fails("timed out"))
    monkeypatch.setattr(pins_outdated, "rust_stable", gives("1.100.0"))
    assert pins_outdated.main(["fedora"]) == 2
    assert pins_outdated.main(["rust"]) == 0
    assert pins_outdated.main([]) == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("::error::Fedora: couldn't check") and out[1].startswith("Rust: ")


def test_the_workflow_runs_weekly_read_only_with_no_secrets():
    assert "  schedule:\n    - cron: " in PINS and "  workflow_dispatch:" in PINS
    assert "permissions:\n  contents: read\n" in PINS and PINS.count("permissions:") == 1
    assert "secrets." not in PINS and "GH_TOKEN" not in PINS and "github.token" not in PINS
    assert PINS.count("uses: actions/checkout@") == PINS.count("persist-credentials: false") == 1


def test_each_pin_is_its_own_step_and_a_pull_request_only_notes_it():
    assert "run: python3 .github/ci/pins_outdated.py fedora\n" in PINS
    assert "run: python3 .github/ci/pins_outdated.py rust\n" in PINS
    assert "run: python3 .github/ci/pins_outdated.py psl\n" in PINS
    assert PINS.count("continue-on-error: ${{ github.event_name == 'pull_request' }}") == 3
    assert PINS.count("if: ${{ !cancelled() }}") == 2  # each step runs after a red one before it


# the Public Suffix List (hpc_hub/connect/public_suffix_list.dat)

def psl_text(version, rules="com\nco.uk\n"):
    return ("// This Source Code Form is subject to the terms of the Mozilla Public\n"
            + (f"// VERSION: {version}_UTC\n" if version else "")
            + "// COMMIT: 0123456789abcdef0123456789abcdef01234567\n\n"
            + "// ===BEGIN ICANN DOMAINS===\n" + rules + "// ===END ICANN DOMAINS===\n"
            + "// ===BEGIN PRIVATE DOMAINS===\ngithub.io\n// ===END PRIVATE DOMAINS===\n")


# NOW is 2027-01-15 08:00:00 UTC
COPY = psl_text("2026-12-05_08-00-00")  # 41 days before NOW
UPSTREAM = psl_text("2027-01-14_10-20-30", rules="com\nco.uk\nexample.com\n")


def test_the_built_in_list_has_a_version_where_the_check_reads_it():
    version, when = pins_outdated.psl_version(pins_outdated.PSL.read_text(encoding="utf-8"))
    assert version.endswith("_UTC") and 1.7e9 < when < 2.5e9


def test_the_version_line_is_read_as_utc():
    assert pins_outdated.psl_version(COPY) == ("2026-12-05_08-00-00_UTC", NOW - 41 * DAY)


@pytest.mark.parametrize("text", [psl_text(None), psl_text("2026-13-05_08-00-00"), psl_text("soon"), ""])
def test_a_list_without_a_readable_version_has_none(text):
    with pytest.raises(ValueError):
        pins_outdated.psl_version(text)


def test_a_copy_without_a_readable_version_is_behind_without_asking_upstream():
    code, line = pins_outdated.check_psl(psl_text(None).encode(), fails("not asked"), NOW)
    assert code == 1 and line.startswith("::error::Public Suffix List: hpc_hub/connect/public_suffix_list.dat")
    assert "VERSION" in line and pins_outdated.PSL_URL in line
    code, line = pins_outdated.check_psl(b"\xff\xfe", fails("not asked"), NOW)
    assert code == 1 and "VERSION" in line


def test_a_copy_the_same_as_upstream_is_current_however_old():
    assert pins_outdated.check_psl(COPY.encode(), gives(COPY), NOW) == (
        0, "Public Suffix List: hpc_hub/connect/public_suffix_list.dat (2026-12-05_08-00-00_UTC) "
           "is publicsuffix.org's")


def test_upstream_moved_on_from_a_copy_newer_than_30_days_is_current():
    copy = psl_text("2026-12-17_08-00-00")  # 29 days
    assert pins_outdated.check_psl(copy.encode(), gives(UPSTREAM), NOW) == (
        0, "Public Suffix List: publicsuffix.org has 2027-01-14_10-20-30_UTC, "
           "hpc_hub/connect/public_suffix_list.dat is 2026-12-17_08-00-00_UTC (29.0 days old); "
           "called behind after 30 days")


def test_upstream_moved_on_from_a_copy_older_than_30_days_is_behind_with_what_to_do():
    code, line = pins_outdated.check_psl(COPY.encode(), gives(UPSTREAM), NOW)
    assert code == 1
    assert line == (
        "::error::Public Suffix List: hpc_hub/connect/public_suffix_list.dat is 2026-12-05_08-00-00_UTC, 41 days "
        "old, and publicsuffix.org has 2027-01-14_10-20-30_UTC. Replace the file with "
        "https://publicsuffix.org/list/public_suffix_list.dat as it is served (unchanged), then run "
        "pytest tests/connect and cargo test in app/src-tauri and mobile/src-tauri")


def test_publicsuffix_org_not_answering_is_its_own_failure():
    assert pins_outdated.check_psl(COPY.encode(), fails("timed out"), NOW) == (
        2, "::error::Public Suffix List: couldn't check the list, publicsuffix.org didn't answer: timed out")


def test_publicsuffix_org_is_asked_for_the_list(monkeypatch):
    opener = Opener(Answer(UPSTREAM.encode()))
    monkeypatch.setattr(pins_outdated, "OPENER", opener)
    assert pins_outdated.psl_upstream() == UPSTREAM
    url, timeout = opener.asked[0]
    assert url == "https://publicsuffix.org/list/public_suffix_list.dat" and 0 < timeout <= 60


@pytest.mark.parametrize("body", [
    b"<html>503</html>", b"", b"\xff\xfe", psl_text(None).encode(),
    UPSTREAM.split("// ===BEGIN PRIVATE")[0].encode(),  # cut short
    UPSTREAM.replace("// ===BEGIN ICANN DOMAINS===\n", "").encode(),
])
def test_an_upstream_answer_that_is_not_the_list_is_a_fetch_error(monkeypatch, body):
    monkeypatch.setattr(pins_outdated, "OPENER", Opener(Answer(body)))
    with pytest.raises(pins_outdated.FetchError):
        pins_outdated.psl_upstream()


def test_a_redirect_from_publicsuffix_org_is_a_could_not_check(monkeypatch, redirecting_server):
    monkeypatch.setattr(pins_outdated, "PSL_URL", redirecting_server)
    code, line = pins_outdated.check_psl(COPY.encode(), pins_outdated.psl_upstream, NOW)
    assert code == 2 and line.startswith("::error::Public Suffix List: couldn't check") and line.endswith(
        "answered 302 to http://example.com/elsewhere; redirects are not followed")


def test_main_checks_the_built_in_list(monkeypatch, capsys, tmp_path):
    copy = tmp_path / "public_suffix_list.dat"
    copy.write_text(COPY, encoding="utf-8")
    monkeypatch.setattr(pins_outdated, "PSL", copy)
    monkeypatch.setattr(pins_outdated, "psl_upstream", gives(COPY))
    assert pins_outdated.main(["psl"]) == 0
    monkeypatch.setattr(pins_outdated, "psl_upstream", fails("timed out"))
    assert pins_outdated.main(["psl"]) == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Public Suffix List: ") and out[1].startswith("::error::Public Suffix List: couldn't")


def test_the_workflow_checks_out_the_list_and_runs_when_it_changes():
    assert "sparse-checkout: |\n            .github\n            hpc_hub/connect\n" in PINS
    assert '      - "hpc_hub/connect/public_suffix_list.dat"\n' in PINS
