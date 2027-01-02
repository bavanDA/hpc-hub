"""Tests for local AI agent usage reading and Antigravity/Cursor model & Continue helpers."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from hpc_hub.agents import agent_usage, chat_agy, chat_cursor
from hpc_hub.core import text

AGENT_FOLDERS = {"CURSOR_DATA_DIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GEMINI_CLI_HOME", "XDG_CONFIG_HOME",
                 "XDG_DATA_HOME", "HOMEDRIVE", "HOMEPATH"}


def run_here(command: str, env: dict) -> subprocess.CompletedProcess:
    """The cluster's "python3 -I -c <script> <args>" run by this Python, not through bash: on Windows bash may not find
    a python3, or finds one that is not this one. The script goes in a file: Windows starts no program with more than
    32,767 characters after its name, and the app sends the script over SSH, which has no such limit."""
    argv = shlex.split(command)
    assert argv[0] == "python3", command
    at = argv.index("-c")
    with tempfile.TemporaryDirectory() as folder:
        script = os.path.join(folder, "script.py")
        with open(script, "w", encoding="utf-8", newline="") as f:
            f.write(argv[at + 1])
        local = [sys.executable, *argv[1:at], script, *argv[at + 2:]]
        assert len(subprocess.list2cmdline(local)) < 32_767
        return subprocess.run(local, capture_output=True, text=True, env=env, timeout=120)


class LocalHomeSsh:
    def __init__(self, home):
        self.home = str(home)

    def _exec(self, command: str):
        # the fake home only: Windows Python finds ~ by USERPROFILE, not HOME, and an agent's own folder setting
        # (CURSOR_DATA_DIR and the like) would point the cluster script at a real folder
        env = {k: v for k, v in os.environ.items() if k not in AGENT_FOLDERS}
        env.update(HOME=self.home, USERPROFILE=self.home)
        return run_here(command, env)

    def read(self, command: str, timeout: float = 20):
        return self._exec(command)

    def run(self, command: str, timeout: float = 20, fast: bool = False):
        return self._exec(command)


def test_agent_usage_reads_codex_and_claude_records(tmp_path):
    # Codex rollout with rate_limits
    codex_dir = tmp_path / ".codex" / "sessions" / "2026" / "12" / "14"
    codex_dir.mkdir(parents=True)
    future = int(time.time()) + 86400
    past = int(time.time()) - 1800
    (codex_dir / "rollout-demo.jsonl").write_text(json.dumps({
        "timestamp": int(time.time()),
        "payload": {
            "rate_limits": {
                "plan_type": "plus",
                "primary": {"used_percent": 0.0, "window_minutes": 300, "resets_at": past},
                "secondary": {"used_percent": 3.0, "window_minutes": 10080, "resets_at": future},
            }
        }
    }) + "\n")

    # Claude project jsonl with structured rate_limits
    claude_dir = tmp_path / ".claude" / "projects" / "demo"
    claude_dir.mkdir(parents=True)
    (claude_dir / "abc.jsonl").write_text(json.dumps({
        "rate_limits": {
            "seven_day": {"utilization": 0.37, "resets_at": future},
            "seven_day_fable": {"utilization": 0.17, "resets_at": future},
        }
    }) + "\n")

    # Antigravity cached quota json
    agy_cache = tmp_path / ".gemini" / "antigravity-cli" / "cache"
    agy_cache.mkdir(parents=True)
    (agy_cache / "quota.json").write_text(json.dumps({
        "buckets": [
            {"label": "Weekly · Gemini", "remainingFraction": 0.06, "resetTime": future},
            {"label": "5-hour · Gemini", "remainingFraction": 1.0},
        ]
    }))

    got = agent_usage.read(LocalHomeSsh(tmp_path))
    by_id = {a["id"]: a for a in got["agents"]}
    assert set(by_id) == {"claude", "codex", "agy"}
    assert by_id["claude"]["windows"][0]["left"] == 63
    assert by_id["claude"]["windows"][1]["label"] == "Weekly · Fable" and by_id["claude"]["windows"][1]["left"] == 83
    assert by_id["codex"]["plan"] == "Plus plan"
    assert by_id["codex"]["windows"][0] == {"label": "Weekly", "left": 97, "resets_at": future, "reset_since": False}
    assert by_id["codex"]["windows"][1]["reset_since"] is True
    assert by_id["agy"]["windows"][0]["left"] == 6
    assert by_id["agy"]["untouched"] == ["5-hour · Gemini"]
    assert [by_id[a]["name"] for a in ("claude", "codex", "agy")] == ["Claude", "ChatGPT", "Antigravity"]


def test_agent_usage_reads_claude_json_codex_large_and_agy_cli(tmp_path):
    future = int(time.time()) + 86400
    # Claude ~/.claude.json cachedUsageUtilization (takes priority over project JSONLs)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude.json").write_text(json.dumps({
        "cachedUsageUtilization": {
            "fetchedAtMs": int((time.time() - 300) * 1000),
            "utilization": {
                "seven_day": {"utilization": 62, "resets_at": "2026-12-20T22:00:00+00:00"},
                "limits": [
                    {"kind": "weekly_all", "group": "weekly", "percent": 62, "resets_at": "2026-12-20T22:00:00+00:00",
                     "scope": None},
                    {"kind": "weekly_scoped", "group": "weekly", "percent": 21,
                     "resets_at": "2026-12-20T22:00:00-05:00",
                     "scope": {"model": {"display_name": "Fable"}}, "scope_key": "fable"},
                ],
            },
        }
    }))

    # Codex rollout whose rate_limits sits >256 KB before the end of the file
    codex_dir = tmp_path / ".codex" / "sessions" / "2026" / "12" / "15"
    codex_dir.mkdir(parents=True)
    rl_line = json.dumps({
        "timestamp": "2026-12-15T12:00:00Z",
        "payload": {"rate_limits": {
            "plan_type": "plus",
            "secondary": {"used_percent": 35.0, "window_minutes": 10080, "resets_at": future},
        }},
    })
    filler = ("\n" + json.dumps({"payload": {"text": "x" * 1000}})) * 300
    (codex_dir / "rollout-big.jsonl").write_text(rl_line + filler + "\n")

    # Antigravity via `agy usage --json` executable in ~/.local/bin/agy
    (tmp_path / ".gemini" / "antigravity-cli").mkdir(parents=True)
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    agy_payload = {
        "status": "SUCCESS",
        "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.72, "reset_time": future},
                {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.86, "reset_time": future},
            ]},
            {"name": "Claude and GPT models", "buckets": [
                {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0},
                {"id": "3p-5h", "window": "5h", "remaining_fraction": 1.0},
            ]},
        ]}},
    }
    if sys.platform != "win32":
        agy_bin = local_bin / "agy"
        agy_bin.write_text(f"#!{sys.executable}\nimport json\nprint(json.dumps({agy_payload!r}))\n")
        agy_bin.chmod(0o755)

    # Clear PATH so LocalHomeSsh resolves our fake ~/.local/bin/agy rather than any host agy
    class IsolatedSsh(LocalHomeSsh):
        def _exec(self, command: str):
            env = {k: v for k, v in os.environ.items() if k not in AGENT_FOLDERS}
            env.update(HOME=self.home, USERPROFILE=self.home, PATH=str(local_bin))
            return run_here(command, env)

    got = agent_usage.read(IsolatedSsh(tmp_path))
    by_id = {a["id"]: a for a in got["agents"]}
    assert by_id["claude"]["windows"][0]["label"] == "Weekly" and by_id["claude"]["windows"][0]["left"] == 38
    assert by_id["claude"]["windows"][1]["label"] == "Weekly · Fable" and by_id["claude"]["windows"][1]["left"] == 79
    # -05:00 is 5 hours later in UTC than +00:00
    assert by_id["claude"]["windows"][1]["resets_at"] - by_id["claude"]["windows"][0]["resets_at"] == 5 * 3600
    assert by_id["codex"]["windows"][0]["left"] == 65
    if sys.platform != "win32":
        assert [(w["label"], w["left"]) for w in by_id["agy"]["windows"]] == [
            ("Weekly · Gemini", 72), ("5-hour · Gemini", 86),
        ]
        assert by_id["agy"]["untouched"] == ["Weekly · Claude & GPT", "5-hour · Claude & GPT"]


def test_usage_words_come_from_the_words_file(monkeypatch):
    # the cluster sends what each limit is; its name, the agent's and the plan's are the app's words (en.json)
    sent = {"agents": [
        {"id": "codex", "plan": "pro", "as_of": 1, "untouched": [], "windows": [
            {"kind": "week", "n": 0, "model": "", "left": 10, "resets_at": 0, "reset_since": False},
            {"kind": "hours", "n": 5, "model": "", "left": 20, "resets_at": 0, "reset_since": False},
            {"kind": "minutes", "n": 30, "model": "", "left": 30, "resets_at": 0, "reset_since": False}]},
        {"id": "claude", "plan": "", "as_of": 0, "untouched": [], "windows": [
            {"kind": "week", "n": 0, "model": "Opus", "left": 40, "resets_at": 0, "reset_since": False}]},
        {"id": "agy", "plan": "", "as_of": 0, "untouched": [], "windows": [
            {"kind": "named", "n": 0, "model": "", "label": "Weekly · Gemini", "left": 50, "resets_at": 0,
             "reset_since": False}]},
        {"id": "made-up", "plan": "", "as_of": 0, "untouched": [], "windows": []},
    ]}

    class Sent:
        def read(self, command, timeout=20):
            return subprocess.CompletedProcess(command, 0, json.dumps(sent) + "\n", "")

    seen = []
    monkeypatch.setattr(agent_usage, "t", lambda key, **v: seen.append(key) or text.t(key, **v))
    got = {a["id"]: a for a in agent_usage.read(Sent())["agents"]}
    assert set(got) == {"codex", "claude", "agy"}
    assert got["codex"]["name"] == "ChatGPT" and got["codex"]["plan"] == "Pro plan"
    assert [w["label"] for w in got["codex"]["windows"]] == ["Weekly", "5-hour", "30-min"]
    assert got["claude"]["windows"][0]["label"] == "Weekly · Opus"
    assert got["agy"]["windows"][0]["label"] == "Weekly · Gemini"
    assert {"backend.agents.usage.week", "backend.agents.usage.hours", "backend.agents.usage.minutes",
            "backend.agents.usage.weekModel", "backend.agents.usage.plan"} <= set(seen)


def test_parse_agy_and_cursor_models():
    agy_out = "\n".join([
        "gemini-4-neon-high\tGemini 4 Neon (High)",
        "gemini-4-neon-low\tGemini 4 Neon (Low)",
        "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)",
        "claude-opus-5-5-high\tClaude Opus 5.5 (High)",
        "gemini-pro-orchestrator-neon\tOrchestrator (Neon)",
    ])
    parsed = chat_agy.parse_models(agy_out)
    assert parsed[0]["slug"] == "gemini-4-neon"
    assert [e["value"] for e in parsed[0]["efforts"]] == ["low", "high", "xhigh"]
    assert parsed[1]["name"] == "Claude Opus 5.5"
    assert parsed[2] == {
        "slug": "gemini-pro-orchestrator-neon", "name": "Orchestrator (Neon)", "default": "", "efforts": [],
    }

    cursor_out = "\n".join([
        "auto - Auto (default)",
        "claude-opus-5-thinking-low - Claude Opus 5 (Low)",
        "claude-opus-5-thinking-high - Claude Opus 5 (High)",
    ])
    cp = chat_cursor.parse_models(cursor_out)
    assert cp[0]["slug"] == "auto" and cp[0]["name"] == "Auto"
    assert cp[1]["slug"] == "claude-opus-5-thinking"
    assert [e["value"] for e in cp[1]["efforts"]] == ["low", "high"]



def test_cursors_models_are_named_without_their_level():
    """As Cursor lists them (2027-01-01): the level is in the name, and a fast model is one of its own."""
    got = chat_cursor.parse_models("\n".join([
        "Available models", "",
        "gpt-5.6-sol-high - GPT-5.6 Sol 1M High",
        "gpt-5.6-sol-high-fast - GPT-5.6 Sol 1M High Fast",
        "gpt-5.6-sol-xhigh-fast - GPT-5.6 Sol 1M Extra High Fast\u200b\u200b",
        "claude-opus-5-5-low - Claude Opus 5.5 1M Low",
        "claude-opus-5-5-medium - Claude Opus 5.5 1M",
        "claude-opus-5-5-xhigh - Claude Opus 5.5 1M Extra High",
        "claude-fable-5-thinking-xhigh - Claude Fable 5 1M Extra High Thinking (NO ZDR)",
        "claude-haiku-5-5-low - Claude Haiku 5.5 Low No Thinking",
        "muse-ember-1.1-minimal - Muse Ember 1.1 Minimal",
        "kimi-k2.7-code - Kimi K2.7 Code", "",
        "Tip: use --model <id> (or /model <id> in interactive mode) to switch."]))
    assert [(m["slug"], m["name"], m["default"], [e["value"] for e in m["efforts"]]) for m in got] == [
        ("gpt-5.6-sol", "GPT-5.6 Sol 1M", "high", ["high"]),
        ("gpt-5.6-sol-fast", "GPT-5.6 Sol 1M Fast", "high", ["high", "xhigh"]),
        ("claude-opus-5-5", "Claude Opus 5.5 1M", "medium", ["low", "medium", "xhigh"]),
        ("claude-fable-5-thinking", "Claude Fable 5 1M Thinking (NO ZDR)", "xhigh", ["xhigh"]),
        ("claude-haiku-5-5", "Claude Haiku 5.5 No Thinking", "low", ["low"]),
        ("muse-ember-1.1", "Muse Ember 1.1", "minimal", ["minimal"]),
        ("kimi-k2.7-code", "Kimi K2.7 Code", "", []),
    ]
    assert got[1]["efforts"][1]["slug"] == "gpt-5.6-sol-xhigh-fast"


def test_every_model_cursor_lists_can_be_chosen_once():
    """Cursor's whole list of 2027-01-01."""
    text = (Path(__file__).parent / "screens" / "cursor-models.txt").read_text(encoding="utf-8")
    listed = [ln.split(" - ")[0].strip() for ln in text.splitlines() if " - " in ln and not ln.startswith("Tip")]
    got = chat_cursor.parse_models(text)
    slugs = [s for m in got for s in ([e["slug"] for e in m["efforts"]] or [m["slug"]])]
    assert len(listed) == 398 and sorted(slugs) == sorted(listed)
    assert len({m["name"] for m in got}) == len(got)
    assert not [m["name"] for m in got if m["default"] in ("none", "minimal")]
    assert all(m["default"] in [e["value"] for e in m["efforts"]] for m in got if m["efforts"])


