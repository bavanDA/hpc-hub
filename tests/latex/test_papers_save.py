"""Editing a paper never loses what someone else wrote, the file's letters or its line ends."""

import hashlib
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import projects as projects_api
from hpc_hub.api.methods.latex import files
from hpc_hub.files.remote_fs import FsError
from hpc_hub.latex import saved
from hpc_hub.latex.git import GitError
from hpc_hub.latex.sync import push
from hpc_hub.projects import templates
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster
SPOT = b"<<<<<<< a\r\n%s\r\n||||||| b\r\nold\r\n=======\r\n%s\r\n>>>>>>> c\r\n"


@pytest.fixture
def h(monkeypatch):
    session = SimpleNamespace(cfg=SimpleNamespace(id="wulver", name="Wulver"), ssh=LocalShell(), connected=True)
    fake = SimpleNamespace(connected=lambda c: session, session=lambda c: session)
    monkeypatch.setattr(hub_module, "_hub", fake)
    monkeypatch.setattr(files.saved, "auto", lambda *a: None)
    return fake


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_a_save_over_a_file_someone_else_changed_is_refused(h, tmp_path):
    f = tmp_path / "main.tex"
    f.write_text("one\n")
    o = files.read("wulver", str(f))
    f.write_text("one\nthe co-author's paragraph\n")
    r = files.write("wulver", str(f), "one, edited\n", o["sha"], o["eol"])
    assert r["conflict"] and not r["saved"] and r["sha"] == sha(f.read_bytes())
    assert f.read_text() == "one\nthe co-author's paragraph\n"
    # you saw it and chose yours: that names the version you write over, so a third one is refused again
    f.write_text("a third version\n")
    assert files.write("wulver", str(f), "mine\n", r["sha"])["conflict"]
    r = files.write("wulver", str(f), "mine\n", sha(b"a third version\n"))
    assert r["saved"] and f.read_text() == "mine\n" and r["sha"] == sha(b"mine\n")
    assert files.write("wulver", str(f), "mine again\n", r["sha"])["saved"]  # the next save goes on from this one


def test_a_save_needs_the_version_it_started_from(h, tmp_path):
    f = tmp_path / "main.tex"
    f.write_text("one\n")
    with pytest.raises(ValueError, match="this page is older than HPC Hub"):  # a page still open from before an update
        files.write("wulver", str(f), "two\n")
    assert files.write("wulver", str(f), "two\n", "")["conflict"]
    assert f.read_text() == "one\n"


def test_a_file_that_was_deleted_is_not_made_again_without_a_question(h, tmp_path):
    f = tmp_path / "main.tex"
    f.write_text("one\n")
    o = files.read("wulver", str(f))
    f.unlink()
    r = files.write("wulver", str(f), "two\n", o["sha"])
    assert r["conflict"] and r["sha"] == "" and not f.exists()


def test_a_latin1_file_opens_read_only_with_its_letters(h, tmp_path):
    f = tmp_path / "old.tex"
    f.write_bytes(b"caf\xe9 \x96 r\xe9sum\xe9\n")
    o = files.read("wulver", str(f))
    assert o["text"] == "café – résumé\n"
    assert not o["writable"] and "UTF-8" in o["readonly_reason"]
    assert f.read_bytes() == b"caf\xe9 \x96 r\xe9sum\xe9\n"


