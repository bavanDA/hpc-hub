"""The backend's words come from the app's words file, by key (core/text.py), and reach the app as keys."""

import ast
import json
import pickle
import re
from pathlib import Path

import pytest

from hpc_hub.api.server import Server
from hpc_hub.core import text
from hpc_hub.core.text import t, tn

ROOT = Path(__file__).resolve().parents[2]
WORDS = {"backend": {"vpn": {"failed": "VPN sign-in failed: {reason}", "plain": "VPN rejected the password"},
                     "files": {"copied": {"one": "{n} file copied to {where}", "other": "{n} files copied to {where}"}},
                     "card": {"couldNot": "{name} could not connect: {error}"}}}


@pytest.fixture
def words(monkeypatch):
    monkeypatch.setattr(text, "_english", lambda: WORDS)


def test_a_text_is_its_english_sentence(words):
    said = t("backend.vpn.failed", reason="timed out")
    assert said == "VPN sign-in failed: timed out" and isinstance(said, str)  # logs, tests, the GTK app: plain text
    assert said.key == "backend.vpn.failed" and said.values == {"reason": "timed out"}
    assert str(RuntimeError(said)) == "VPN sign-in failed: timed out"


def test_counts_pick_one_or_other(words):
    assert tn("backend.files.copied", 1, where="Wulver") == "1 file copied to Wulver"
    assert tn("backend.files.copied", 3, where="Wulver") == "3 files copied to Wulver"


def test_a_missing_key_is_found_at_once(words):
    with pytest.raises(KeyError):
        t("backend.vpn.nope")
    with pytest.raises(KeyError):
        tn("backend.vpn.plain", 2)  # not a "one"/"other" text


def test_on_the_wire_a_text_is_its_key_values_and_english(words):
    inner = t("backend.vpn.plain")
    said = t("backend.card.couldNot", name="Wulver", error=inner)
    assert text.wire({"state": "Error", "detail": said, "rows": [tn("backend.files.copied", 2, where="Yale")]}) == {
        "state": "Error",
        "detail": {"$t": "backend.card.couldNot", "en": "Wulver could not connect: VPN rejected the password",
                   "v": {"name": "Wulver", "error": {"$t": "backend.vpn.plain", "en": "VPN rejected the password"}}},
        "rows": [{"$t": "backend.files.copied", "en": "2 files copied to Yale", "v": {"where": "Yale"}, "n": 2}]}


def test_a_message_without_text_goes_as_it_is(words):
    plain = {"rows": [{"name": "a", "size": 1}], "ok": True}
    assert text.wire(plain) is plain  # nothing copied


def test_glued_into_a_string_it_is_plain_english(words):
    glued = "Error: " + t("backend.vpn.plain")
    assert type(glued) is str and text.wire({"d": glued}) == {"d": "Error: VPN rejected the password"}


def test_copies_keep_the_key(words):
    for said in (t("backend.vpn.failed", reason="x"), tn("backend.files.copied", 2, where="Yale")):
        again = pickle.loads(pickle.dumps(said))
        assert again == said and again.key == said.key and again.wire() == said.wire()


def test_an_error_raised_with_a_text_reaches_the_app_as_one(words):
    out: list[str] = []

    class Out:
        def write(self, line):
            out.append(line)

        def flush(self):
            pass

    server = Server(out=Out())
    from hpc_hub.api import server as module

    def fails():
        raise RuntimeError(t("backend.vpn.failed", reason="timed out"))

    module.METHODS["test.fails"] = fails
    try:
        server._call({"id": 1, "method": "test.fails"})
    finally:
        del module.METHODS["test.fails"]
    error = json.loads(out[-1])["error"]
    assert error["message"] == {"$t": "backend.vpn.failed", "en": "VPN sign-in failed: timed out",
                                "v": {"reason": "timed out"}}


MUTANT = re.compile(r"__mutmut_\d+$")  # mutmut's copy (mutants/) holds each mutant as a function of this name


def without_mutants(source: str) -> str:
    """A module's text without mutmut's mutants of its functions: the mutation job runs these tests on its copy, where
    a mutant's key in other letters ("backend.app.xxanswerNotSentxx") is planted."""
    lines = source.split("\n")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        tree = None
    for node in ast.walk(tree) if tree else ():
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and MUTANT.search(node.name):
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            for i in range(first - 1, node.end_lineno or node.lineno):
                lines[i] = ""
    return "\n".join(lines)


def backend_keys(source: str) -> set[str]:
    """The t()/tn() keys a module's text names."""
    return {m.group(1) for m in re.finditer(r"\btn?\(\s*[\"'](backend\.[\w.]+)[\"']", without_mutants(source))}


def test_the_key_scan_leaves_out_mutmuts_mutants_and_keeps_the_original():
    source = ('def f():\n    return t("backend.app.answerNotSent")\n\n'
              'def x_f__mutmut_orig():\n    return t("backend.app.answerNotSent")\n\n'
              'def x_f__mutmut_1():\n    return t("backend.app.answernotsent")\n\n'
              'async def x_g__mutmut_12():\n    return tn("XXbackend.app.xXX", 2)\n')
    assert backend_keys(source) == {"backend.app.answerNotSent"}


@pytest.mark.source_scan
def test_every_key_the_backend_uses_is_in_the_words_file():
    """Like the app's typed keys: a t()/tn() key that isn't in hpc_hub/locales/en.json fails here, not in front of
    someone whose connection just failed."""
    used = set()
    for path in (p for p in (ROOT / "hpc_hub").rglob("*.py") if p.name != "text.py"):  # its notes show made-up keys
        used |= {(key, path.name) for key in backend_keys(path.read_text(encoding="utf-8"))}
    missing = [(key, name) for key, name in sorted(used) if text.lookup(key) is None]
    assert not missing, missing


def test_the_words_file_ships_with_the_backend():
    assert text.FILE == ROOT / "hpc_hub" / "locales" / "en.json"
    assert "locales" in (ROOT / "packaging" / "backend.spec").read_text()  # the built backend (PyInstaller)


def test_an_answer_that_holds_itself_does_not_go_round_for_ever():
    """2026-12-06: wire() looked for a Text in a structure that holds itself for ever, growing, on every answer;
    now it comes back, and json says what is wrong with it."""
    import threading

    from hpc_hub.core import text

    loop: list = [1]
    loop.append(loop)
    with_text: dict = {"a": text.Text("backend.connect.signInTooSlow", {})}
    with_text["self"] = with_text
    got: list = []
    worker = threading.Thread(target=lambda: got.extend([text._has(loop), text._has(with_text)]), daemon=True)
    worker.start()
    worker.join(20)
    assert got == [False, True]
