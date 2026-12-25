"""What you leave out of a copy with Globus stays behind, at its place only. The stand-in for Globus lists folders and
carries out a transfer by its documented rules (docs.globus.org/api/transfer: task_submit, file_operations): a filter
rule goes by an item's name at any depth, never for what is asked for itself; a link asked for itself is followed, one
met inside a folder is left out."""

import fnmatch
import os
import shutil
import time
import urllib.parse
from pathlib import Path

import pytest

from hpc_hub.core.text import t
from hpc_hub.files import transfer
from hpc_hub.globus import api as globus
from tests.helpers import LocalShell, names_on, on_linux_cluster


class Service:
    def __init__(self):
        self.sent: list[dict] = []
        self.rename: dict[str, str] = {}  # names Globus spells in another way than the disk

    def http(self, method, url, token="", body=None, form=None):
        u = urllib.parse.urlparse(url)
        if u.path.endswith("/submission_id"):
            return {"value": "sub1"}
        if u.path.endswith("/ls"):
            return self.listing(urllib.parse.parse_qs(u.query)["path"][0])
        assert method == "POST" and u.path.endswith("/transfer"), url
        assert len(body.get("filter_rules") or []) <= 20
        self.sent.append(body)
        for item in body["DATA"]:
            self.carry(Path(item["source_path"]), Path(item["destination_path"]), item["recursive"],
                       body.get("filter_rules") or [])
        return {"task_id": "task1"}

    def listing(self, path: str) -> dict:
        data = []
        for p in Path(path).iterdir():
            kind = "dir" if p.is_dir() else "file" if p.is_file() else "pipe" if p.is_fifo() else "invalid_symlink"
            data.append({"DATA_TYPE": "file", "name": self.rename.get(p.name, p.name), "type": kind,
                         "link_target": os.readlink(p) if p.is_symlink() else None})
        return {"DATA_TYPE": "file_list", "path": path, "DATA": data}

    def carry(self, src: Path, dst: Path, recursive: bool, rules: list[dict]) -> None:
        assert src.is_dir() == recursive, f"{src} is of the other kind"
        if not recursive:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)
            return
        dst.mkdir(parents=True, exist_ok=True)
        for p in src.iterdir():
            kind = "dir" if p.is_dir() else "file"
            rule = next((r for r in rules if r.get("type") in (None, kind) and fnmatch.fnmatchcase(p.name, r["name"])),
                        None)
            if not p.is_symlink() and (rule is None or rule["method"] == "include"):
                self.carry(p, dst / p.name, p.is_dir(), rules)


@pytest.fixture
def service(monkeypatch):
    s = Service()
    monkeypatch.setattr(globus, "_http", s.http)
    monkeypatch.setattr(globus.credentials, "load", lambda *k: None)
    return s


def client() -> globus.Globus:
    g = globus.Globus("cid")
    g.tokens = {"access_token": "a1", "expires_at": 1e12}
    return g


def tree(root: Path, *names: str) -> Path:
    for name in names:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith("/"):
            p.mkdir()
        else:
            p.write_text(name, encoding="utf-8")
    return root


def copied(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if not p.is_dir()} if root.exists() else set()


def send(tmp_path: Path, skip: list[str], end: str = "") -> set[str]:
    there = tmp_path / "there"
    assert client().submit("a", f"{tmp_path / 'proj'}{end}", "b", f"{there}{end}", "x", True, sync_level=2,
                           skip=skip) == "task1"
    return copied(there)


@pytest.mark.parametrize("end", ["", "/"])
def test_a_file_left_out_stays_behind(service, tmp_path, end):
    tree(tmp_path / "proj", "keys.env", "run.py", "data/big.bin")
    assert send(tmp_path, ["keys.env"], end) == {"run.py", "data/big.bin"}


def test_a_folder_left_out_stays_behind(service, tmp_path):
    tree(tmp_path / "proj", ".git/config", "run.py", "data/a/big.bin")
    assert send(tmp_path, ["data", ".git"]) == {"run.py"}


