"""chat.mode: Shift+Tab until Claude's footer shows the mode, and an honest answer when it never does."""

import pytest

from hpc_hub.api.methods import chat

BOX = {"ready": True, "box": True, "at": {"box": "❯", "foot": "a mode"}}  # Claude's input box shows


class Fake:
    def __init__(self, cycle):
        self.cycle, self.at, self.keys = cycle, 0, []

    def screen(self, ssh, session, node=""):
        return {**BOX, "busy": False, "mode": self.cycle[self.at % len(self.cycle)], "ask": None}

    def press(self, ssh, line):
        self.keys.append(line)
        self.at += line.count("BTab")


@pytest.fixture
def fake(monkeypatch):
    def make(cycle):
        f = Fake(cycle)
        monkeypatch.setattr(chat.chat_view, "screen", f.screen)
        monkeypatch.setattr(chat.tmux, "run", f.press)
        monkeypatch.setattr(chat.time, "sleep", lambda s: None)
        monkeypatch.setattr(chat, "_held", {})
        monkeypatch.setattr(chat.chat_mode, "bypass_there", lambda *a: "yes" if "bypass" in cycle else "no")
        monkeypatch.setattr(chat, "hub", lambda: type("H", (), {"connected": lambda self, c: type("S", (), {
            "ssh": None})()})())
        return f
    return make


def test_an_agent_that_reads_no_further_back_answers_the_files_start():
    got = chat.read_before("wulver", "hpchub-codex-1-3f2a9c1e", "~/.codex/sessions/rollout.jsonl", 500)
    assert got == {"start": 0, "trimmed": False, "events": [], "links": []}


def test_it_presses_until_the_footer_shows_the_mode(fake):
    f = fake(["ask", "edits", "plan"])
    assert chat.mode("wulver", "hpchub-claude-1-3f2a9c1e", "plan", "n0042")["mode"] == "plan"
    assert len(f.keys) == 2 and all(k.count("BTab") == 1 for k in f.keys)  # one press, a look, the next


def test_a_press_that_moves_nothing_yet_is_the_only_one(fake, monkeypatch):
    f = fake(["ask", "edits", "plan"])
    monkeypatch.setattr(chat.tmux, "run", lambda ssh, line: f.keys.append(line))  # Claude is held up
    for want in ("plan", "edits"):
        with pytest.raises(RuntimeError, match="hasn't switched yet"):
            chat.mode("wulver", "s", want)
    assert len(f.keys) == 1
    f.at = 1  # it lands
    monkeypatch.setattr(chat.tmux, "run", f.press)
    assert chat.mode("wulver", "s", "plan")["mode"] == "plan" and len(f.keys) == 2


def test_a_notice_right_after_a_press_does_not_free_the_next(fake, monkeypatch):
    f = fake(["ask", "edits", "plan"])
    monkeypatch.setattr(chat.tmux, "run", lambda ssh, line: f.keys.append(line))
    reads = iter(["ask", "", "ask"])
    monkeypatch.setattr(chat.chat_view, "screen", lambda *a, **k: {**BOX, "mode": next(reads), "ask": None})
    with pytest.raises(RuntimeError, match="doesn't say which mode"):
        chat.mode("wulver", "s", "plan")
    with pytest.raises(RuntimeError, match="hasn't switched yet"):
        chat.mode("wulver", "s", "plan")
    assert len(f.keys) == 1


def test_a_press_that_never_landed_is_not_waited_for_for_ever(fake, monkeypatch):
    f = fake(["ask", "edits", "plan"])
    monkeypatch.setitem(chat._held, "s", ("ask", chat.time.monotonic() - chat.MODE_HELD - 1))
    assert chat.mode("wulver", "s", "edits")["mode"] == "edits" and len(f.keys) == 1


def test_a_mode_claude_does_not_offer_is_said_not_faked(fake):
    f = fake(["ask", "edits", "plan"])
    with pytest.raises(RuntimeError, match="didn't offer that mode"):
        chat.mode("wulver", "s", "auto")
    assert len(f.keys) == 3 and f.cycle[f.at % 3] == "ask"  # once round, one at a time


def test_a_refused_mode_leaves_claude_in_the_one_it_was_in(fake):
    for first in range(3):
        f = fake(["ask", "edits", "plan"])
        f.at = first
        with pytest.raises(RuntimeError, match="didn't offer that mode. Some"):
            chat.mode("wulver", "s", "auto")
        assert f.at % 3 == first


ALL = ["ask", "edits", "plan", "bypass", "auto"]


