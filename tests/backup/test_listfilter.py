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

    def make_lists(self, now=OLD + 10_000, mode=""):
        listfilter.main(str(self.scratch), str(self.out), now, str(self.dest), str(self.home), mode)
        return json.loads((self.out / "filter.json").read_text())

    def check(self):
        listfilter.check(str(self.scratch), str(self.out), str(self.dest), str(self.home))
        return [listfilter.read_names(self.out / n) for n in ("mismatch.list0", "mismatch-home.list0")]

    def result(self):
        listfilter.result(str(self.scratch), str(self.out), str(self.dest), str(self.home), "quick")
        return json.loads((self.out / "result.json").read_text())

    def job(self):
        """A copy job in which rsync has nothing to do: its result, or why it stopped."""
        for name in ("result.json", "list.why"):
            (self.out / name).write_text("")
        try:
            self.make_lists(mode="copy")
            for name in ("differ.out", "differ-home.out"):  # the job empties them before its own check
                (self.out / name).write_text("")
            self.check()
            return self.result()
        except SystemExit:
            return (self.out / "list.why").read_text()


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


def went(b, *paths):
    for path in paths:
        os.unlink(b.scratch / path)


def test_a_follow_up_job_after_scratch_was_emptied_says_it_had_been_copied(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "h/b": "home"})
    put(b.dest / "d/a")
    put(b.home / "h/b", "newer in home", OLD + 5)
    went(b, "d/a", "h/b")
    f = b.make_lists(mode="copy")
    assert (f["files"], f["gone_count"]) == (0, 2)
    assert b.check() == [[], []]
    r = b.result()
    assert (r["scratch_empty"], r["copied_files"], r["by_date_count"], r["bytes"]) == (True, 2, 2, 2)
    assert (r["gone"], r["mismatches"]) == ([], 0)


@pytest.mark.parametrize("there", ["nothing", "older", "cut", "a folder", "a link", "in the wrong place"])
@pytest.mark.parametrize("step", ["make_lists", "check"])
def test_an_emptied_scratch_is_never_done_while_a_file_is_missing(tmp_path, there, step):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    if step == "check":
        b.make_lists(mode="copy")
    put(b.dest / "d/a")
    path = b.dest / "d/b"
    if there == "older":
        put(path, "x", OLD - 5)
    elif there == "cut":
        put(path, "")
    elif there == "a folder":
        path.mkdir()
    elif there == "a link":
        path.symlink_to("a")
    elif there == "in the wrong place":
        put(b.home / "d/b")
    went(b, "d/a", "d/b")
    with pytest.raises(SystemExit):
        getattr(b, step)(**({"mode": "copy"} if step == "make_lists" else {}))
    assert "Files that are not in project: 1." in (b.out / "list.why").read_text()


def test_a_scratch_that_was_emptied_during_the_second_copy_is_not_done(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    b.make_lists()
    put(b.dest / "d/a")
    b.check()
    went(b, "d/a", "d/b")
    with pytest.raises(SystemExit):
        b.result()
    assert "Files that are not in project: 1." in (b.out / "list.why").read_text()


def test_a_waiting_file_that_went_with_all_the_others_is_missing(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.scratch / "d/b", "being written", OLD + 9_000)
    b.make_lists()
    put(b.dest / "d/a")
    went(b, "d/a", "d/b")
    with pytest.raises(SystemExit):
        b.check()


def test_a_trial_run_of_an_emptied_scratch_says_that_all_is_in_project(tmp_path):
    b = Backup(tmp_path, {"d/a": "project"})
    put(b.dest / "d/a")
    went(b, "d/a")
    with pytest.raises(SystemExit):
        b.make_lists(mode="dry")
    assert "in project already" in (b.out / "list.why").read_text()


def test_files_compared_by_date_alone_are_counted(tmp_path):
    b = Backup(tmp_path, {f"d/{n}": "project" for n in "abcd"})
    b.make_lists()
    put(b.dest / "d/a")
    put(b.dest / "d/b", "my newer text", OLD + 5)
    put(b.dest / "d/c")
    went(b, "d/c")
    assert b.check() == [["d/d"], []]
    put(b.dest / "d/d")
    r = b.result()
    assert (r["copied_files"], r["by_date_count"], r["scratch_empty"], r["gone"]) == (4, 2, False, [])


@pytest.mark.parametrize("step", ["make_lists", "check", "result"])
def test_a_closed_scratch_is_the_reason(tmp_path, monkeypatch, step):
    b = Backup(tmp_path, {"d/a": "project"})
    real = os.lstat

    def lstat(path, *a, **k):
        if str(path).startswith(f"{b.scratch}/"):
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)
    for name in ("make_lists", "check", "result"):
        if name == step:
            monkeypatch.setattr(listfilter.os, "lstat", lstat)
            with pytest.raises(SystemExit):
                getattr(b, name)()
            assert "can not be opened now: Permission denied (13)" in (b.out / "list.why").read_text()
            return
        getattr(b, name)()