@pytest.mark.parametrize("lines", [
    ["gpt-5.2 - GPT-5.2", "gpt-5.2-low - GPT-5.2 Low", "gpt-5.2-high - GPT-5.2 High"],
    ["gpt-5.2-low - GPT-5.2 Low", "gpt-5.2-high - GPT-5.2 High", "gpt-5.2 - GPT-5.2"]])
def test_cursors_name_without_a_level_is_the_level_it_leaves_out(lines):
    [model] = chat_cursor.parse_models("\n".join(lines))
    assert (model["name"], model["default"]) == ("GPT-5.2", "medium")
    assert [(e["value"], e["slug"]) for e in model["efforts"]] == [
        ("low", "gpt-5.2-low"), ("medium", "gpt-5.2"), ("high", "gpt-5.2-high")]


def test_cursors_names_keep_a_word_that_is_not_their_level():
    got = chat_cursor.parse_models("gpt-5.1-codex-max-medium - GPT-5.1 Codex Max\n"
                                   "gpt-5.5-extra-high - GPT-5.5 1M Extra High\ngpt-5.5-high - GPT-5.5 1M High")
    assert [(m["name"], [e["value"] for e in m["efforts"]]) for m in got] == [
        ("GPT-5.1 Codex Max", ["medium"]), ("GPT-5.5 1M", ["high", "xhigh"])]

