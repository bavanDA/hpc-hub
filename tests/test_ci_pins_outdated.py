"""The weekly check of test.yml's Fedora digest and lint toolchain (.github/ci/pins_outdated.py,
.github/workflows/pins.yml), with made-up answers in place of quay.io and static.rust-lang.org."""

import io
import socket
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "ci"))

import pins_outdated  # noqa: E402

OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64
YML = (f'env:\n  RUST_LINT_TOOLCHAIN: "1.100.1"\njobs:\n  f:\n    container:\n'
       f'      image: quay.io/fedora/fedora:latest@{OLD}\n')
PINS = (ROOT / ".github" / "workflows" / "pins.yml").read_text(encoding="utf-8")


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


def test_both_current_passes():
    code, lines = pins_outdated.check(YML, gives(OLD), gives("1.100.1"))
    assert code == 0 and len(lines) == 2 and not any(line.startswith("::error::") for line in lines)


def test_a_moved_digest_fails_with_the_image_line_to_write():
    code, lines = pins_outdated.check(YML, gives(NEW), gives("1.100.1"))
    assert code == 1
    assert lines[0] == (f"::error::Fedora: quay.io/fedora/fedora:latest is now {NEW}, test.yml pins {OLD}. "
                        f"Change python-fedora's image to quay.io/fedora/fedora:latest@{NEW}")


def test_a_newer_stable_fails_with_the_version_to_set():
    code, lines = pins_outdated.check(YML, gives(OLD), gives("1.101.0"))
    assert code == 1
    assert lines[1].startswith("::error::Rust:") and 'RUST_LINT_TOOLCHAIN: "1.101.0"' in lines[1]


def test_a_pin_ahead_of_stable_is_current():
    assert pins_outdated.check(YML, gives(OLD), gives("1.100.0"))[0] == 0


def test_versions_compare_as_numbers():
    assert pins_outdated.newer("1.100.10", "1.100.9") and pins_outdated.newer("2.0.0", "1.200.0")
    assert not pins_outdated.newer("1.100.1", "1.100.1") and not pins_outdated.newer("1.99.9", "1.100.0")


def test_a_server_that_does_not_answer_is_its_own_failure():
    code, lines = pins_outdated.check(YML, fails("timed out"), gives("1.100.1"))
    assert code == 2
    assert lines[0] == "::error::Fedora: couldn't check the latest digest, quay.io didn't answer: timed out"
    code, lines = pins_outdated.check(YML, gives(OLD), fails("HTTP 503"))
    assert code == 2
    assert lines[1] == "::error::Rust: couldn't check the newest stable, static.rust-lang.org didn't answer: HTTP 503"


def test_behind_wins_over_could_not_check():
    code, lines = pins_outdated.check(YML, gives(NEW), fails("timed out"))
    assert code == 1 and "couldn't check" in lines[1]


class Answer(io.BytesIO):
    def __init__(self, body=b"", headers=None):
        super().__init__(body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_quay_is_asked_for_latest_and_its_digest_header_is_read(monkeypatch):
    asked = []

    def urlopen(req, timeout):
        asked.append((req.full_url, req.get_method(), req.get_header("Accept"), timeout))
        return Answer(headers={"Docker-Content-Digest": NEW})

    monkeypatch.setattr(pins_outdated.urllib.request, "urlopen", urlopen)
    assert pins_outdated.quay_digest() == NEW
    url, method, accept, timeout = asked[0]
    assert url == "https://quay.io/v2/fedora/fedora/manifests/latest" and method == "HEAD"
    assert "application/vnd.oci.image.index.v1+json" in accept and 0 < timeout <= 60


@pytest.mark.parametrize("problem", [
    urllib.error.URLError("no route"),
    urllib.error.HTTPError("https://quay.io", 503, "Service Unavailable", {}, None),
    socket.timeout("timed out"),
])
def test_quay_errors_and_timeouts_are_fetch_errors(monkeypatch, problem):
    def urlopen(req, timeout):
        raise problem
    monkeypatch.setattr(pins_outdated.urllib.request, "urlopen", urlopen)
    with pytest.raises(pins_outdated.FetchError):
        pins_outdated.quay_digest()


def test_an_answer_without_a_digest_is_a_fetch_error(monkeypatch):
    monkeypatch.setattr(pins_outdated.urllib.request, "urlopen", lambda req, timeout: Answer(headers={}))
    with pytest.raises(pins_outdated.FetchError):
        pins_outdated.quay_digest()


MANIFEST = b'manifest-version = "2"\ndate = "2026-11-25"\n[pkg.cargo]\nversion = "0.101.0 (abc 2026-11-20)"\n' \
           b'[pkg.rust]\nversion = "1.100.1 (20ddd0171 2026-11-25)"\n'


def test_the_stable_version_is_pkg_rust_of_the_channel_manifest(monkeypatch):
    asked = []

    def urlopen(url, timeout):
        asked.append((url, timeout))
        return Answer(MANIFEST)

    monkeypatch.setattr(pins_outdated.urllib.request, "urlopen", urlopen)
    assert pins_outdated.rust_stable() == "1.100.1"
    assert asked[0][0] == "https://static.rust-lang.org/dist/channel-rust-stable.toml" and 0 < asked[0][1] <= 60


@pytest.mark.parametrize("body", [b"<html>503</html>", b'[pkg.cargo]\nversion = "0.1.0"\n',
                                  b'[pkg.rust]\nversion = "nightly"\n', b"\xff\xfe"])
def test_a_manifest_that_is_not_one_is_a_fetch_error(body):
    with pytest.raises(pins_outdated.FetchError):
        pins_outdated.stable_from_manifest(body)


def test_main_prints_each_line_and_returns_the_code(monkeypatch, capsys):
    monkeypatch.setattr(pins_outdated, "quay_digest", fails("timed out"))
    monkeypatch.setattr(pins_outdated, "rust_stable", gives("1.100.1"))
    assert pins_outdated.main() == 2
    assert "couldn't check" in capsys.readouterr().out


def test_the_workflow_runs_weekly_read_only_with_no_secrets():
    assert "  schedule:\n    - cron: " in PINS and "  workflow_dispatch:" in PINS
    assert "permissions:\n  contents: read\n" in PINS and PINS.count("permissions:") == 1
    assert "secrets." not in PINS and "GH_TOKEN" not in PINS and "github.token" not in PINS
    assert PINS.count("uses: actions/checkout@") == PINS.count("persist-credentials: false") == 1
    assert "run: python3 .github/ci/pins_outdated.py" in PINS


def test_a_pull_request_only_notes_it():
    assert "continue-on-error: ${{ github.event_name == 'pull_request' }}" in PINS
