"""The check of what a backup copied, a step at a time: listfilter.py on made-up folders, without rsync."""

import json
import os
import sys

import pytest

from hpc_hub.backup import copy, listfilter

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the check runs on the cluster")
OLD = 1_700_000_000


def put(path, text="x", mtime=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (mtime, mtime))
    return path


class Backup:
    """scratch, project, home and the scan's folder; files: {path in scratch: "project" or "home"}."""

    def __init__(self, root, files):
        self.scratch, self.dest, self.home, self.out = (root / n for n in ("scratch", "project", "home", "out"))
        for d in (self.dest, self.home, self.out):
            d.mkdir()
        with open(self.out / "files.list0", "wb") as fh:
            for path in files:
                st = put(self.scratch / path).stat()
                fh.write(os.fsencode("\x1f".join(["code", str(st.st_size), "1", str(OLD), "f", path])) + b"\0")
        folders = {listfilter.folder_of(p): to for p, to in files.items()}
        (self.out / "rules.json").write_text(json.dumps({"hash": "h", "horizon": 14, "scope": "everything", "rules": [
            {"folder": f, "class": "code", "keep": True, "to": to} for f, to in folders.items()]}))
        for name in ("copy.err", "differ.out", "differ-home.out"):
            (self.out / name).write_text("")

    def make_lists(self, now=OLD + 10_000):
        listfilter.main(str(self.scratch), str(self.out), now, str(self.dest), str(self.home))
        return json.loads((self.out / "filter.json").read_text())

    def check(self):
        listfilter.check(str(self.scratch), str(self.out), str(self.dest), str(self.home))
        return [listfilter.read_names(self.out / n) for n in ("mismatch.list0", "mismatch-home.list0")]

    def result(self):
        listfilter.result(str(self.scratch), str(self.out), str(self.dest), str(self.home), "quick")
        return json.loads((self.out / "result.json").read_text())