def test_agy_and_cursor_where(tmp_path):
    ssh = LocalHomeSsh(tmp_path)
    # Antigravity log
    agy_log = tmp_path / ".hpc-hub" / "agy"
    agy_log.mkdir(parents=True)
    cid = "5e6f7a8b-1111-2222-3333-444455556666"
    (agy_log / "5e6f7a8b.log").write_text(f"Streaming conversation {cid}\n")
    got_agy = chat_agy.where(ssh, "hpchub-agy-812345-5e6f7a8b")
    assert got_agy["chat_id"] == cid

    # Cursor transcript
    cur_cid = "de56fa78-1111-2222-3333-444455556666"
    cur_dir = tmp_path / ".cursor" / "projects" / "home-jdoe-proj" / "agent-transcripts" / cur_cid
    cur_dir.mkdir(parents=True)
    (cur_dir / f"{cur_cid}.jsonl").write_text("{}\n")
    got_cur = chat_cursor.where(ssh, "hpchub-cursor-812345-de56fa78")
    assert got_cur["chat_id"] == cur_cid


class BinSsh(LocalHomeSsh):
    """The cluster script with PATH set to the fake home's ~/.local/bin only, so no host agy is found."""

    def _exec(self, command: str):
        env = {k: v for k, v in os.environ.items() if k not in AGENT_FOLDERS}
        env.update(HOME=self.home, USERPROFILE=self.home, PATH=os.path.join(self.home, ".local", "bin"))
        return run_here(command, env)