@pytest.mark.parametrize("step", ["check", "result"])
def test_a_check_that_rsync_did_not_end_is_no_check(tmp_path, step):
    b = Backup(tmp_path, {"d/a": "project"})
    put(b.dest / "d/a")
    b.make_lists()
    if step == "result":
        b.check()
    (b.out / "check.why").write_text("rsync: something broke\n")
    with pytest.raises(SystemExit):
        getattr(b, step)()
    assert (b.out / "list.why").read_text() == "Could not check the copy. rsync said: rsync: something broke"


def test_a_result_without_counts_is_counted_by_its_lists():
    r = copy.parse_result(json.dumps({"copied_files": 3, "busy": ["a", "b"], "failed": [{"path": "c", "why": "w"}]}))
    assert (r.busy_count, r.failed_count, r.differ_count, r.gone, r.gone_count) == (2, 1, 0, [], 0)
    r = copy.parse_result(json.dumps({"busy": ["a"], "busy_count": 700, "of_a_later_version": 1}))
    assert (r.busy_count, len(r.busy)) == (700, 1)


def ended(b, step):
    """An earlier job of the same scan, which ended after this step."""
    b.make_lists(mode="copy")
    if step != "make_lists":
        b.check()
    if step == "result":
        b.result()


@pytest.mark.parametrize("step", ["make_lists", "check", "result"])
@pytest.mark.parametrize("all_go", [True, False])
@pytest.mark.parametrize("jobs", [1, 2])
def test_a_file_that_an_earlier_job_let_wait_and_that_went_is_missing(tmp_path, step, all_go, jobs):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b")  # from an earlier backup, as the scan saw it
    put(b.scratch / "d/b", "newer text", OLD + 9_000)
    ended(b, step)
    went(b, *(("d/a", "d/b") if all_go else ("d/b",)))
    for _ in range(jobs):
        r = b.job()
        if all_go:
            assert "Files that are not in project: 1." in r
        else:
            assert (r["gone"], r["copied_files"], r["scratch_empty"]) == (["d/b"], 1, False)