@pytest.mark.parametrize("cycle", [ALL, ALL[:4], ["ask", "edits", "bypass", "auto"], ["ask", "edits", "bypass"]])
@pytest.mark.parametrize("first", ALL + ["dontAsk"])
@pytest.mark.parametrize("want", ["ask", "edits", "plan", "auto"])
def test_no_switch_goes_through_bypass(fake, monkeypatch, cycle, first, want):
    if first not in [*cycle, "dontAsk"]:
        return
    f = fake(cycle)

    def screen(*a, **k):
        now = first if first == "dontAsk" and not f.keys else cycle[f.at % len(cycle)]
        return {**BOX, "mode": now, "ask": None}
    monkeypatch.setattr(chat.chat_view, "screen", screen)
    f.at = cycle.index(first) if first in cycle else len(cycle) - 1
    began = f.at
    try:
        assert chat.mode("wulver", "s", want)["mode"] == want
    except RuntimeError as e:
        assert "Bypass" in str(e) or "is in another one now" in str(e)
    assert "bypass" not in [cycle[i % len(cycle)] for i in range(began + 1, f.at + 1)]
    if (first, want) in [("ask", "edits"), ("auto", "ask"), ("auto", "edits"), ("bypass", "ask"), ("bypass", "edits")]:
        assert screen()["mode"] == want  # these ways never pass it


@pytest.mark.parametrize("first,want", [("ask", "auto"), ("edits", "auto"), ("plan", "auto"), ("plan", "ask")])
def test_a_bypass_nobody_knew_of_is_left_at_once(fake, monkeypatch, first, want):
    f = fake(ALL)
    monkeypatch.setattr(chat.chat_mode, "bypass_there", lambda *a: "no")
    f.at = ALL.index(first)
    assert chat.mode("wulver", "s", want)["mode"] == want
    f = fake(ALL[:4])  # and with no Auto after it
    monkeypatch.setattr(chat.chat_mode, "bypass_there", lambda *a: "no")
    f.at = ALL.index(first)
    if want == "auto":
        with pytest.raises(RuntimeError):
            chat.mode("wulver", "s", want)
        assert ALL[f.at % 4] != "bypass"


def test_a_claude_whose_start_cannot_be_read_is_switched_in_the_terminal(fake, monkeypatch):
    f = fake(["ask", "edits", "plan", "auto"])
    monkeypatch.setattr(chat.chat_mode, "bypass_there", lambda *a: "unknown")
    with pytest.raises(RuntimeError, match="can't tell how Claude was started"):
        chat.mode("wulver", "s", "auto")
    assert f.keys == [] and chat.mode("wulver", "s", "edits")["mode"] == "edits"


def test_already_there_presses_nothing(fake):
    f = fake(["edits"])
    chat.mode("wulver", "s", "edits")
    assert f.keys == []


class Slow(Fake):
    """A footer drawn late (a node over ssh): the first read after a press still shows the old mode."""
    def __init__(self, cycle):
        super().__init__(cycle)
        self.shown, self.reads = 0, 0

    def screen(self, ssh, session, node=""):
        self.reads += 1
        out = {**BOX, "busy": False, "mode": self.cycle[self.shown % len(self.cycle)], "ask": None}
        self.shown = self.at  # the press shows up from the next read on
        return out


@pytest.fixture
def slow(monkeypatch, fake):
    def make(cycle):
        fake(cycle)
        f = Slow(cycle)
        monkeypatch.setattr(chat.chat_view, "screen", f.screen)
        monkeypatch.setattr(chat.tmux, "run", f.press)
        return f
    return make


def test_a_late_footer_is_waited_for_not_pressed_past(slow):
    """2026-11-19 reports: pressing again before the footer changed skipped modes, and the switch gave up."""
    f = slow(["ask", "edits", "plan", "auto"])
    assert chat.mode("wulver", "s", "auto", "n0042")["mode"] == "auto"
    assert len(f.keys) == 3 and f.at == 3  # each after the footer moved, none past it


def test_back_to_ask_from_auto_goes_round_once(slow):
    f = slow(["auto", "ask", "edits", "plan"])
    assert chat.mode("wulver", "s", "ask")["mode"] == "ask"
    assert len(f.keys) == 1


def test_a_question_that_appears_after_a_press_stops_the_presses(monkeypatch, fake):
    f = fake(["ask", "edits"])
    reads = iter([{**BOX, "mode": "ask", "ask": None}, {"mode": "ask", "ask": {"question": "Do you want?"}}])
    monkeypatch.setattr(chat.chat_view, "screen", lambda *a, **k: next(reads))
    with pytest.raises(RuntimeError, match="Answer Claude's question first"):
        chat.mode("wulver", "s", "plan")
    assert len(f.keys) == 1



def test_a_mode_that_does_not_show_is_not_switched_blindly(monkeypatch):
    """A notice in the mode's place ("14 new features"): Shift+Tab pressed on and on ended in some mode or other."""
    ran = []
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {
        "connected": lambda _, c: type("S", (), {"ssh": "ssh"})()})())
    monkeypatch.setattr(chat.tmux, "run", lambda ssh, line: ran.append(line))
    monkeypatch.setattr(chat.chat_view, "screen", lambda *a, **k: {"mode": "", "ask": None, "ready": True, "box": True})
    with pytest.raises(RuntimeError, match="doesn't say which mode"):
        chat.mode("wulver", "s", "plan")
    assert ran == []