def _codex_record(home, used=35.0, day="15", name="rollout-demo.jsonl"):
    folder = home / ".codex" / "sessions" / "2026" / "12" / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps({"timestamp": "2026-12-15T12:00:00Z", "payload": {"rate_limits": {
        "secondary": {"used_percent": used, "window_minutes": 10080, "resets_at": int(time.time()) + 86400},
    }}}) + "\n")
    return path


def _fake_agy(home, body: str):
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    agy = local_bin / "agy"
    agy.write_text(f"#!{sys.executable}\n{body}\n")
    agy.chmod(0o755)


def test_usage_script_keeps_to_python36():
    # the cluster may have python3 3.6: subprocess.run's capture_output and text came in 3.7
    assert "capture_output" not in agent_usage.SCRIPT
    assert "text=True" not in agent_usage.SCRIPT


@pytest.mark.skipif(sys.platform == "win32", reason="the fake agy is a #! script")
@pytest.mark.parametrize("printed", ["[]", '{"command": "x"}', '{"command": {"data": []}}',
                                     '{"command": {"data": {"groups": {"a": 1}}}}',
                                     '{"command": {"data": {"groups": [{"name": "G", "buckets": 7}]}}}'])
def test_odd_agy_json_never_blanks_other_agents(tmp_path, printed):
    _codex_record(tmp_path)
    _fake_agy(tmp_path, f"print({printed!r})")
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert by_id["codex"]["windows"][0]["left"] == 65
    assert by_id["agy"]["windows"] == [] and by_id["agy"]["untouched"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need admin on Windows")
def test_one_agents_error_never_blanks_the_others(tmp_path):
    # a dangling link in Claude's projects breaks Claude's reading; Codex still shows
    projects = tmp_path / ".claude" / "projects" / "demo"
    projects.mkdir(parents=True)
    os.symlink(str(tmp_path / "gone.jsonl"), str(projects / "old.jsonl"))
    _codex_record(tmp_path)
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert by_id["codex"]["windows"][0]["left"] == 65


@pytest.mark.skipif(sys.platform == "win32", reason="the fake agy is a #! script")
def test_slow_agy_is_cut_short_and_never_blanks_other_agents(tmp_path, monkeypatch):
    assert "time_for(12 if FRESH else 5)" in agent_usage.SCRIPT  # agy's own 5 s; without them it had all there is
    monkeypatch.setattr(agent_usage, "SCRIPT", agent_usage.SCRIPT.replace("else 14)", "else 90)"))
    _codex_record(tmp_path)
    # agy that never answers, with a child of its own that also holds the output open
    _fake_agy(tmp_path, "import os, time\nif hasattr(os, 'fork'):\n    os.fork()\ntime.sleep(300)")
    start = time.monotonic()
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert time.monotonic() - start < 30
    assert by_id["codex"]["windows"][0]["left"] == 65
    assert by_id["agy"]["windows"] == []


def test_codex_scan_reads_only_a_few_newest_files(tmp_path):
    # the limits sit in an older file behind newer, big files without any: never read 100 MB to find them
    _codex_record(tmp_path, day="01", name="rollout-old.jsonl")
    (tmp_path / ".codex" / "auth.json").write_text('{"tokens": true}')
    filler = (json.dumps({"payload": {"text": "x" * 1000}}) + "\n") * 3000
    later = time.time() + 10
    for i in range(4):
        p = tmp_path / ".codex" / "sessions" / "2026" / "12" / "15" / f"rollout-big-{i}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(filler)
        os.utime(p, (later + i, later + i))
    by_id = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(tmp_path))["agents"]}
    assert by_id["codex"]["windows"] == []


