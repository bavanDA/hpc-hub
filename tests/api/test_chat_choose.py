"""An answer to a menu worked with the arrows. Its keys may take a while to land on a slow computer, or be dropped
(2026-12-11 report: "when I start new chat, it stucks": Claude drops the keys that come in the first moment of its
menu, and with the arrow lost, Enter took the marked "No, exit"). So each arrow is seen before the next, Enter goes
once, and a question whose keys can't be told stays open."""
import itertools
import re
from types import SimpleNamespace

import pytest

from hpc_hub.agents import chat_agents, chat_codex, chat_cursor, chat_view
from hpc_hub.api.methods import chat

CLAUDE, CODEX = "hpchub-claude-1-ab12cd34", "hpchub-codex-1-143000"
TRUST = ["No, exit", "Yes, I trust this folder"]
SIX = ["a", "b", "c", "d", "e", "f"]


class Menu:
    """An agent's menu in a terminal, on a clock of its own. late: seconds until a key lands; each: seconds it is at
    work on one; drops: first keys that are lost; ready: seconds it drops keys at first; ends: does the mark go round
    at the ends; numbers: choices with numbers, picked by them; then: the labels and the mark of the next question."""

    def __init__(self, labels, mark=0, drops=0, after=None, late=0.0, each=0.0, ready=0.0, ends=True, numbers=False,
                 then=None):
        self.labels, self.mark, self.drops, self.after = labels, mark, drops, after
        self.late, self.each, self.ready, self.ends, self.numbers = late, each, ready, ends, numbers
        self.now, self.free, self.coming = 1000.0, 0.0, []
        self.drawn = self.now
        self.chose, self.after_that, self.sent = None, [], []
        self.title, self.then, self.answers = "Do you trust this folder?", then, []

    def sleep(self, s):
        self.now += s

    def land(self):
        while self.coming and self.coming[0][0] <= self.now:
            if self.chose is None:
                self.land_one()
                if self.chose is not None:
                    self.answers.append(self.chose)
                    if self.then:
                        (self.labels, self.mark), self.then = self.then, None
                        self.chose, self.title = None, "And the next one?"
            else:
                self.after_that.append(self.coming.pop(0)[1])

    def land_one(self):
        k = self.coming.pop(0)[1]
        if k == "Enter":
            self.chose = self.labels[self.mark]
        elif k in ("Down", "Up"):
            to = self.mark + (1 if k == "Down" else -1)
            self.mark = to % len(self.labels) if self.ends else min(max(to, 0), len(self.labels) - 1)
        elif self.numbers:
            self.chose = self.labels[int(k) - 1]

    def screen(self, ssh, session, node=""):
        self.now += 0.02
        self.land()
        if self.chose is not None:
            return {"ask": self.after, "box": not self.after}
        return {"ask": {"question": self.title, "detail": "ls", "pane": "ls", "options": [
            {"key": str(i + 1) if self.numbers else f"move:{i - self.mark:+d}", "label": x}
            for i, x in enumerate(self.labels)], "marked": self.mark}}

    def press(self, ssh, line):
        line = re.sub(r"\( mark\(\) .*?sleep 0\.03; done \)", "", line)  # not run here: Claude's process is seen
        keys = re.search(r"send-keys -t \S+ ([\w ]+)", line).group(1).split()
        self.sent.append(keys)
        for k in keys:
            if self.drops > 0 or self.now < self.drawn + self.ready:
                self.drops -= 1
                continue
            self.free = max(self.free, self.now + self.late) + self.each
            self.coming.append((self.free, k))
        self.now += 0.02


def press(menu, session, n, node=""):
    """Press the nth choice (from 0) of the question that shows now, as the view does: by its key and with its id."""
    ask = chat.screen("wulver", session, node)["ask"]
    return chat.key("wulver", session, ask["options"][n]["key"], node, ask=ask["id"])


