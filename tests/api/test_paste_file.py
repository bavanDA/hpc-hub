"""A file pasted into an agent's chat (2026-12-11, the owner: "I can't copy paste pdf into the chat"): it lands in
tmp/pasted of the chat's folder, and the message gets its path."""
import base64
import os
import stat
import subprocess
import sys

import pytest

from hpc_hub.api.methods import terminals
from hpc_hub.files import remote_fs
from tests.helpers import LocalShell

PDF = b"%PDF-1.7\n" + bytes(range(256)) * 20
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the local bash stands in for the cluster")


SAID = []


class Hub:
    def connected(self, cluster):
        return type("S", (), {"ssh": LocalShell()})()

    def emit(self, name, data):
        SAID.append((name, data))


@pytest.fixture
def chat(monkeypatch, tmp_path):
    home, folder = tmp_path / "home", tmp_path / "work" / "graphs"
    home.mkdir()
    folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(terminals, "hub", Hub)
    SAID.clear()
    return folder


def b64(data=PDF):
    return base64.b64encode(data).decode()


def test_a_copied_file_lands_in_tmp_of_the_chats_folder(chat, tmp_path):
    here = tmp_path / "paper.pdf"
    here.write_bytes(PDF)
    path = terminals.paste_file("wulver", str(chat), path=str(here))
    assert path == f"{chat}/tmp/pasted/paper.pdf"
    saved = chat / "tmp" / "pasted" / "paper.pdf"
    assert saved.read_bytes() == PDF and stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert [p.name for p in saved.parent.iterdir() if p.name.startswith(".part")] == []


def test_the_files_bytes_alone_work_too(chat):
    """A browser, a phone or Windows' web view gives the file itself, not where it is."""
    path = terminals.paste_file("wulver", str(chat), name="table 1.csv", data=b64(b"a,b\n"))
    assert path == f"{chat}/tmp/pasted/table_1.csv" and open(path).read() == "a,b\n"


def test_nothing_is_ever_written_over(chat):
    first = terminals.paste_file("wulver", str(chat), name="paper.pdf", data=b64(b"one"))
    second = terminals.paste_file("wulver", str(chat), name="paper.pdf", data=b64(b"two"))
    third = terminals.paste_file("wulver", str(chat), name="paper.pdf", data=b64(b"three"))
    assert [os.path.basename(p) for p in (first, second, third)] == ["paper.pdf", "paper-2.pdf", "paper-3.pdf"]
    assert [open(p).read() for p in (first, second, third)] == ["one", "two", "three"]


def test_git_leaves_the_pasted_files_alone(chat):
    subprocess.run(["git", "init", "-q", str(chat)], check=True)
    (chat / "tmp").mkdir()
    (chat / "tmp" / "mine.txt").write_text("my own")
    terminals.paste_file("wulver", str(chat), name="paper.pdf", data=b64())
    said = subprocess.run(["git", "-C", str(chat), "status", "--porcelain", "-uall"], capture_output=True, text=True)
    assert said.stdout == "?? tmp/mine.txt\n"


@pytest.mark.parametrize("folder", ["", "/nowhere/at/all"])
def test_no_folder_known_goes_to_the_home_folder(chat, tmp_path, folder):
    path = terminals.paste_file("wulver", folder, name="paper.pdf", data=b64())
    kept = tmp_path / "home" / ".hpc-hub" / "pasted"
    assert path == f"{kept}/paper.pdf" and stat.S_IMODE(kept.stat().st_mode) == 0o700


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root writes anywhere")
def test_a_folder_you_cant_write_in_goes_to_the_home_folder(chat, tmp_path):
    chat.chmod(0o500)
    try:
        path = terminals.paste_file("wulver", str(chat), name="paper.pdf", data=b64())
    finally:
        chat.chmod(0o700)
    assert path == f"{tmp_path}/home/.hpc-hub/pasted/paper.pdf"