def test_codex_scan_lists_a_bounded_number_of_files(tmp_path):
    # the newest day's 250 files fill the listing; an older day is never walked
    day = tmp_path / ".codex" / "sessions" / "2026" / "12" / "15"
    day.mkdir(parents=True)
    (tmp_path / ".codex" / "auth.json").write_text('{"tokens": true}')
    for i in range(250):
        (day / f"rollout-{i:03d}.jsonl").write_text("{}\n")
    old = _codex_record(tmp_path, day="01", name="rollout-old.jsonl")
    later = time.time() + 60
    os.utime(old, (later, later))
    by_id = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(tmp_path))["agents"]}
    assert by_id["codex"]["windows"] == []

    # and the newest day's file is found though older days hold many more
    (day / "rollout-249.jsonl").unlink()
    _codex_record(tmp_path, used=10.0, day="15", name="rollout-249.jsonl")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    by_id = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(tmp_path))["agents"]}
    assert by_id["codex"]["windows"][0]["left"] == 90


def _claude_cached(used):
    return {"fetchedAtMs": int(time.time() * 1000), "utilization": {"seven_day": {"utilization": used}}}


def test_big_claude_json_is_skipped(tmp_path):
    # a ~/.claude.json of many MB is never loaded whole; the project records are read instead
    projects = tmp_path / ".claude" / "projects" / "demo"
    projects.mkdir(parents=True)
    (projects / "abc.jsonl").write_text(json.dumps({"rate_limits": {"seven_day": {"utilization": 0.37}}}) + "\n")
    (tmp_path / ".claude.json").write_text(json.dumps({
        "history": ["x" * (6 * 1024 * 1024)], "cachedUsageUtilization": _claude_cached(62)}))
    by_id = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(tmp_path))["agents"]}
    assert by_id["claude"]["windows"][0]["left"] == 63


def test_claude_json_usage_found_after_a_quoted_look_alike(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude.json").write_text(json.dumps({
        "history": [{"display": '"cachedUsageUtilization": {"utilization": {}}'}],
        "cachedUsageUtilization": _claude_cached(62)}))
    by_id = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(tmp_path))["agents"]}
    assert by_id["claude"]["windows"][0]["left"] == 38


def test_the_claude_json_fetched_last_wins(tmp_path):
    # an old ~/.claude/.claude.json (CLAUDE_CONFIG_DIR set once) never hides the current ~/.claude.json
    (tmp_path / ".claude").mkdir()
    old = _claude_cached(90)
    old["fetchedAtMs"] -= 3 * 86400 * 1000
    (tmp_path / ".claude" / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": old}))
    (tmp_path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": _claude_cached(10)}))
    by_id = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(tmp_path))["agents"]}
    assert by_id["claude"]["windows"][0]["left"] == 90
    assert by_id["claude"]["as_of"] > time.time() - 60


def _usage_report(limits):
    return {"type": "assistant", "local_command_run": {"command": "usage", "args": ""},
            "usage_report": {"session": {"total_cost_usd": 0}, "rate_limits": {"limits": limits}}}


def _fake_claude(home, body: str):
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    exe = local_bin / "claude"
    exe.write_text(f"#!{sys.executable}\nimport json, sys\n"
                   f"open({str(home / 'claude-argv.json')!r}, 'w').write(json.dumps(sys.argv[1:]))\n{body}\n")
    exe.chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32", reason="the fake claude is a #! script")
def test_a_click_asks_claude_code_its_usage_now(tmp_path):
    # the cached copy is old; a click (fresh) asks Claude Code's own /usage in a separate process
    (tmp_path / ".claude").mkdir()
    stale = _claude_cached(62)
    stale["fetchedAtMs"] -= 2 * 86400 * 1000
    (tmp_path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": stale}))
    future = "2026-12-20T22:00:00+00:00"
    lines = [{"type": "system", "subtype": "init"}, _usage_report([
        {"kind": "session", "group": "session", "percent": 40, "resets_at": future, "scope": None},
        {"kind": "weekly_all", "group": "weekly", "percent": 6, "resets_at": future, "scope": None},
        {"kind": "weekly_scoped", "group": "weekly", "percent": 0, "resets_at": future,
         "scope": {"model": {"display_name": "Fable"}, "surface": None}},
    ]), {"type": "result", "subtype": "success", "total_cost_usd": 0}]
    _fake_claude(tmp_path, f"for d in {lines!r}:\n    print(json.dumps(d))")

    # opening the chat reads the cached copy only, Claude Code is not run
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert by_id["claude"]["windows"][0]["left"] == 38
    assert not (tmp_path / "claude-argv.json").exists()

    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path), fresh=True)["agents"]}
    claude = by_id["claude"]
    assert [(w["label"], w["left"]) for w in claude["windows"]] == [
        ("5-hour", 60), ("Weekly", 94), ("Weekly · Fable", 100)]
    assert claude["as_of"] > time.time() - 60
    argv = json.loads((tmp_path / "claude-argv.json").read_text())
    assert argv[:2] == ["-p", "/usage"] and "--no-session-persistence" in argv


@pytest.mark.skipif(sys.platform == "win32", reason="the fake claude is a #! script")
@pytest.mark.parametrize("body", ["sys.exit(1)", "print('{}')", "print(json.dumps({'usage_report': None}))",
                                  "print(json.dumps({'usage_report': {'rate_limits': None}}))"])
def test_claude_code_without_an_answer_leaves_the_cached_copy(tmp_path, body):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": _claude_cached(62)}))
    _fake_claude(tmp_path, body)
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path), fresh=True)["agents"]}
    assert by_id["claude"]["windows"][0]["left"] == 38