# 2026-11-20 report (Linux): switching modes was slow and still failed now and then; and while Claude was starting
# nothing said so. Each press used to be its own trip over ssh to the node.
@pytest.mark.parametrize("first,want,presses", [("ask", "plan", 2), ("ask", "auto", 3), ("edits", "plan", 1),
                                                ("auto", "ask", 1), ("plan", "edits", 3), ("ask", "ask", 0)])
def test_a_switch_takes_no_press_too_many(fake, first, want, presses):
    f = fake(["ask", "edits", "plan", "auto"])
    f.at = f.cycle.index(first)
    assert chat.mode("wulver", "s", want)["mode"] == want
    assert sum(k.count("BTab") for k in f.keys) == presses


def test_two_switches_at_once_press_once(fake, monkeypatch):
    f = fake(["ask", "edits", "plan"])
    said = []

    def press(ssh, line):  # the other page's switch comes while this press is on its way
        if not said:
            said.append("")
            with pytest.raises(RuntimeError, match="hasn't switched yet"):
                chat.mode("wulver", "s", "edits")
        f.press(ssh, line)
    monkeypatch.setattr(chat.tmux, "run", press)
    assert chat.mode("wulver", "s", "edits")["mode"] == "edits" and len(f.keys) == 1


def test_going_round_from_auto_back_to_edits(fake):
    f = fake(["auto", "ask", "edits", "plan"])
    assert chat.mode("wulver", "s", "edits")["mode"] == "edits"
    assert f.keys and all(k.endswith("BTab") and "BTab BTab" not in k for k in f.keys)  # one at a time
    assert len(f.keys) == 2


def test_claude_still_starting_says_so_and_presses_nothing(monkeypatch, fake):
    f = fake(["ask"])
    monkeypatch.setattr(chat.chat_view, "screen", lambda *a, **k: {"busy": False, "mode": "ask", "ask": None,
                                                                    "ready": False})
    with pytest.raises(RuntimeError, match="Claude is still starting"):
        chat.mode("wulver", "s", "plan")
    assert f.keys == []


def test_the_mode_key_is_one_press():
    from hpc_hub.agents import chat_view
    line = chat_view.key_command("hpchub-claude-1-3f2a9c1e", "mode")
    assert line.endswith("send-keys -t hpchub-claude-1-3f2a9c1e: BTab")
    assert chat_view.key_command("s", "mode", "n0042").endswith(" BTab'")  # on a node: inside its ssh line
    for several in ("mode:2", "mode:9"):
        with pytest.raises(ValueError):
            chat_view.key_command("s", several)


# -- chat.clear: what sits unsent in the box goes, nothing is sent (2026-11-30 report: a "۵" sat in Claude's box)

@pytest.fixture
def boxed(monkeypatch):
    ran = []
    monkeypatch.setattr(chat.tmux, "run", lambda ssh, line: ran.append(line))
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {"connected": lambda self, c: type("S", (), {
        "ssh": None})()})())

    def screen(draft, box=True):
        shown = {"busy": False, "mode": "ask", "ask": None, "ready": True, "box": box, "draft": draft,
                 "at": BOX["at"]}
        for m in (chat.chat_view, chat.chat_agents.chat_codex, chat.chat_agents.chat_cursor):
            monkeypatch.setattr(m, "screen", lambda *a, **k: shown)
    return ran, screen


def test_clear_empties_claudes_box_and_sends_nothing(boxed):
    ran, screen = boxed
    screen("۵")
    assert chat.clear("wulver", "hpchub-claude-1700001-ab12cd34") == {"cleared": True}
    assert len(ran) == 1 and "C-a C-k Delete" in ran[0] and "C-e C-u BSpace" in ran[0]
    assert "Enter" not in ran[0] and "paste-buffer" not in ran[0] and "Escape" not in ran[0] and "C-c" not in ran[0]


def test_clear_does_nothing_on_an_empty_box_or_a_question(boxed):
    ran, screen = boxed
    screen("")
    assert chat.clear("wulver", "hpchub-claude-1700001-ab12cd34") == {"cleared": False}
    screen("۵", box=False)  # a question or a menu is up: keys would answer it
    assert chat.clear("wulver", "hpchub-claude-1700001-ab12cd34") == {"cleared": False}
    assert ran == []


def test_clear_uses_each_agents_own_keys(boxed):
    ran, screen = boxed
    screen("draft")
    chat.clear("wulver", "hpchub-codex-1700001-143000")
    chat.clear("wulver", "hpchub-cursor-1700001-ab12cd34")
    assert "C-a C-k Delete" in ran[0]  # Codex's box takes Claude's keys
    assert ran[1].count("tmux send-keys -t") > 1 and "C-a" not in ran[1]  # Cursor's, a key at a time
    assert all("Enter" not in r for r in ran)
