"""Papers (LaTeX) and Read aloud say their words by key (core/text.py): errors, a git job's steps and end, an agent's
reason, Read aloud's line, each reaches the app as {"$t": key, ...}, so the app can say it in its language."""

import json
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api import server as server_module
from hpc_hub.api.methods import readaloud
from hpc_hub.api.methods.latex import files, jobs
from hpc_hub.api.server import Server
from hpc_hub.core import text
from hpc_hub.core.text import Text, t
from hpc_hub.latex import assist, branches, github, notes, pdfdiff
from hpc_hub.latex.git import GitError
from hpc_hub.latex.git_shell import rev
from hpc_hub.latex.sync.spots import resolve
from hpc_hub.pdf.readaloud import env


class FakeHub:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def emit(self, name, data):
        self.events.append((name, data))


@pytest.fixture
def h(monkeypatch):
    fake = FakeHub()
    monkeypatch.setattr(hub_module, "_hub", fake)
    return fake


def keyed(said, key: str, **values) -> dict:
    """said is a Text with this key (and these values), and goes to the app as one."""
    assert isinstance(said, Text) and said.key == key, said
    for k, v in values.items():
        assert said.values[k] == v
    wire = text.wire({"x": said})["x"]
    assert wire["$t"] == key and wire["en"] == str(said)
    return wire


def test_errors_from_the_paper_tools_keep_their_key():
    with pytest.raises(ValueError) as e:
        notes.add(None, "/home/jdoe/paper", "   ")  # nothing written: no trip to the cluster
    keyed(text.message(e.value), "backend.latex.notes.writeSomething")
    with pytest.raises(GitError) as e:
        rev("a..b")
    keyed(text.message(e.value), "backend.latex.noVersion", name="'a..b'")
    assert str(e.value) == "No version 'a..b'"  # the same English as before
    with pytest.raises(ValueError) as e:
        branches.switch(None, "/home/jdoe/paper", "main", "sideways", lambda s: None)
    keyed(text.message(e.value), "backend.latex.branches.noMode", mode="sideways")
    with pytest.raises(GitError) as e:
        resolve("<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n", [])
    keyed(text.message(e.value), "backend.latex.sync.pickEverySpot")
    with pytest.raises(ValueError) as e:
        files.inside("/home/jdoe/paper", "/home/jdoe/other/main.tex")
    keyed(text.message(e.value), "backend.latex.files.outsideProject")


def test_an_rpc_error_reaches_the_app_as_a_key():
    out: list[str] = []

    class Out:
        def write(self, line):
            out.append(line)

        def flush(self):
            pass

    ask = {"cluster": "wulver", "folder": "/home/jdoe/paper", "question": " ", "about": {}}
    Server(out=Out())._call({"id": 7, "method": "latex.agent_ask", "params": ask})
    assert "latex.agent_ask" in server_module.METHODS
    error = json.loads(out[-1])["error"]
    assert error["message"] == {"$t": "backend.latex.assist.writeQuestion", "en": "Write a question first"}


def test_a_version_pdf_that_did_not_compile_says_where_with_values():
    log = "./main.tex:12: Undefined control sequence.\n"
    wire = keyed(pdfdiff.explain(1, log, "Wulver", False), "backend.latex.versionPdf.versionFailedAt", file="main.tex",
                 line=12, error="Undefined control sequence.")
    assert wire["en"] == "That version did not compile. First error: main.tex line 12, Undefined control sequence."
    keyed(pdfdiff.explain(pdfdiff.NO_LATEXDIFF, "", "Wulver", True), "backend.latex.versionPdf.noLatexdiff",
          cluster="Wulver")


def test_github_turning_down_the_sign_in_is_one_text_inside_another():
    why = github.message("no-access", "example/paper", "octocat-example", "Permission denied")
    keyed(why, "backend.latex.github.noAccessSaid", account="octocat-example", repo="example/paper")
    around = t("backend.latex.sync.nothingPushedSaidBack", error=why)
    wire = keyed(around, "backend.latex.sync.nothingPushedSaidBack")
    assert wire["v"]["error"]["$t"] == "backend.latex.github.noAccessSaid"  # the inner one keeps its key too
    assert str(around).startswith("Nothing was pushed: gh is signed in") and str(around).endswith(
        "Your changes are back.")
    assert keyed(github.message("missing", ""), "backend.latex.github.missing").get("v")["repo"]["$t"] == \
        "backend.latex.github.thisRepository"


