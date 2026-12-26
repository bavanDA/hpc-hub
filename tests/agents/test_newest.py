"""The newest version of each tool, read where its own installer reads it. No network here: newest.get answers
from made-up copies of what each place gave (2026-12-16)."""

import json
import threading
import time

import pytest

from hpc_hub.agents import newest
from tests.helpers import until

AGY_SCRIPT = 'set -e\nDOWNLOAD_BASE_URL="https://agy-updater.example.app"\nMANIFEST_URL="$DOWNLOAD_BASE_URL/x"\n'
CURSOR_SCRIPT = ('TEMP="$HOME/.local/share/cursor-agent/versions/.tmp-2026.12.15-99da7c2-$(date +%s)"\n'
                 'DOWNLOAD_URL="https://downloads.cursor.com/lab/2026.12.15-99da7c2/${OS}/${ARCH}/agent-cli.tar.gz"\n')
PAGES = {
    newest.CLAUDE + "latest": "2.1.348\n",
    newest.CLAUDE + "stable": "2.1.345",
    newest.CODEX: json.dumps({"assets": [{"name": "codex-x86_64-unknown-linux-musl.tar.gz"}] * 3,
                              "tag_name": "rust-v0.178.0"}),
    newest.AGY_INSTALL: AGY_SCRIPT,
    "https://agy-updater.example.app/manifests/linux_amd64.json": '{\n  "version": "1.5.32",\n  "url": "x"\n}',
    newest.CURSOR_INSTALL: CURSOR_SCRIPT,
    newest.GH: json.dumps({"tag_name": "v2.97.0"}),
    newest.UV: json.dumps({"tag_name": "0.11.6"}),
}


@pytest.fixture
def web(monkeypatch):
    asked = []

    def get(url):
        asked.append(url)
        if url not in PAGES:
            raise OSError(f"no page {url}")
        return PAGES[url]
    monkeypatch.setattr(newest, "get", get)
    newest.forget()
    yield asked
    newest.forget()


def test_each_tools_newest_version(web):
    assert {k: newest.one(k) for k in newest.SOURCES} == {
        "claude": "2.1.348", "claude.stable": "2.1.345", "codex": "0.178.0", "agy": "1.5.32",
        "cursor": "2026.12.15", "gh": "2.97.0", "uv": "0.11.6"}


def test_an_answer_is_kept_so_the_next_check_asks_nothing(web):
    newest.one("codex")
    newest.one("codex")
    assert web.count(newest.CODEX) == 1


@pytest.mark.parametrize("page", ["<html>Service unavailable</html>", json.dumps({"tag_name": "rust-v0.179.0-alpha.2"}),
                                  "{not json"])
def test_an_odd_answer_or_a_prerelease_gives_nothing(web, page, monkeypatch):
    monkeypatch.setitem(PAGES, newest.CODEX, page)
    assert newest.one("codex") == ""


def test_a_failure_gives_nothing_and_says_so(web, monkeypatch, capsys):
    monkeypatch.setitem(PAGES, newest.AGY_INSTALL, "no base url here")
    assert newest.one("agy") == ""
    monkeypatch.delitem(PAGES, newest.GH)
    assert newest.one("gh") == ""
    assert "the newest gh couldn't be read" in capsys.readouterr().err


def test_the_lookup_never_waits_past_its_time(web, monkeypatch):
    stuck = threading.Event()
    real = newest.get

    def slow_uv(url):
        if url == newest.UV:
            stuck.wait(120)
            raise OSError("timed out")
        return real(url)
    monkeypatch.setattr(newest, "get", slow_uv)
    look = newest.Lookup()
    assert until(lambda: all(f.done() for k, f in look._jobs.items() if k != "uv"))
    started = time.monotonic()
    got = look.found(started + 0.5)
    stuck.set()
    assert time.monotonic() - started < 40  # not the 120 s
    assert got["uv"] == "" and got["claude"] == "2.1.348"


@pytest.mark.parametrize("new, have, later", [
    ("2.1.348", "2.1.220", True), ("2.1.220", "2.1.220", False), ("2.1.100", "2.1.99", True),
    ("0.178.0", "0.177.4", True), ("2026.12.15", "2026.11.22", True), ("1.5.31", "1.5.32", False),
    ("", "2.1.0", False), ("2.1.0", "", False), ("2.97.0", "gh version 2.96.0 (2026-07-02)", True)])
def test_newer(new, have, later):
    assert newest.newer(new, have) is later