def test_unsigned_in_agents_are_hidden_from_usage(tmp_path):
    """Config folders left behind without an active sign-in (e.g. ~/.cursor on Yale) must not show up."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor" / "cli-config.json").write_text(json.dumps({"version": 1}))
    cfg_cursor = tmp_path / ".config" / "cursor"
    cfg_cursor.mkdir(parents=True)
    # Signed-out Cursor auth.json (written by `cursor-agent logout`) must stay hidden
    (cfg_cursor / "auth.json").write_text(json.dumps({"signedOut": True}))
    if sys.platform != "win32":
        _fake_agy(tmp_path, "import sys\nsys.exit(1)")

    assert agent_usage.read(BinSsh(tmp_path))["agents"] == []

    # Once Cursor has an active token in ~/.config/cursor/auth.json, its card appears
    (cfg_cursor / "auth.json").write_text(json.dumps({"accessToken": "tok"}))
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert set(by_id) == {"cursor"}


def _fake_codex(home, py_body: str):
    """Cross-platform fake `codex` binary in ~/.local/bin (works on both Windows and POSIX)."""
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    script = local_bin / "codex_stub.py"
    script.write_text(py_body)
    if sys.platform == "win32":
        exe = local_bin / "codex.cmd"
        exe.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n')
    else:
        exe = local_bin / "codex"
        exe.write_text(f"#!{sys.executable}\n{py_body}\n")
        exe.chmod(0o755)


def test_a_click_asks_codex_its_usage_now(tmp_path):
    """Browser/other-machine ChatGPT usage isn't in this cluster's rollout logs: fresh=True asks `codex app-server`."""
    future = int(time.time()) + 3600
    _codex_record(tmp_path, used=1.0)  # stale rollout: 99% left
    marker = tmp_path / "codex-called.json"
    _fake_codex(tmp_path, f"""
import json, sys
seen = []
for raw in sys.stdin:
    msg = json.loads(raw)
    seen.append(msg.get("method"))
    if msg.get("id") == 1:
        print(json.dumps({{"jsonrpc": "2.0", "id": 1, "result": {{"userAgent": "codex"}}}}), flush=True)
    elif msg.get("id") == 2:
        open({str(marker)!r}, "w").write(json.dumps({{"argv": sys.argv[1:], "methods": seen}}))
        print(json.dumps({{
            "jsonrpc": "2.0", "id": 2,
            "result": {{"rateLimits": {{
                "limitId": "codex", "planType": "plus",
                "primary": {{"usedPercent": 100, "windowDurationMins": 300, "resetsAt": {future}}},
                "secondary": {{"usedPercent": 1, "windowDurationMins": 10080, "resetsAt": {future + 86400}}},
            }}}},
        }}), flush=True)