def test_a_file_without_write_permission_opens_read_only(h, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can write anything")
    f = tmp_path / "main.tex"
    f.write_text("one\n")
    f.chmod(0o444)
    assert files.read("wulver", str(f))["readonly_reason"]


def test_a_windows_file_keeps_its_line_ends(h, tmp_path):
    f = tmp_path / "main.tex"
    f.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    o = files.read("wulver", str(f))
    assert o["text"] == "one\ntwo\nthree\n"
    assert files.write("wulver", str(f), "one\n2\nthree\n", o["sha"], o["eol"])["saved"]
    assert f.read_bytes() == b"one\r\n2\r\nthree\r\n"


def test_a_file_bigger_than_the_limit_is_refused_not_cut(h, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "EDIT_LIMIT", 10)
    f = tmp_path / "refs.bib"
    f.write_text("0123456789\nabc\n")
    with pytest.raises(FsError):
        files.read("wulver", str(f))


def test_putting_back_a_line_keeps_the_files_other_bytes(tmp_path):
    f = tmp_path / "old.tex"
    f.write_bytes(b"caf\xe9\r\ntwo\r\nthree\r\n")
    saved.put_back(LocalShell(), str(f), 2, ["two"], ["2", "and"])
    assert f.read_bytes() == b"caf\xe9\r\n2\r\nand\r\nthree\r\n"
    with pytest.raises(GitError):  # the shown line has a stand-in for the letter: writing it would lose the letter
        saved.put_back(LocalShell(), str(f), 2, ["2"], ["caf\ufffd"])
    assert f.read_bytes() == b"caf\xe9\r\n2\r\nand\r\nthree\r\n"


def test_a_file_with_the_replacement_sign_of_its_own_can_be_put_back(tmp_path):
    f = tmp_path / "signs.tex"
    f.write_bytes("U+FFFD is \ufffd\ntwo\n".encode())
    saved.put_back(LocalShell(), str(f), 1, ["U+FFFD is \ufffd"], ["The sign \ufffd"])
    assert f.read_bytes() == "The sign \ufffd\ntwo\n".encode()


class Meanwhile(LocalShell):
    """Someone else saves the file after it was read and before it is written: once, or every time."""

    def __init__(self, f, *texts: bytes):
        self.f, self.texts = f, list(texts)

    def node_argv(self, command, tty=False):
        if self.texts:
            self.f.write_bytes(self.texts.pop(0))
        return super().node_argv(command)


def test_putting_back_a_line_keeps_what_was_saved_meanwhile(tmp_path):
    f = tmp_path / "main.tex"
    f.write_bytes(b"one\ntwo\nthree\n")
    saved.put_back(Meanwhile(f, b"one\ntwo\nthree\na co-author's line\n"), str(f), 2, ["two"], ["2"])
    assert f.read_bytes() == b"one\n2\nthree\na co-author's line\n"


def test_a_line_changed_meanwhile_is_not_put_back(tmp_path):
    f = tmp_path / "main.tex"
    f.write_bytes(b"one\ntwo\n")
    with pytest.raises(GitError, match="changed there since"):
        saved.put_back(Meanwhile(f, b"one\na co-author's two\n"), str(f), 2, ["two"], ["2"])
    assert f.read_bytes() == b"one\na co-author's two\n"


@pytest.mark.parametrize("expect, lines", [([], ["gone"]), ([""], ["gone"])])
def test_a_place_that_moved_meanwhile_is_not_taken_for_the_same(tmp_path, expect, lines):
    f = tmp_path / "main.tex"
    f.write_bytes(b"intro\n\n\nresult\n")
    moved = b"title\nintro\n\n\nresult\n"
    with pytest.raises(GitError, match="changed there since"):
        saved.put_back(Meanwhile(f, moved), str(f), 3, expect, lines)
    assert f.read_bytes() == moved


def test_putting_back_a_line_in_a_file_that_keeps_changing_ends(tmp_path):
    f = tmp_path / "main.tex"
    f.write_bytes(b"one\ntwo\n")
    texts = [b"one\ntwo\n%d\n" % n for n in range(50)]
    with pytest.raises(GitError, match="keeps changing"):
        saved.put_back(Meanwhile(f, *texts), str(f), 2, ["two"], ["2"])
    assert f.read_bytes() in texts


def back(root):
    """A sync that brought your changes back, with spots to settle."""
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return {"root": str(root), "stage": "back", "marks": 7, "join": False, "whole": [], "written": []}


def test_settling_a_spot_keeps_what_was_saved_meanwhile(tmp_path, monkeypatch):
    f = tmp_path / "main.tex"
    before = b"start\r\n" + SPOT % (b"theirs", b"mine") + b"end\r\n"
    f.write_bytes(before)
    monkeypatch.setattr(push, "load", lambda *a, st=back(tmp_path): st)
    monkeypatch.setattr(push, "status", lambda *a: {})
    monkeypatch.setattr(push.aside, "look", lambda *a: ("ours", ""))
    push.settle(Meanwhile(f, before + b"a co-author's line\r\n"), str(tmp_path), "main.tex", [{"take": "mine"}])
    assert f.read_bytes() == b"start\r\nmine\r\nend\r\na co-author's line\r\n"
    other = SPOT % (b"another spot", b"of theirs")
    f.write_bytes(before)
    with pytest.raises(GitError, match="changed there since"):  # what was picked was for the spot before
        push.settle(Meanwhile(f, other), str(tmp_path), "main.tex", [{"take": "mine"}])
    assert f.read_bytes() == other


@pytest.mark.parametrize("pick, want", [({"take": "mine"}, b"m\xefn\r\n"), ({"take": "theirs"}, b"th\xe9irs\r\n"),
                                        ({"take": "edit", "text": "a\nb"}, b"a\r\nb\r\n")])
def test_settling_a_spot_keeps_the_files_other_bytes(tmp_path, monkeypatch, pick, want):
    f = tmp_path / "old.tex"
    before = b"caf\xe9\r\n" + SPOT % (b"th\xe9irs", b"m\xefn") + b"end\r\n"
    f.write_bytes(before)
    monkeypatch.setattr(push, "load", lambda *a, st=back(tmp_path): st)
    monkeypatch.setattr(push, "status", lambda *a: None)
    monkeypatch.setattr(push.aside, "look", lambda *a: ("ours", ""))
    with pytest.raises(GitError):
        push.settle(LocalShell(), str(tmp_path), "old.tex", [{"take": "edit", "text": "m\ufffdn"}])
    assert f.read_bytes() == before
    push.settle(LocalShell(), str(tmp_path), "old.tex", [pick])
    assert f.read_bytes() == b"caf\xe9\r\n" + want + b"end\r\n"


TITLES = {"R&D plan": r"R\&D plan", "my_notes": r"my\_notes", "100% done": r"100\% done", "C# paper": r"C\# paper",
          "a{b}c $5": r"a\{b\}c \$5", "x^2 ~ y": r"x\textasciicircum{}2 \textasciitilde{} y",
          r"C:\new": r"C:\textbackslash{}new", "a<b>c|d": r"a\textless{}b\textgreater{}c\textbar{}d",
          "two\n\nlines": "two lines", "Étude": "Étude"}


@pytest.mark.parametrize("name", TITLES)
def test_a_paper_with_any_name_compiles(tmp_path, name):
    folder = tmp_path / "paper"
    subprocess.run(["bash", "-c", templates.create_command(str(folder), "LaTeX paper", name, False)], check=True)
    assert f"\\title{{{TITLES[name]}}}\n" in (folder / "main.tex").read_text()
    if shutil.which("pdflatex"):
        r = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "main.tex"], cwd=folder,
                           capture_output=True)
        assert r.returncode == 0, r.stdout[-800:]