def test_the_same_name_deeper_down_is_copied(service, tmp_path):
    tree(tmp_path / "proj", "data/big.bin", "notes.txt", "code/data/table.csv", "code/notes.txt")
    assert send(tmp_path, ["data", "notes.txt"]) == {"code/data/table.csv", "code/notes.txt"}


@pytest.mark.parametrize("name", ["a*", "a?", "a[1]", "[!a]", "[", "a\\*", "a\\", "a b", "Ä", "-a", "#a", "a\nb"])
def test_a_name_is_never_taken_for_a_pattern(service, tmp_path, name):
    held = names_on(tmp_path / "names", [name, "a", "a1", "ab", "b", "x", "A1"])
    if name not in held:
        pytest.skip("this disk has no such name")
    others = {*held} - {name}
    tree(tmp_path / "proj", name, *others)
    assert send(tmp_path, [name]) == others


def test_small_and_capital_letters_are_different_names(service, tmp_path):
    if len(names_on(tmp_path / "names", ["Data", "data"])) < 2:
        pytest.skip("this disk takes them for the same")
    tree(tmp_path / "proj", "Data/x", "data/y")
    assert send(tmp_path, ["Data"]) == {"data/y"}


def test_more_than_twenty_can_be_left_out(service, tmp_path):
    tree(tmp_path / "proj", *(f"f{i}" for i in range(30)))
    assert send(tmp_path, [f"f{i}" for i in range(29)]) == {"f29"}


@on_linux_cluster
def test_links_and_pipes_are_not_followed_as_in_a_whole_folder(service, tmp_path):
    outside = tree(tmp_path / "outside", "private.txt")
    proj = tree(tmp_path / "proj", "run.py", "data/x")
    (proj / "link").symlink_to(outside)
    (proj / "file-link").symlink_to(outside / "private.txt")
    (proj / "broken").symlink_to("nowhere")
    os.mkfifo(proj / "pipe")
    assert send(tmp_path, ["data"]) == {"run.py"}


@on_linux_cluster
@pytest.mark.gnu
def test_each_row_of_the_dialog_unticked_stays_behind(service, tmp_path):
    """From the list the dialog shows to what Globus is asked for."""
    names = names_on(tmp_path / "names", [
        "new\nline", "new", "a\rb", "a\fb", "a\u0085b", "a\u2028b", "a\x1cb", "tab\tin", " two  spaces ",
        "end\n", ".hidden", "..two", "a*", "a[1]", "-n", "caf\u00e9", "cafe\u0301", "Data", "data"])
    proj = tree(tmp_path / "proj", *names, "code/new\nline")
    rows = [name for name, _ in transfer.subfolder_sizes(LocalShell(), str(proj))]
    assert sorted(rows) == sorted([*names, "code"])
    for row in rows:
        there = tmp_path / "there"
        client().submit("a", str(proj), "b", str(there), "x", True, skip=[row])
        assert copied(there) == {*names, "code/new\nline"} - {row, f"{row}/new\nline"}, repr(row)
        shutil.rmtree(there)


@pytest.mark.parametrize(("name", "listed"), [
    ("caf\u00e9.txt", "cafe\u0301.txt"), ("caf\ufffd.txt", "\ufffdcaf\u00e9.txt"), ("bad\udce9", "\ufffdbad\u00e9"),
    ("new", "new\nline"), (".git", "odd")])
def test_a_name_that_globus_does_not_list_stops_the_copy_before_it_starts(service, tmp_path, name, listed):
    """It may be gone, or there in another spelling: then it would go along."""
    tree(tmp_path / "proj", "odd", "run.py")
    service.rename = {"odd": listed}
    with pytest.raises(globus.GlobusError) as e:
        send(tmp_path, ["run.py", name])
    said = (t("backend.globus.cantLeaveOut", name="bad\ufffd") if name == "bad\udce9" else
            t("backend.globus.notInList", name=name))
    assert str(e.value) == said and str(e.value).encode() and not service.sent