@pytest.fixture
def show(monkeypatch):
    def use(menu, session=CLAUDE):
        chat.no_key(session)
        monkeypatch.setattr(chat_agents.agent(session).module, "screen", menu.screen)
        monkeypatch.setattr(chat.tmux, "run", menu.press)
        monkeypatch.setattr(chat, "time", SimpleNamespace(sleep=menu.sleep, monotonic=lambda: menu.now))
        monkeypatch.setattr(chat, "hub", lambda: type("H", (), {
            "connected": lambda self, c: type("S", (), {"ssh": "ssh"})()})())
        return menu
    yield use
    for session in (CLAUDE, CODEX):
        chat.no_key(session)


SPEEDS = [(late, each) for late in (0, 0.3, 0.6, 1.2, 1.6, 1.9, 2.4, 3.2, 4.0) for each in (0, 0.3, 0.8)] + [
    (9, 0), (20, 0), (0, 9)]


@pytest.mark.parametrize("ends", [True, False])
@pytest.mark.parametrize("session", [CLAUDE, CODEX])
@pytest.mark.parametrize("labels", [TRUST, SIX[:3], SIX])
def test_no_speed_makes_it_another_choice(show, labels, session, ends):
    for (late, each), mark, at in itertools.product(SPEEDS, range(len(labels)), range(len(labels))):
        menu = show(Menu(labels, mark=mark, late=late, each=each, ends=ends), session)
        how = f"{late=} {each=} {mark=} {at=}"
        if late + each < 5:
            assert press(menu, session, at) == {"pressed": True}, how
        else:
            for _ in range(3):  # and pressed again by someone who sees it still open
                try:
                    press(menu, session, at)
                except RuntimeError as e:
                    assert "did not take the answer yet" in str(e), how
                if menu.chose:
                    break
        menu.sleep(60)
        menu.land()
        assert menu.chose in (labels[at], None if late + each >= 5 else labels[at]), how
        assert menu.after_that == [] and menu.sent.count(["Enter"]) <= 1, how


@pytest.mark.parametrize("drops", range(1, 4))
@pytest.mark.parametrize("labels", [TRUST, SIX[:3]])
@pytest.mark.parametrize("at", [0, 1])
def test_keys_that_are_lost_leave_the_question_open_and_it_is_answered_later(show, drops, labels, at):
    menu = show(Menu(labels, drops=drops))
    for _ in range(drops):
        if menu.chose:
            break
        with pytest.raises(RuntimeError, match="did not take the answer yet"):
            press(menu, CLAUDE, at)
        assert menu.chose is None
        menu.sleep(chat.KEY_HELD + 1)
    if not menu.chose:
        assert press(menu, CLAUDE, at) == {"pressed": True}
    assert menu.chose == labels[at] and menu.after_that == []


def test_a_menu_that_was_just_drawn_gets_its_first_key_a_moment_later(show):
    for at in (0, 1):
        menu = show(Menu(TRUST, ready=0.8))
        assert press(menu, CLAUDE, at) == {"pressed": True}
        assert menu.chose == TRUST[at]


def test_a_question_that_showed_for_a_while_is_answered_at_once(show):
    menu = show(Menu(TRUST))
    chat.screen("wulver", CLAUDE)
    menu.sleep(3)
    before = menu.now
    assert press(menu, CLAUDE, 1) == {"pressed": True}
    assert menu.now - before < 0.5


def test_a_key_that_did_nothing_holds_every_other_back_until_its_time_is_over(show):
    """Enter or a number: no arrow goes to find out either, as it could land on the next question."""
    for numbers, sent in ((False, "Enter"), (True, "1")):
        menu = show(Menu(SIX[:3], drops=1, numbers=numbers))
        for n in (0, 1, 2):
            try:
                assert press(menu, CLAUDE, n) == {"pressed": True} and numbers and n == 0
            except RuntimeError as e:
                assert "did not take the answer yet" in str(e)
        assert menu.sent == [[sent]] and menu.chose is None
        menu.sleep(chat.KEY_HELD)
        assert press(menu, CLAUDE, 0) == {"pressed": True}
        menu.land()
        assert menu.chose == "a" and menu.sent == [[sent], [sent]]