@pytest.mark.parametrize("name, folder", [("R&D plan", "R-D-plan"), ("my_notes", "my_notes"), ("..", "project"),
                                          (".hidden", "hidden"), ("../../up", "up"), ("-rf x", "rf-x"),
                                          ("100% done", "100-done"), ("v1.2", "v1.2"), ("Étude", "Étude")])
def test_a_projects_folder_name_is_safe(name, folder):
    assert projects_api.slug(name) == folder


OLDER = b"intro\n\nmethod\nresult\nend\n"


@pytest.mark.parametrize("line, expect, before, after", [
    (4, [], ["intro", "", "method"], ["result", "end"]), (4, [], ["method"], None), (2, [""], ["intro"], ["method"]),
    (1, [], [], ["intro"]), (6, [], ["end"], [])])
def test_a_page_older_than_the_file_puts_nothing_back_elsewhere(tmp_path, line, expect, before, after):
    f = tmp_path / "main.tex"
    f.write_bytes(OLDER)
    saved.put_back(LocalShell(), str(f), line, expect, ["back"], before, after)
    want = OLDER.split(b"\n")
    want[line - 1:line - 1 + len(expect)] = [b"back"]
    assert f.read_bytes() == b"\n".join(want)
    f.write_bytes(b"title\n\n" + OLDER)  # a co-author's, after the page was loaded
    with pytest.raises(GitError, match="changed there since"):
        saved.put_back(LocalShell(), str(f), line, expect, ["back"], before, after)
    assert f.read_bytes() == b"title\n\n" + OLDER


def test_lines_around_the_place_are_compared_as_the_page_shows_them(tmp_path):
    f = tmp_path / "old.tex"
    f.write_bytes(b"caf\xe9\r\ntwo\r\nna\xefve\r\n")
    saved.put_back(LocalShell(), str(f), 2, ["two\r"], ["2"], ["caf\ufffd\r"], ["na\ufffdve\r"])
    assert f.read_bytes() == b"caf\xe9\r\n2\r\nna\xefve\r\n"