""")
    # opening the chat reads only the rollout file, never starting codex
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert by_id["codex"]["windows"] == [
        {"label": "Weekly", "left": 99, "resets_at": by_id["codex"]["windows"][0]["resets_at"], "reset_since": False},
    ]
    assert not marker.exists()

    # clicking Usage / Refresh asks codex app-server live -> sees depleted 5-hour window (0% left)
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path), fresh=True)["agents"]}
    codex = by_id["codex"]
    assert codex["plan"] == "Plus plan"
    assert [(w["label"], w["left"]) for w in codex["windows"]] == [("Weekly", 99), ("5-hour", 0)]
    assert codex["as_of"] > time.time() - 60
    called = json.loads(marker.read_text())
    assert called["argv"] == ["app-server"]
    assert called["methods"] == ["initialize", "initialized", "account/rateLimits/read"]


def test_codex_app_server_failure_falls_back_to_rollout(tmp_path):
    _codex_record(tmp_path, used=35.0)
    _fake_codex(tmp_path, "import sys\nsys.exit(1)\n")
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path), fresh=True)["agents"]}
    assert by_id["codex"]["windows"][0]["left"] == 65


def test_codex_rollout_prefers_main_codex_bucket_over_secondary_model_bucket(tmp_path):
    future = int(time.time()) + 3600
    folder = tmp_path / ".codex" / "sessions" / "2026" / "12" / "16"
    folder.mkdir(parents=True)
    lines = [
        json.dumps({"timestamp": "2026-12-16T23:00:00Z", "payload": {"rate_limits": {
            "limit_id": "codex", "plan_type": "plus",
            "primary": {"used_percent": 100.0, "window_minutes": 300, "resets_at": future},
            "secondary": {"used_percent": 1.0, "window_minutes": 10080, "resets_at": future + 86400},
        }}}),
        json.dumps({"timestamp": "2026-12-16T23:01:00Z", "payload": {"rate_limits": {
            "limit_id": "codex_bengalfox", "plan_type": "plus",
            "primary": {"used_percent": 1.0, "window_minutes": 300, "resets_at": future},
            "secondary": {"used_percent": 1.0, "window_minutes": 10080, "resets_at": future + 86400},
        }}}),
    ]
    (folder / "rollout-multi.jsonl").write_text("\n".join(lines) + "\n")
    by_id = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path))["agents"]}
    assert [(w["label"], w["left"]) for w in by_id["codex"]["windows"]] == [("Weekly", 99), ("5-hour", 0)]


def _limits(home, **used):
    folder = home / ".claude" / "projects" / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "abc.jsonl").write_text(json.dumps({"rate_limits": used}) + "\n")
    return [w["left"] for w in agent_usage.read(LocalHomeSsh(home))["agents"][0]["windows"]]


def test_one_percent_used_is_not_all_used(tmp_path):
    assert _limits(tmp_path, seven_day={"utilization": 1}, five_hour={"utilization": 40}) == [99, 60]
    assert _limits(tmp_path, seven_day={"utilization": 1}) == [99]
    assert _limits(tmp_path, seven_day={"used_percent": 0.5}) == [100]
    # written as parts: 1 beside 0.4 is all of it
    assert _limits(tmp_path, seven_day={"utilization": 1}, five_hour={"utilization": 0.4}) == [0, 60]


def test_a_failed_read_is_not_no_agents():
    class Broken:
        def __init__(self, out="", error=None):
            self.out, self.error = out, error

        def read(self, command, timeout=20):
            if self.error:
                raise self.error
            return subprocess.CompletedProcess(command, 255 if not self.out else 0, self.out, "no route")

    for ssh in (Broken(), Broken("not json"), Broken("[]"), Broken(error=subprocess.TimeoutExpired("x", 1))):
        with pytest.raises(RuntimeError, match="Couldn't read usage"):
            agent_usage.read(ssh)
    with pytest.raises(ValueError):
        agent_usage.read(Broken(), agent="x; echo")


def test_one_agent_alone_is_read(tmp_path):
    _codex_record(tmp_path, used=35.0)
    _limits(tmp_path, seven_day={"utilization": 20})
    got = agent_usage.read(LocalHomeSsh(tmp_path), agent="codex")
    assert ([a["id"] for a in got["agents"]], got["failed"]) == (["codex"], [])


def test_the_same_read_runs_once_for_two_windows(monkeypatch):
    started, joined, go = threading.Event(), threading.Event(), threading.Event()
    runs = []

    class Slow:
        def read(self, command, timeout=20):
            runs.append(command)
            started.set()
            assert go.wait(10)
            return subprocess.CompletedProcess(command, 0, '{"agents": [], "failed": ["agy"]}', "")

    class Running(dict):
        def get(self, key):
            if key in self:
                joined.set()  # the second one found the first one's read
            return super().get(key)

    monkeypatch.setattr(agent_usage, "_running", Running())
    ssh, got = Slow(), []
    threads = [threading.Thread(target=lambda: got.append(agent_usage.read(ssh, fresh=True, agent="agy")))
               for _ in range(2)]
    threads[0].start()
    assert started.wait(10)
    threads[1].start()
    joined.wait(10)
    go.set()
    for th in threads:
        th.join(10)
    assert (len(runs), got) == (1, [{"agents": [], "failed": ["agy"]}] * 2)
    agent_usage.read(ssh, fresh=True, agent="agy")
    assert len(runs) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in agents are POSIX scripts")
def test_agents_are_asked_side_by_side_and_a_silent_one_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_usage, "SCRIPT", agent_usage.SCRIPT.replace("26 if FRESH", "7 if FRESH"))
    (tmp_path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {
        "fetchedAtMs": 1_760_000_000_000, "utilization": {"seven_day": {"utilization": 40}}}}))
    # each waits until the other runs too, says so and then nothing more: one after the other, the first never does
    met = ("import os, time\nopen({here!r}, 'w').close()\nend = time.time() + 90\n"
           "while not os.path.exists({other!r}):\n    time.sleep(0.02)\n    assert time.time() < end\n"
           "open({here!r} + '-met', 'w').close()\ntime.sleep(60)")
    claude, codex = str(tmp_path / "claude-runs"), str(tmp_path / "codex-runs")
    _fake_claude(tmp_path, met.format(here=claude, other=codex))
    _codex_record(tmp_path, used=35.0)
    _fake_codex(tmp_path, met.format(here=codex, other=claude))
    cards = {a["id"]: a for a in agent_usage.read(BinSsh(tmp_path), fresh=True)["agents"]}
    assert os.path.exists(claude + "-met") and os.path.exists(codex + "-met")
    assert [(i, cards[i]["stale"], cards[i]["windows"][0]["left"]) for i in ("claude", "codex")] == [
        ("claude", True, 60), ("codex", True, 65)]


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX folders")
def test_a_folder_that_never_answers_holds_up_only_its_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_usage, "SCRIPT", agent_usage.SCRIPT.replace("else 14", "else 2"))
    _codex_record(tmp_path, used=35.0)
    (tmp_path / ".cursor").mkdir()
    real = "def cursor_signed_in(cursor_dir):\n"
    assert real in agent_usage.SCRIPT
    monkeypatch.setattr(agent_usage, "SCRIPT", agent_usage.SCRIPT.replace(real, real + "    time.sleep(60)\n"))
    got = agent_usage.read(LocalHomeSsh(tmp_path))
    assert ([a["id"] for a in got["agents"]], got["failed"]) == (["codex"], ["cursor"])


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in agent is a POSIX script")
def test_a_click_asks_antigravity_before_its_saved_file(tmp_path):
    cache = tmp_path / ".gemini" / "antigravity-cli" / "cache"
    cache.mkdir(parents=True)
    (cache / "quota.json").write_text(json.dumps({"buckets": [
        {"label": "Weekly", "remainingFraction": 0.9, "resetTime": int(time.time()) + 9999}]}))
    answer = {"command": {"data": {"groups": [{"name": "Gemini models", "buckets": [
        {"window": "weekly", "remaining_fraction": 0.25, "reset_time": int(time.time()) + 9999}]}]}}}
    _fake_agy(tmp_path, f"print({json.dumps(answer)!r})")
    left = [agent_usage.read(BinSsh(tmp_path), fresh=f)["agents"][0]["windows"][0]["left"] for f in (False, True)]
    assert left == [90, 25]


class KeySsh(BinSsh):
    """An API key (made up) set in the shell the script runs in."""

    def _exec(self, command: str):
        env = {k: v for k, v in os.environ.items() if k not in AGENT_FOLDERS}
        env.update(HOME=self.home, PATH=os.path.join(self.home, ".local", "bin"), ANTHROPIC_API_KEY="made-up")
        return subprocess.run([sys.executable, *shlex.split(command)[1:]], capture_output=True, text=True, env=env,
                              timeout=20)


# as Claude Code does: with the key in the shell it answers for the key, which has no limits; else for the plan
BY_KEY_OR_PLAN = """import os
key = os.environ.get("ANTHROPIC_API_KEY")
print(json.dumps({"type": "system", "apiKeySource": "ANTHROPIC_API_KEY" if key else "none"}))
limits = None if key or PLAN_SILENT else {"limits": [{"group": "session", "percent": 30}]}
print(json.dumps({"usage_report": {"session": {}, "rate_limits": limits}}))"""


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in agent is a POSIX script")
@pytest.mark.parametrize("sign_in,saved,silent,want", [
    # (no_limits, stale, what is left)
    (True, True, False, (False, False, [70])),  # both a plan and a key: the plan's numbers, asked now
    (True, True, True, (False, True, [60])),  # no answer for the plan: its last numbers stay
    (True, False, True, (False, True, [])),
    (False, True, False, (False, True, [60])),
    (False, False, False, (True, False, [])),  # only a key
])
def test_an_api_key_beside_a_plan_never_takes_the_plans_numbers(tmp_path, sign_in, saved, silent, want):
    (tmp_path / ".claude").mkdir()
    if sign_in:
        (tmp_path / ".claude" / ".credentials.json").write_text("made up, never read")
    if saved:
        (tmp_path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": _claude_cached(40)}))
    _fake_claude(tmp_path, BY_KEY_OR_PLAN.replace("PLAN_SILENT", str(silent)))
    card = agent_usage.read(KeySsh(tmp_path), fresh=True, agent="claude")["agents"][0]
    assert (card["no_limits"], card["stale"], [w["left"] for w in card["windows"]]) == want


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in agent is a POSIX script")
@pytest.mark.parametrize("why,signed,want", [
    ("chatgpt authentication required to read rate limits", "after", (True, False, [])),
    ("chatgpt authentication required to read rate limits", "before", (False, True, [65])),
    ("failed to fetch codex rate limits", "after", (False, True, [65])),
])
def test_codex_with_an_api_key_has_no_plan_limits(tmp_path, why, signed, want):
    _codex_record(tmp_path, used=35.0)
    rollout = next((tmp_path / ".codex").rglob("*.jsonl"))
    row = json.loads(rollout.read_text().splitlines()[0])
    rollout.write_text(json.dumps({**row, "timestamp": 1_790_000_000}) + "\n")
    auth = tmp_path / ".codex" / "auth.json"
    auth.write_text("made up, never read")
    at = 1_790_000_000 + (100 if signed == "after" else -100)
    os.utime(auth, (at, at))
    _fake_codex(tmp_path, f"""