@pytest.mark.parametrize("odd", ["..", ".", "", "../x", "/etc"])
def test_a_list_with_a_name_that_is_a_path_is_not_followed(service, tmp_path, odd):
    tree(tmp_path / "proj", "a", "odd")
    service.rename = {"odd": odd}
    with pytest.raises(globus.GlobusError):
        send(tmp_path, ["a"])
    assert not service.sent


@on_linux_cluster
def test_the_links_and_pipes_that_stay_behind_are_known(service, tmp_path):
    proj = tree(tmp_path / "proj", "run.py", "code/x", "gone")
    for name, to in (("latest", "code"), ("broken", "nowhere"), ("out", "run.py")):
        (proj / name).symlink_to(to)
    os.mkfifo(proj / "pipe")
    assert client().not_copied("a", str(proj), ["out", "run.py"]) == (["broken", "latest"], ["pipe"])
    assert client().not_copied("a", str(proj / "code")) == ([], [])


def test_a_part_of_the_list_is_not_taken_for_all_of_it(service, tmp_path, monkeypatch):
    tree(tmp_path / "proj", "a", "b", "c")
    whole = service.listing
    monkeypatch.setattr(service, "listing", lambda path: {**whole(path), "total": 4})
    with pytest.raises(globus.GlobusError, match="nothing was copied"):
        send(tmp_path, ["a"])
    assert not service.sent
    with pytest.raises(globus.GlobusError) as e:  # the look after a copy
        client().not_copied("a", str(tmp_path / "proj"))
    assert "copied" not in str(e.value)
    monkeypatch.setattr(service, "listing", lambda path: {**whole(path), "total": 3})
    assert send(tmp_path, ["a"]) == {"b", "c"}


def test_thousands_left_out_of_a_long_list_take_no_time(monkeypatch):
    found = [{"name": f"f{i}", "type": "file"} for i in range(99_999)]
    monkeypatch.setattr(globus, "_http", lambda *a, **k: {"DATA": found})
    start = time.monotonic()
    assert len(client()._rest("a", "/x", [f"f{i}" for i in range(0, 99_999, 10)])) == 89_999
    assert time.monotonic() - start < 5  # 0.1 seconds here; name by name it took over 15


@pytest.mark.parametrize("name", ["code/keys.env", "", ".", ".."])
def test_what_is_no_name_in_the_folder_stops_the_copy_before_it_starts(service, tmp_path, name):
    tree(tmp_path / "proj", "code/keys.env", "run.py")
    with pytest.raises(globus.GlobusError):
        send(tmp_path, [name])
    assert not service.sent


def test_with_everything_left_out_nothing_is_sent(service, tmp_path):
    tree(tmp_path / "proj", "a", "b/c")
    with pytest.raises(globus.GlobusError) as e:
        send(tmp_path, ["a", "b"])
    assert str(e.value) == t("backend.globus.nothingLeft") and not service.sent


@pytest.mark.parametrize("answer", [{}, {"DATA": None}, {"DATA": [{"type": "file"}]}, {"DATA": ["a"]}])
def test_a_folder_that_was_not_listed_is_not_copied(service, tmp_path, monkeypatch, answer):
    tree(tmp_path / "proj", "a", "b")
    monkeypatch.setattr(service, "listing", lambda path: answer)
    with pytest.raises(globus.GlobusError):
        send(tmp_path, ["a"])
    assert not service.sent


def test_nothing_left_out_sends_the_folder_whole(service, tmp_path):
    tree(tmp_path / "proj", "a", "b/c")
    assert send(tmp_path, []) == {"a", "b/c"}
    assert len(service.sent[0]["DATA"]) == 1


def test_a_single_file_is_sent_as_it_is(service, tmp_path):
    tree(tmp_path / "proj", "a")
    client().submit("a", str(tmp_path / "proj" / "a"), "b", str(tmp_path / "there" / "a"), "x", False, skip=["z"])
    assert copied(tmp_path / "there") == {"a"}