def test_a_number_goes_once(show):
    """Pressed again while the first is on its way, it would answer the next question."""
    for late in (0, 3, 8, 30):
        menu = show(Menu(SIX[:3], late=late, numbers=True))
        for _ in range(3):
            try:
                assert press(menu, CLAUDE, 1) == {"pressed": True} or menu.chose
            except RuntimeError as e:
                assert "did not take the answer yet" in str(e)
            menu.sleep(4)
            if chat.screen("wulver", CLAUDE)["ask"] is None:
                break
        menu.sleep(60)
        menu.land()
        assert menu.chose == "b" and menu.sent == [["2"]] and menu.after_that == []


@pytest.mark.parametrize("numbers", [False, True])
@pytest.mark.parametrize("late", [3, 9, 20, 60])
def test_a_key_still_on_its_way_never_changes_the_answer_to_the_next_question(show, late, numbers):
    """Clicked, clicked again on another choice, and then the next question shows."""
    for again, after in itertools.product((3, 9, 30), (0, 1, 2)):
        menu = show(Menu(SIX[:3], mark=2, late=late, numbers=numbers, then=(SIX[:3], 2)))
        for n, pause in ((2, again), (0, again), (0, 0)):
            menu.land()
            if not menu.answers:  # else the next question shows
                try:
                    press(menu, CLAUDE, n)
                except RuntimeError as e:
                    assert "did not take the answer yet" in str(e)
                menu.sleep(pause)
        menu.sleep(70)
        menu.screen("ssh", CLAUDE)
        assert menu.answers == ["c"]
        press_slow(menu, after)
        assert menu.answers in (["c"], ["c", SIX[after]])


def press_slow(menu, n):
    try:
        press(menu, CLAUDE, n)
    except RuntimeError as e:
        assert "did not take the answer yet" in str(e)
    menu.sleep(300)
    menu.land()


def test_an_arrow_on_its_way_is_remembered_when_the_question_changes_by_itself(show):
    menu = show(Menu(SIX[:3], late=20))
    with pytest.raises(RuntimeError, match="did not take the answer yet"):
        press(menu, CLAUDE, 1)
    menu.labels, menu.title, menu.late = TRUST, "Another one?", 0
    for _ in range(2):
        with pytest.raises(RuntimeError, match="did not take the answer yet"):
            press(menu, CLAUDE, 0)
    menu.sleep(chat.KEY_HELD)
    assert press(menu, CLAUDE, 0) == {"pressed": True}
    assert menu.chose == "No, exit"


def test_a_page_from_before_is_told_to_load_again_also_for_no(show):
    """Its key says how far a choice was from the mark, and the mark may have moved since."""
    menu = show(Menu(SIX[:3]))
    ask = chat.screen("wulver", CLAUDE)["ask"]
    menu.mark = 1
    with pytest.raises(RuntimeError, match="Load this page again"):
        chat.key("wulver", CLAUDE, "move:+1", ask=ask["id"])
    assert menu.sent == []


def test_an_arrow_that_landed_after_you_were_told_counts(show):
    menu = show(Menu(SIX[:3], late=9))
    with pytest.raises(RuntimeError, match="did not take the answer yet"):
        press(menu, CLAUDE, 1)
    menu.sleep(9)
    menu.late = 0
    assert press(menu, CLAUDE, 0) == {"pressed": True}
    assert menu.chose == "a" and menu.sent == [["Down"], ["Up"], ["Enter"]]


def test_an_arrow_on_its_way_holds_other_keys_back(show):
    menu = show(Menu(TRUST, late=30))
    for at in (1, 0, 1):
        with pytest.raises(RuntimeError, match="did not take the answer yet"):
            press(menu, CLAUDE, at)
        if at == 0:
            break
    assert menu.sent == [["Down"]]