import json, sys
for raw in sys.stdin:
    msg = json.loads(raw)
    if msg.get("id") == 1:
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
    elif msg.get("id") == 2:
        print(json.dumps({{"id": 2, "error": {{"code": -32600, "message": {why!r}}}}}), flush=True)
""")
    card = agent_usage.read(BinSsh(tmp_path), fresh=True, agent="codex")["agents"][0]
    assert (card["no_limits"], card["stale"], [w["left"] for w in card["windows"]], card["since"]) == (*want, at)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in agent is a POSIX script")
@pytest.mark.parametrize("auth,no_plan", [('{"loggedIn": false, "authMethod": "none"}', True),
                                          ('{"loggedIn": true, "authMethod": "claude.ai"}', False), ("unknown", False)])
def test_a_sign_in_file_without_a_plan_is_not_a_plan(tmp_path, auth, no_plan):
    """The file can hold only an MCP server's sign-in: Claude itself says whether there is a plan."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / ".credentials.json").write_text("made up, never read")
    _fake_claude(tmp_path, f"""import os
assert "ANTHROPIC_API_KEY" not in os.environ
if sys.argv[1:3] == ["auth", "status"]:
    print({auth!r})
    sys.exit(1)
print(json.dumps({{"type": "system", "apiKeySource": "none"}}))
print(json.dumps({{"type": "result", "is_error": False, "local_command": "usage"}}))""")
    card = agent_usage.read(KeySsh(tmp_path), fresh=True, agent="claude")["agents"][0]
    assert (card["no_limits"], card["stale"]) == (no_plan, not no_plan)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in agent is a POSIX script")
def test_a_key_alone_without_a_usage_report_has_no_plan_limits(tmp_path):
    (tmp_path / ".claude").mkdir()
    _fake_claude(tmp_path, "print(json.dumps({'type': 'system', 'apiKeySource': 'ANTHROPIC_API_KEY'}))\n"
                           "print(json.dumps({'type': 'result', 'is_error': False, 'local_command': 'usage'}))")
    assert agent_usage.read(KeySsh(tmp_path), fresh=True, agent="claude")["agents"][0]["no_limits"] is True