@pytest.mark.parametrize("name,kept", [
    ("Parallel Batch (20).pdf", "Parallel_Batch_20.pdf"), ("a'; rm -rf $HOME #.pdf", "a_rm_-rf_HOME.pdf"),
    ("../../.bashrc", "bashrc"), ("C:\\Users\\jdoe\\notes.txt", "notes.txt"), ("results.tar.gz", "results.tar.gz"),
    ("Makefile", "Makefile"), ("مقاله.pdf", "مقاله.pdf"), ("???", "file"), ("", "file"), ("-rf", "rf"),
])
def test_the_kept_name_is_one_plain_word(name, kept):
    assert terminals.pasted_name(name) == kept


def test_a_very_long_name_still_fits(chat):
    path = terminals.paste_file("wulver", str(chat), name="م" * 300 + ".pdf", data=b64())
    assert path.endswith(".pdf") and len(os.path.basename(path).encode()) < 255 and open(path, "rb").read() == PDF


def test_folders_and_files_too_big_are_refused_with_a_way_on(chat, tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    with pytest.raises(ValueError, match="data is a folder.*Files page"):
        terminals.paste_file("wulver", str(chat), path=str(tmp_path / "data"))
    big = tmp_path / "big.pdf"
    big.write_bytes(PDF)
    monkeypatch.setattr(terminals, "PASTE_FILE_MAX", 10)
    monkeypatch.setattr(terminals, "PASTE_MAX", 10)
    with pytest.raises(ValueError, match="big.pdf is too big"):
        terminals.paste_file("wulver", str(chat), path=str(big))
    with pytest.raises(ValueError, match="big.pdf is too big"):
        terminals.paste_file("wulver", str(chat), name="big.pdf", data=b64())
    with pytest.raises(ValueError, match="could not be read"):
        terminals.paste_file("wulver", str(chat), name="x.pdf", data="not base64!")
    assert not (chat / "tmp").exists()


def test_a_failed_write_says_why(chat, monkeypatch):
    monkeypatch.setattr(terminals, "PASTE_FILE_SH", "echo 'No space left on device' >&2; exit 1")
    with pytest.raises(remote_fs.FsError, match="No space left"):
        terminals.paste_file("wulver", str(chat), name="x.pdf", data=b64())


def test_the_percentage_goes_up_and_names_its_file(chat, tmp_path):
    """2026-12-11 owner: "show uploading percent"."""
    here = tmp_path / "big.pdf"
    here.write_bytes(PDF * 400)
    terminals.paste_file("wulver", str(chat), path=str(here), id="tab1:3")
    assert {name for name, _ in SAID} == {"paste-progress"} and {d["id"] for _, d in SAID} == {"tab1:3"}
    percents = [d["percent"] for _, d in SAID]
    assert percents == sorted(set(percents)) and len(percents) > 5 and percents[-1] == 99  # not saved there yet
    assert (chat / "tmp" / "pasted" / "big.pdf").read_bytes() == PDF * 400
    SAID.clear()
    terminals.paste_file("wulver", str(chat), name="x.pdf", data=b64(), id="tab1:4")
    assert SAID[-1] == ("paste-progress", {"id": "tab1:4", "percent": 99})
    SAID.clear()
    terminals.paste_file("wulver", str(chat), path=str(here))  # nobody asked
    assert SAID == []


def test_an_empty_file(chat, tmp_path):
    (tmp_path / "empty.txt").touch()
    path = terminals.paste_file("wulver", str(chat), path=str(tmp_path / "empty.txt"), id="a")
    assert open(path).read() == ""


def test_a_cluster_that_stops_listening_says_its_own_reason(chat, tmp_path, monkeypatch):
    big = tmp_path / "big.pdf"
    big.write_bytes(PDF * 400)
    monkeypatch.setattr(terminals, "PASTE_FILE_SH", "echo 'Disk quota exceeded' >&2; exit 1")
    with pytest.raises(remote_fs.FsError, match="Disk quota exceeded"):
        terminals.paste_file("wulver", str(chat), path=str(big), id="a")


def test_a_dead_connection_ends(chat, monkeypatch):
    import io
    with pytest.raises(remote_fs.FsError):
        remote_fs.pipe_file(LocalShell(), "exec sleep 30", [], io.BytesIO(b"x" * 10_000_000), lambda n: None,
                            timeout=0.5)