def test_a_file_that_waited_is_missing_though_its_size_and_date_are_the_scans(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    for there in (b.scratch, b.dest):
        put(there / "d/b")
    listfilter.main(str(b.scratch), str(b.out), OLD + 60, str(b.dest), str(b.home), "copy")
    went(b, "d/a", "d/b")
    assert "Files that are not in project: 2." in b.job()  # both waited, and could change until they went


@pytest.mark.parametrize("before", ["copied", "newer"])
def test_a_file_that_waited_and_was_copied_later_is_there(tmp_path, before):
    b = Backup(tmp_path, {"d/a": "project"})
    put(b.dest / "d/a")
    put(b.scratch / "d/a", "newer text", OLD + 9_000)
    b.make_lists(mode="copy")
    b.make_lists(OLD + 20_000, "copy")  # the next job ends after its copy, before the check
    put(b.dest / "d/a", "newer text", OLD + (9_000 if before == "copied" else 9_500))
    went(b, "d/a")
    r = b.job()
    assert (r["scratch_empty"], r["copied_files"], r["gone"]) == (True, 1, [])


def test_a_file_taken_off_the_waiting_list_by_a_job_that_ended_early_is_missing(tmp_path):
    b = Backup(tmp_path, {"d/a": "project"})
    put(b.dest / "d/a")
    put(b.scratch / "d/a", "newer text", OLD + 9_000)
    b.make_lists(mode="copy")
    b.make_lists(OLD + 20_000, "copy")
    went(b, "d/a")
    assert "Files that are not in project: 1." in b.job()


@pytest.mark.parametrize("step", ["make_lists", "check", "result"])
def test_a_file_that_differed_in_an_earlier_job_and_went_is_missing(tmp_path, step):
    """The same size and date with other bytes: only rsync's checksum tells."""
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b", "y")
    b.make_lists(mode="copy")
    (b.out / "differ.out").write_text(">fc........ d/b\n")
    if step != "make_lists":  # else the job ended after rsync had said so
        b.check()
        if step == "result":
            b.result()
        (b.out / "differ.out").write_text("")
    went(b, "d/b")
    assert b.job()["gone"] == ["d/b"]


@pytest.mark.parametrize("mtime", [OLD, OLD + 5])  # the scan's, or newer than that but not than the last text
def test_a_file_that_differed_and_went_before_the_check_is_missing(tmp_path, mtime):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b", "y", mtime)
    b.make_lists(mode="copy")
    (b.out / "differ.out").write_text(">fc........ d/b\n")
    went(b, "d/b")
    b.check()
    assert b.result()["gone"] == ["d/b"]


def test_a_file_that_differed_and_came_with_the_second_copy_is_there(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b", "y")
    b.make_lists(mode="copy")
    (b.out / "differ.out").write_text(">fc........ d/b\n")
    b.check()
    (b.out / "differ.out").write_text("")
    put(b.dest / "d/b")
    b.result()
    went(b, "d/a", "d/b")
    assert b.job()["copied_files"] == 2


def test_a_check_that_broke_off_takes_no_doubt_away(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b", "y")
    b.make_lists(mode="copy")
    (b.out / "differ.out").write_text(">fc........ d/b\n")
    b.check()
    (b.out / "differ.out").write_text("")
    (b.out / "check.why").write_text("rsync: it broke\n")
    with pytest.raises(SystemExit):
        b.check()
    (b.out / "check.why").write_text("")
    went(b, "d/b")
    assert b.job()["gone"] == ["d/b"]


@pytest.mark.parametrize("ends_early", [True, False])
def test_a_file_that_an_earlier_job_could_not_read_is_missing(tmp_path, monkeypatch, ends_early):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b")
    real = os.lstat

    def lstat(path, *a, **k):
        if str(path) == str(b.scratch / "d/b"):
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(listfilter.os, "lstat", lstat)
        if ends_early:
            b.make_lists(mode="copy")
        else:
            assert b.job()["failed"]
    went(b, "d/b")
    assert b.job()["gone"] == ["d/b"]


@pytest.mark.parametrize("all_go", [True, False])
def test_the_waiting_list_of_an_earlier_version_counts(tmp_path, all_go):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b")
    (b.out / "busy.list0").write_bytes(b"/d/b\0")
    went(b, *(("d/a", "d/b") if all_go else ("d/b",)))
    for _ in range(2):
        r = b.job()
        assert "Files that are not in project: 1." in r if all_go else r["gone"] == ["d/b"]


def test_files_that_the_second_copy_brought_are_there_when_scratch_goes(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "h/b": "home"})
    b.make_lists(mode="copy")
    b.check()
    put(b.dest / "d/a")
    put(b.home / "h/b")
    went(b, "d/a", "h/b")
    r = b.result()
    assert (r["copied_files"], r["by_date_count"], r["gone"], r["mismatches"]) == (2, 2, [], 0)


@pytest.mark.parametrize("scratch, project, new, replaced", [
    ("file", "", 0, 0), ("file", "file", 0, 0), ("file", "link", 1, 1), ("link", "", 0, 0), ("link", "file", 0, 1),
    ("link", "link", 0, 0), ("link", "other link", 0, 1), ("file", "folder", 0, 0)])
def test_the_trial_run_counts_what_gives_way_to_another_kind(tmp_path, scratch, project, new, replaced):
    """over_link: rsync calls these new; replaces: what its list of changed files leaves out."""
    b = Backup(tmp_path, {"d/a": "project"})

    def make(path, kind):
        if kind == "file":
            put(path)
        elif kind == "folder":
            path.mkdir(parents=True)
        elif kind:
            path.parent.mkdir(exist_ok=True)
            path.symlink_to("x" if kind == "link" else "y")
    if scratch == "link":
        went(b, "d/a")
        make(b.scratch / "d/a", "link")
    make(b.dest / "d/a", project)
    f = b.make_lists(now=OLD + 10**9, mode="dry")
    assert (f["over_link"], f["replaces"]) == (new, replaced)


def test_a_link_that_gave_way_to_the_file_is_not_taken_for_it(tmp_path):
    b = Backup(tmp_path, {"d/a": "project"})
    (b.dest / "d").mkdir()
    (b.dest / "d/a").symlink_to("y")  # as long as the file, and of the same date
    os.utime(b.dest / "d/a", (OLD, OLD), follow_symlinks=False)
    b.make_lists(mode="copy")
    os.unlink(b.dest / "d/a")
    put(b.dest / "d/a")
    went(b, "d/a")
    assert b.job()["copied_files"] == 1


def test_a_trial_run_does_not_say_that_a_file_that_waited_is_in_project(tmp_path):
    b = Backup(tmp_path, {"d/a": "project"})
    put(b.dest / "d/a")
    put(b.scratch / "d/a", "newer text", OLD + 9_000)
    b.make_lists(mode="copy")
    went(b, "d/a")
    with pytest.raises(SystemExit):
        b.make_lists(mode="dry")
    assert "Files that are not in project: 1." in (b.out / "list.why").read_text()


def test_a_file_that_the_check_could_not_read_and_that_went_is_missing(tmp_path, monkeypatch):
    """Project has the same size and date, and nobody could compare the two before the job ended."""
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b")
    b.make_lists(mode="copy")
    real = os.lstat

    def lstat(path, *a, **k):
        if str(path) == str(b.scratch / "d/b"):
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **k)
    with monkeypatch.context() as m:
        m.setattr(listfilter.os, "lstat", lstat)
        b.check()
    went(b, "d/b")
    assert b.job()["gone"] == ["d/b"]


def test_a_file_that_changed_since_the_scan_and_went_during_the_second_copy_is_missing(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    put(b.dest / "d/a")
    put(b.dest / "d/b")  # as the scan saw it, from an earlier backup
    put(b.scratch / "d/b", "newer text", OLD + 100)
    b.make_lists(mode="copy")
    assert b.check() == [["d/b"], []]
    went(b, "d/b")
    assert b.result()["gone"] == ["d/b"]


def test_a_link_that_became_a_file_and_was_copied_is_there_when_it_goes(tmp_path):
    b = Backup(tmp_path, {"d/a": "project", "d/b": "project"})
    names = b.out / "files.list0"
    names.write_bytes(names.read_bytes().replace(b"\x1ff\x1fd/b", b"\x1fl\x1fd/b"))  # the scan saw a link
    for name in ("d/a", "d/b"):
        put(b.dest / name)
    assert b.job()["copied_files"] == 2
    went(b, "d/b")
    r = b.job()
    assert (r["gone"], r["copied_files"]) == ([], 2)


@pytest.mark.parametrize("files, said", [
    (["d/a"], "Files that are not in project: 1. Names: d/a."),
    (["a", "b\nc", "d", "e", "f"], "Files that are not in project: 5. Names: a, b?c, d and 2 more."),
    ([os.fsdecode(b"r\xe9s")], "Files that are not in project: 1. Names: r?s.")])
def test_a_job_that_stops_names_the_first_files_and_says_that_copying_again_is_no_help(tmp_path, files, said):
    try:
        b = Backup(tmp_path, {f: "project" for f in files})
    except OSError:
        pytest.skip("this disk refuses names that are not UTF-8")
    went(b, *files)
    why = b.job()
    assert said in why and "If scratch was emptied, copying again cannot bring them back." in why
    b.scratch.rename(tmp_path / "away")  # not mounted: it may come back
    assert said in b.job() and "again cannot" not in b.job()


@pytest.mark.parametrize("scope, told", [("at_risk", [(2, 1), (10, 1), (20, 1)]), ("everything", [(2, 1), (10, 1)])])
def test_what_the_plan_leaves_in_scratch_is_counted_but_not_what_can_be_installed_again(tmp_path, scope, told):
    b = Backup(tmp_path, {"kept/a.py": "project"})
    files = [("code", 2, "kept/b.py"), ("code", 20, "kept/c.py"), ("logs", 2, "kept/out.log"), ("code", 10, "new/d.py"),
             *(("regen", days, f"{d}/{days}.pyc") for d in ("kept", "new") for days in (2, 20))]
    (b.out / "files.list0").write_bytes(b"".join(
        "\x1f".join([cls, "5", str(days), str(OLD), "f", path]).encode() + b"\0" for cls, days, path in files))
    rules = json.loads((b.out / "rules.json").read_text())
    rules["rules"] += [{"folder": "kept", "class": cls, "keep": False} for cls in ("logs", "regen")]
    (b.out / "rules.json").write_text(json.dumps({**rules, "scope": scope}))
    chosen, left = listfilter.split(str(b.out))
    assert [(d["days"], d["files"]) for d in left] == told and {d["bytes"] for d in left} == {5}
    assert [f[0] for f in chosen["project"]] == ["kept/b.py", "kept/c.py"][:1 if scope == "at_risk" else 2]