def test_a_mark_that_moves_by_itself_gets_no_enter(show):
    """Someone at the terminal, or an arrow from before."""
    menu = show(Menu(SIX, late=0.2))
    menu.coming = [(menu.now + 1.1, "Down"), (menu.now + 1.1, "Down")]
    with pytest.raises(RuntimeError, match="did not take the answer yet"):
        press(menu, CLAUDE, 1)
    assert menu.chose is None and menu.sent == [["Down"]]


def test_a_choice_is_the_one_you_saw_also_when_the_mark_has_moved_since(show):
    menu = show(Menu(SIX[:3]))
    ask = chat.screen("wulver", CLAUDE)["ask"]
    menu.mark = 1
    assert chat.key("wulver", CLAUDE, ask["options"][1]["key"], ask=ask["id"]) == {"pressed": True}
    assert menu.chose == "b"
    assert [o["key"] for o in ask["options"]] == ["pick:1", "pick:2", "pick:3"]
    menu = show(Menu(SIX[:3]))
    for bad in ("pick:0", "pick:4", "pick:", "pick:2\n", "pick:+1"):
        assert chat.key("wulver", CLAUDE, bad, ask=ask["id"]) == {"pressed": False, "changed": True}
    assert menu.sent == []


def test_enter_goes_only_once_the_mark_is_on_the_choice(show):
    menu = show(Menu(SIX[:3]))
    press(menu, CLAUDE, 2)
    assert menu.sent == [["Down"], ["Down"], ["Enter"]]


def test_the_marked_choice_and_those_above_it(show):
    menu = show(Menu(SIX[:4], mark=3))
    press(menu, CLAUDE, 1)
    assert menu.chose == "b" and menu.sent == [["Up"], ["Up"], ["Enter"]]
    menu = show(Menu(TRUST))
    press(menu, CLAUDE, 0)
    assert menu.chose == "No, exit" and menu.sent == [["Enter"]]


def test_a_slow_screen_never_gets_a_second_enter(show):
    """It would answer whatever comes next."""
    menu = show(Menu(TRUST, late=6))
    press(menu, CLAUDE, 1)
    assert menu.sent == [["Down"], ["Enter"]]


def test_the_next_question_is_left_alone(show):
    for after in ({"question": "Another one?", "detail": "", "options": [{"key": "move:+0", "label": "Yes"}]},
                  {"question": "Do you trust this folder?", "detail": "cat x", "options": [
                      {"key": "move:+0", "label": "No, exit"},
                      {"key": "move:+1", "label": "Yes, I trust this folder"}]}):
        menu = show(Menu(TRUST, after=after))
        press(menu, CLAUDE, 1)
        assert menu.chose == "Yes, I trust this folder" and menu.sent == [["Down"], ["Enter"]]


def test_an_agent_that_takes_nothing_is_said(show):
    menu = show(Menu(TRUST, drops=99))
    with pytest.raises(RuntimeError, match="Claude did not take the answer yet, so nothing more was pressed"):
        press(menu, CLAUDE, 1)
    assert menu.chose is None and menu.sent == [["Down"]]


def test_an_agent_that_was_started_again_has_no_key_on_its_way(show):
    menu = show(Menu(TRUST, drops=1))
    with pytest.raises(RuntimeError):
        press(menu, CLAUDE, 1)
    chat.no_key(CLAUDE)
    assert press(menu, CLAUDE, 1) == {"pressed": True} and menu.chose == TRUST[1]


def test_the_arrows_alone_for_every_agent():
    assert chat_view.key_command(CLAUDE, "go:+2").endswith("Down Down")
    assert chat_codex.key_command(CODEX, "go:-1").endswith(" Up")
    line = chat_cursor.key_command("hpchub-cursor-1-0ebb16f4", "go:+1")
    assert line.endswith(" Down") and "Enter" not in line
    for bad in ("go:", "go:+12", "go:+1; ls"):
        with pytest.raises(ValueError):
            chat_view.key_command(CLAUDE, bad)
