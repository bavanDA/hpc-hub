import pytest

from hpc_hub.projects import store
from hpc_hub.projects.store import Project


def test_round_trip(tmp_path):
    path = tmp_path / "p.toml"
    assert store.load(path) == []
    items = [Project("myproj", "wulver", "/scratch/mygroup/jdoe/myproj", opened=5),
             Project('my "mc"', "yale", "/nfs/x/thesis", main_tex="paper/main.tex")]
    store.save(items, path)
    assert store.load(path) == items


def test_save_stamps_changes_and_removals(tmp_path):
    path = tmp_path / "p.toml"
    a, b = Project("a", "wulver", "/a"), Project("b", "wulver", "/b")
    store.save([a, b], path)
    assert a.updated > 0 and b.updated > 0
    a.updated = b.updated = 1
    store.save([a, b], path)
    assert (a.updated, b.updated) == (1, 1)  # nothing changed: no new stamp
    a.name = "a2"
    store.save([a], path)
    assert a.updated > 1 and store.load_removed(tmp_path / store.REMOVED).keys() == {"wulver:/b"}


def test_a_broken_removed_file_reads_as_empty(tmp_path):
    (tmp_path / "r.json").write_text("[1, 2]")
    assert store.load_removed(tmp_path / "r.json") == {}
    store.save_removed({"wulver:/a": 5, "x": "bad"}, tmp_path / "r.json")
    assert store.load_removed(tmp_path / "r.json") == {"wulver:/a": 5}


# the list of removed projects, when it can't be read, is kept as a copy before the next save writes over it
# (2026-12-07: it was read as empty, the next save wrote over it, and removed projects came back from another device)

def test_a_removed_list_that_cant_be_read_is_kept_before_a_save(tmp_path, capsys):
    path = tmp_path / "p.toml"
    a, b = Project("a", "wulver", "/a"), Project("b", "wulver", "/b")
    store.save([a, b], path)
    removed = tmp_path / store.REMOVED
    half = '{"wulver:/old": 1764700000, "wulver:/ol'
    removed.write_text(half)
    store.save([a], path)  # b removed: the list is written again
    kept = tmp_path / (store.REMOVED + ".bad")
    assert kept.read_text() == half
    assert store.load_removed(removed).keys() == {"wulver:/b"}
    assert f"Couldn't read your list of removed projects; kept a copy at {kept}." in capsys.readouterr().err


def test_a_removed_list_that_stays_unreadable_is_copied_once(tmp_path):
    removed = tmp_path / store.REMOVED
    removed.write_text("{")
    for _ in range(3):
        assert store.load_removed(removed) == {}
    assert sorted(p.name for p in tmp_path.iterdir()) == [store.REMOVED, store.REMOVED + ".bad"]
    removed.write_text("{]")  # broken another way: a copy of its own
    store.load_removed(removed)
    assert (tmp_path / (store.REMOVED + ".bad")).read_text() == "{"
    assert (tmp_path / (store.REMOVED + ".bad2")).read_text() == "{]"


def test_a_removed_list_that_cant_be_copied_stops_the_save_and_stays(tmp_path, monkeypatch):
    path = tmp_path / "p.toml"
    a, b = Project("a", "wulver", "/a"), Project("b", "wulver", "/b")
    store.save([a, b], path)
    removed = tmp_path / store.REMOVED
    removed.write_text("{")

    def full(path):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(store, "keep_bad_copy", full)
    with pytest.raises(RuntimeError, match="or keep a copy of it, so it is left as it is: .*No space left"):
        store.save([a], path)
    assert removed.read_text() == "{"


def test_is_latex():
    assert Project("p", "w", "/x", "main.tex").is_latex
    assert not Project("mc", "w", "/x", "papers/final/main.tex").is_latex  # a repo with a paper inside
    assert not Project("k", "w", "/x").is_latex
    assert Project("p", "w", "/x", kind="latex").is_latex
    assert not Project("c", "w", "/x", "main.tex", kind="code").is_latex


@pytest.mark.parametrize("path,user,group", [
    ("/scratch/mygroup/jdoe/proj", "jdoe", "mygroup"),
    ("/mmfs1/project/mygroup/jdoe/a", "jdoe", "mygroup"),
    ("/expanse/lustre/projects/abc123/jdoe/x", "jdoe", "abc123"),
    ("/home/jdoe/project_pi_abc/x", "jdoe", "pi_abc"),
    ("/scratch/jdoe/proj", "jdoe", ""),
    ("~/code/x", "jdoe", ""),
])
def test_group_of(path, user, group):
    assert store.group_of(path, user) == group


def _at_once(n, save):
    """save(i) from n threads started together: what any of them raised."""
    import threading
    start, errors = threading.Barrier(n), []

    def one(i):
        start.wait()
        try:
            for _ in range(100):
                save(i)
        except Exception as e:  # noqa: BLE001 - the test lists them
            errors.append(e)
    threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


def test_saves_from_several_threads_at_once_each_finish_and_leave_one_whole_list(tmp_path):
    path = tmp_path / "projects.toml"
    errors = _at_once(8, lambda i: store.save([Project(f"p{i}", "wulver", f"/home/jdoe/p{i}")], path, stamp=False))
    assert errors == []
    assert len(store.load(path)) == 1 and not list(tmp_path.glob("*.tmp"))


def test_the_removed_list_saved_from_several_threads_at_once_is_whole(tmp_path):
    path = tmp_path / "removed.json"
    assert _at_once(8, lambda i: store.save_removed({f"wulver:/p{i}": i}, path)) == []
    assert len(store.load_removed(path)) == 1 and not list(tmp_path.glob("*.tmp"))


def test_a_settings_file_written_from_several_threads_at_once_is_whole(tmp_path):
    from hpc_hub.core.toml_file import write_atomic
    path = tmp_path / "app.toml"
    assert _at_once(8, lambda i: write_atomic(path, f"[app]\nn = {i}\n")) == []
    assert path.read_text().startswith("[app]\nn = ") and not list(tmp_path.glob("*.tmp"))