def alike(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    return listfilter.same(str(src), str(dst), os.lstat(src), os.lstat(dst))


@pytest.mark.parametrize("text, mtime, fine", [
    ("x", OLD, True), ("xy", OLD, False), ("x", OLD - 5, False), ("mine", OLD + 5, True)])
def test_a_file_is_the_same_by_size_and_date_or_newer_in_project(tmp_path, text, mtime, fine):
    put(tmp_path / "src")
    put(tmp_path / "dst", text, mtime)
    assert alike(tmp_path) == fine


def test_a_link_is_the_same_by_where_it_points_and_never_a_file(tmp_path):
    (tmp_path / "src").symlink_to("a")
    (tmp_path / "dst").symlink_to("b")
    assert not alike(tmp_path)
    (tmp_path / "dst").unlink()
    (tmp_path / "dst").symlink_to("a")
    assert alike(tmp_path)
    (tmp_path / "dst").unlink()
    put(tmp_path / "dst", "newer than the link", OLD + 10**9)
    assert not alike(tmp_path)


def test_a_file_that_a_job_writes_is_not_checked(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.scratch / "d/b", "being written", OLD + 9_000)
    assert b.make_lists()["busy"] == ["d/b"]
    put(b.dest / "d/a")
    assert b.check() == [[], []] and b.result()["busy_count"] == 1


def test_what_goes_to_home_is_looked_for_in_home(tmp_path):
    b = Backup(tmp_path, {"code/a": "home", "code/b": "home", "d/c": "project"})
    b.make_lists()
    put(b.home / "code/a")
    put(b.dest / "code/b")  # the wrong place
    put(b.dest / "d/c")
    assert b.check() == [[], ["code/b"]]
    put(b.home / "code/b")
    assert (b.result()["mismatches"], b.result()["copied_files"]) == (0, 3)
    os.unlink(b.home / "code/b")
    assert b.result()["differ"] == ["code/b"]


def test_first_time_is_only_for_names_that_earlier_versions_passed_over(tmp_path):
    b = Backup(tmp_path, {"#a/x": "project", ";b/x": "project", "c/#x": "project", "d/x": "project"})
    notes = b.dest / listfilter.NOTES
    assert b.make_lists()["first_time"] == 0
    notes.write_text(f"## 2026-12-01 10:00 from {b.scratch}-of-another\n## 2026-12-01 10:00 from /other\n")
    assert b.make_lists()["first_time"] == 0
    notes.write_text(f"## 2026-12-01 10:00 from {b.scratch}\n")
    assert b.make_lists()["first_time"] == 2


def test_what_rsync_still_finds_counts_though_size_and_date_are_the_same(tmp_path):
    b = Backup(tmp_path, {"d/a": "project"})
    b.make_lists()
    put(b.dest / "d/a", "y")
    (b.out / "differ.out").write_text(">fc........ d/a\n")
    assert b.check() == [["d/a"], []]
    assert (b.result()["differ"], b.result()["copied_files"]) == (["d/a"], 0)
    (b.out / "differ.out").write_text("")
    assert (b.result()["differ"], b.result()["copied_files"]) == ([], 1)


def test_the_reason_is_the_files_own_or_its_folders(tmp_path):
    b = Backup(tmp_path, {"d/sub/a": "project", "d/sub/b": "project", "e/c": "project", "e/d": "project"})
    b.make_lists()
    b.check()
    (b.out / "copy.err").write_text(
        f'rsync: [receiver] mkstemp "{b.dest}/d/sub/.a.Xy12Zz" failed: Disk quota exceeded (122)\n'
        f'rsync: [generator] recv_generator: mkdir "{b.dest}/e" failed: Permission denied (13)\n')
    r = b.result()
    assert {f["path"]: f["why"] for f in r["failed"]} == {
        f"{b.scratch}/d/sub/a": "Disk quota exceeded (122)", f"{b.scratch}/e/c": "Permission denied (13)",
        f"{b.scratch}/e/d": "Permission denied (13)"}
    assert (r["differ"], r["failed_count"], r["differ_count"], r["mismatches"]) == (["d/sub/b"], 3, 1, 4)


def test_a_disk_that_does_not_answer_is_not_a_file_that_went(tmp_path, monkeypatch):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    real = os.lstat

    def lstat(path, *a, **k):
        if str(path) == f"{b.scratch}/d/a":
            raise OSError(116, "Stale file handle")
        return real(path, *a, **k)
    monkeypatch.setattr(listfilter.os, "lstat", lstat)
    f = b.make_lists()
    assert (f["unread"], f["gone_count"], f["files"]) == ([{"path": "d/a", "why": "Stale file handle (116)"}], 0, 2)
    put(b.dest / "d/b")
    assert b.check() == [["d/a"], []]
    assert b.result()["failed"] == [{"path": f"{b.scratch}/d/a", "why": "Stale file handle (116)"}]


def test_a_file_that_went_between_the_two_looks_is_gone_not_copied(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    b.make_lists()
    put(b.dest / "d/b")
    assert b.check() == [["d/a"], []]
    os.unlink(b.scratch / "d/a")
    r = b.result()
    assert (r["gone"], r["gone_count"], r["copied_files"], r["mismatches"]) == (["d/a"], 1, 1, 0)


def test_a_file_whose_folder_became_a_file_is_gone(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "e/b": "project"})
    (b.scratch / "d").rename(tmp_path / "d")
    put(b.scratch / "d")
    f = b.make_lists()
    assert (f["gone"], f["unread_count"]) == (["d/a"], 0)


def test_an_older_text_in_project_is_no_copy_of_a_file_that_went(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project", "d/c": "project"})
    b.make_lists()
    put(b.dest / "d/a", "x", OLD - 5)
    put(b.dest / "d/b")
    put(b.dest / "d/c")
    os.unlink(b.scratch / "d/a")
    os.unlink(b.scratch / "d/b")
    b.check()
    r = b.result()
    assert (r["gone"], r["copied_files"]) == (["d/a"], 2)


@pytest.mark.parametrize("step", ["make_lists", "check", "result"])
def test_each_step_stops_when_scratch_is_not_there(tmp_path, step):
    b = Backup(tmp_path, {"d/a": "project"})
    for name in ("make_lists", "check", "result"):
        if name == step:
            b.scratch.rename(tmp_path / "away")
            with pytest.raises(SystemExit):
                getattr(b, name)()
            assert "can not be opened now" in (b.out / "list.why").read_text()
            assert not (b.out / "result.json").exists()
            return
        getattr(b, name)()


def test_the_trial_run_stops_when_every_file_went(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    for name in "ab":
        os.unlink(b.scratch / "d" / name)
    with pytest.raises(SystemExit):
        b.make_lists()
    assert "None of the files" in (b.out / "list.why").read_text()


def test_a_result_without_counts_is_counted_by_its_lists():
    r = copy.parse_result(json.dumps({"copied_files": 3, "busy": ["a", "b"], "failed": [{"path": "c", "why": "w"}]}))
    assert (r.busy_count, r.failed_count, r.differ_count, r.gone, r.gone_count) == (2, 1, 0, [], 0)
    r = copy.parse_result(json.dumps({"busy": ["a"], "busy_count": 700, "of_a_later_version": 1}))
    assert (r.busy_count, len(r.busy)) == (700, 1)
