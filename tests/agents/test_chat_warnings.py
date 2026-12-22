"""Tests for surfacing terminal usage/rate-limit warnings in Chat view and live model PATH handling."""

from types import SimpleNamespace

from hpc_hub.agents import chat_agy, chat_codex, chat_cursor, chat_view


def test_codex_limit_warning_from_terminal_screen():
    pane = "\n".join([
        "› fix the bug",
        "",
        "⚠ Heads up, you have less than 10% of your 5h limit left. Run /status for a breakdown.",
        "",
        "• Fixed lessons.html.",
        "",
        "⚠ Heads up, you have less than 5% of your 5h limit left. Run /status for a breakdown.",
        "",
        "› \x1b[2mAsk Codex to do anything\x1b[0m",
        "",
        "  GPT-6.3-Astra medium · /home/jdoe/thesis",
        "  ← for agents · ? for shortcuts                     ⚠ 4 warnings · f2 to view",
    ])
    got = chat_codex.parse_screen(pane)
    assert got["warning"] == "Heads up, you have less than 5% of your 5h limit left. Run /status for a breakdown."


def test_codex_warning_event_in_jsonl_becomes_warn_note():
    lines = [
        {"type": "event_msg", "at": 100, "payload": {"type": "warning", "message": "Approaching 5h limit"}},
    ]
    assert chat_codex.events(lines) == [
        {"kind": "note", "id": "c100", "text": "Approaching 5h limit", "warn": True},
    ]


def test_claude_agy_and_cursor_screens_surface_limit_warnings_without_prose_false_positives():
    claude_pane = "\n".join([
        "• I checked the rate limit code and updated it.",
        "──────────────────────────",
        "❯ ",
        "──────────────────────────",
        "  Approaching your 5-hour limit · resets 5pm",
        "  ? for shortcuts",
    ])
    assert chat_view.parse_screen(claude_pane)["warning"] == "Approaching your 5-hour limit · resets 5pm"

    prose_only = "\n".join([
        "› how does the 5h limit warning work?",
        "• You have hit your limit when used_percent reaches 100%.",
        "──────────────────────────",
        "❯ ",
        "──────────────────────────",
        "  ? for shortcuts",
    ])
    assert "warning" not in chat_view.parse_screen(prose_only)

    agy_pane = "\n".join([
        "⚠ Quota limit reached for Gemini 4 Neon",
        "──────────────────────────",
        "> ",
        "──────────────────────────",
        "  auto · Gemini 4 Neon · high",
    ])
    assert chat_agy.parse_screen(agy_pane)["warning"] == "Quota limit reached for Gemini 4 Neon"

    cursor_pane = "\n".join([
        "⚠ Usage limit reached. Upgrade or wait for reset.",
        "──────────────────────────",
        "→ ",
        "──────────────────────────",
    ])
    assert chat_cursor.parse_screen(cursor_pane)["warning"] == "Usage limit reached. Upgrade or wait for reset."


def test_agy_and_cursor_models_include_local_bin_on_path():
    seen = []

    class FakeSsh:
        def read(self, cmd, timeout=20):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stdout="gemini-4-neon-high\tGemini 4 Neon (High)\n")

    ssh = FakeSsh()
    got_agy = chat_agy.models(ssh)
    assert got_agy[0]["slug"] == "gemini-4-neon"
    assert '$HOME/.local/bin' in seen[0]

    chat_cursor.models(ssh)
    assert '$HOME/.local/bin' in seen[1]


def test_agent_replies_and_command_output_are_not_limit_warnings():
    """Lines under a reply's or a tool's bullet are the agent's prose: words like "hit your limit" or a cluster's
    "Disk quota exceeded" there are no notice of the agent's own limits."""
    claude_pane = "\n".join([
        "⏺ Here is how the warning works in the code:",
        "  when you have hit your limit the CLI prints a notice,",
        "",
        "  and quota exceeded errors go to the log.",
        "⏺ Bash(cp big.dat ~/scratch)",
        "  ⎿  cp: error writing 'big.dat': Disk quota exceeded",
        "──────────────────────────",
        "❯ ",
        "──────────────────────────",
        "  ? for shortcuts",
    ])
    assert "warning" not in chat_view.parse_screen(claude_pane)
    codex_pane = "\n".join([
        "› explain",
        "",
        "• The function checks usage.",
        "  You have used 80% of your weekly limit is what it prints.",
        "",
        "› Ask Codex to do anything",
        "  GPT-6.3-Astra medium · /home/jdoe/thesis",
    ])
    assert "warning" not in chat_codex.parse_screen(codex_pane)


def test_your_own_message_on_the_screen_is_not_a_limit_warning():
    edge = "──────────────────────────"
    said = ["❯ Please look at this mail:", "  you have hit your usage limit", "", "  weekly limit reached, what now?"]
    foot = [edge, "❯ ", edge, "  ? for shortcuts"]
    assert "warning" not in chat_view.parse_screen("\n".join([*said, "", *foot]))
    # the agent's own notice under it still counts
    notice = "  ⎿  You've hit your weekly limit · resets 3pm"
    assert "hit your weekly limit" in chat_view.parse_screen("\n".join([*said, notice, "", *foot]))["warning"]
    # and the one under ChatGPT's input box, after an empty row
    codex = "\n".join(["› Ask Codex to do anything", "", "  You've hit your usage limit"])
    assert chat_view.limit_warning(codex.splitlines()) == "You've hit your usage limit"