def test_an_agent_that_skipped_a_note_says_so_by_key():
    got = assist.parse_check("not JSON", [{"id": "a1", "text": "Fix the constant in Lemma 2"}])
    keyed(got[0]["reason"], "backend.latex.assist.didNotSay")


def _done(h, seconds=30) -> dict:
    end = time.time() + seconds
    while time.time() < end:
        for name, data in list(h.events):
            if name == "latex-git" and data["done"]:
                return data
        time.sleep(0.01)
    raise AssertionError(f"no end in {h.events}")


def test_a_git_jobs_steps_and_end_keep_their_keys(h):
    def work(step):
        step(t("backend.latex.sync.getLatest"))
        raise GitError(t("backend.latex.sync.couldNotReach", remote="origin", error=t("backend.latex.sync.noAnswer")))
    jobs.run("pull", "wulver", "/home/jdoe/paper", work)
    end = _done(h)
    assert end["steps"][0]["key"] == "backend.latex.sync.getLatest"  # the app knows the step by it, in any language
    keyed(end["steps"][0]["label"], "backend.latex.sync.getLatest")
    wire = keyed(end["error"], "backend.latex.sync.couldNotReach", remote="origin")
    assert wire["en"] == "Could not reach origin: no answer"


def test_a_second_git_job_waits_with_a_key(monkeypatch):
    monkeypatch.setitem(jobs._busy, ("wulver", "/home/jdoe/paper"), "pull")
    with pytest.raises(RuntimeError) as e:
        jobs.run("push", "wulver", "/home/jdoe/paper", lambda step: {})
    keyed(text.message(e.value), "backend.latex.jobs.waitUpdate")
    assert str(e.value) == "Wait for the update to finish"


def test_a_folder_inside_a_paper_waits_for_the_papers_job(monkeypatch):
    monkeypatch.setattr(jobs, "_tops", {})
    monkeypatch.setattr(jobs, "hub", lambda: SimpleNamespace(connected=lambda cluster: SimpleNamespace(ssh=None)))
    monkeypatch.setattr(jobs, "where", lambda ssh, folder: ("/home/jdoe/paper", "/home/jdoe/paper/.git"))
    with jobs.alone("pull", "wulver", "/home/jdoe/paper/figures/"):
        with pytest.raises(RuntimeError, match="Wait for the update to finish"):
            jobs.run("push", "wulver", "/home/jdoe/paper", lambda step: {})
    assert not jobs._busy


def test_read_aloud_says_its_trouble_by_key(h, monkeypatch):
    monkeypatch.setattr(readaloud, "online", lambda host: True)
    got = readaloud.lookup("42")  # not a word: the dictionary isn't asked
    keyed(got["error"], "backend.readAloud.notAWord", word="42")
    monkeypatch.setattr(readaloud, "online", lambda host: False)
    said, offline = readaloud._trouble(RuntimeError("Cannot connect to host"))
    assert offline
    keyed(said, "backend.readAloud.offline")
    with pytest.raises(ValueError) as e:
        readaloud.audio("0123456789abcdef")
    keyed(text.message(e.value), "backend.readAloud.recordingGone")
    monkeypatch.setattr(env.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError) as e:
        env._system_python()
    keyed(text.message(e.value), "backend.readAloud.needsPython")


def test_every_text_here_is_in_the_words_file_with_no_dashes():
    words = json.loads(text.FILE.read_text(encoding="utf-8"))["backend"]
    mine = json.dumps({k: words[k] for k in ("latex", "readAloud")}, ensure_ascii=False)
    assert "—" not in mine and "–" not in mine
    for key in ("backend.latex.sync.nothingPushedSaid", "backend.latex.sync.nothingPushedBack",
                "backend.latex.sync.nothingPushed", "backend.latex.assist.aboutSelectedLines",
                "backend.latex.jobs.waitSwitch", "backend.latex.jobs.waitPush", "backend.latex.jobs.waitFor",
                "backend.latex.versionPdf.diffFailed", "backend.latex.versionPdf.diffFailedAt"):
        assert text.lookup(key), key  # keys picked at run time, which the scan of literal t("...") can't see
