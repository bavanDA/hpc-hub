"""Edge cases for projects shared through each cluster (feature-test-plan A14): the merge rules as properties, a
shared list from another version, odd names in the list file, a save that can't finish, and paths in a copied chat."""

import json
import random
import time
from dataclasses import asdict

import pytest

from hpc_hub.agents import chat_copy
from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import projects as api
from hpc_hub.core.config import ClusterConfig
from hpc_hub.projects import store, sync
from hpc_hub.projects.store import Project
from tests.helpers import CASES, SHELL_CHARS, LocalShell, on_linux_cluster, random_text

PATHS = [f"/scratch/mygroup/jdoe/p{i}" for i in range(6)]


def side(rng, cluster="wulver") -> list[Project]:
    """A random list of one cluster's projects, as one device has them."""
    return [Project(random_text(rng, 8, "abcXYZ 1"), cluster, p, opened=rng.randrange(1000),
                    updated=rng.randrange(1, 10 ** 6) * 2 + rng.randint(0, 1))
            for p in rng.sample(PATHS, rng.randint(0, len(PATHS)))]


def rows(projects):
    return {p.path: (p.name, p.updated) for p in projects}


def test_the_newer_change_wins_whichever_side_merges():
    """projects/sync.py: "the newer change wins, a removal stays, and opened keeps the latest". So the laptop
    merging the phone's list and the phone merging the laptop's end with the same projects, each the newer copy,
    opened the latest of the two (times differ: a tie has no newer side)."""
    rng = random.Random(1401)
    for i in range(CASES):
        a, b = side(rng), side(rng)
        if {p.updated for p in a} & {p.updated for p in b}:
            continue
        ab, _ = sync.merge("wulver", a, {}, sync.shared_json(b, {}))
        ba, _ = sync.merge("wulver", b, {}, sync.shared_json(a, {}))
        assert rows(ab) == rows(ba), (i, a, b)
        for p in ab:
            copies = [x for x in a + b if x.path == p.path]
            assert p.updated == max(x.updated for x in copies), (i, p)
            assert p.opened == max(x.opened for x in copies), (i, p)


def test_merging_what_was_just_written_changes_nothing():
    """A sync that finds the shared file as it left it writes nothing new: merge is idempotent."""
    rng = random.Random(1402)
    now = int(time.time())
    for i in range(CASES):
        removed = {p: now - rng.randrange(10 ** 6) for p in rng.sample(PATHS, rng.randint(0, 2))}
        merged, gone = sync.merge("wulver", side(rng), removed, sync.shared_json(side(rng), {}))
        out = sync.shared_json(merged, gone)
        again, gone2 = sync.merge("wulver", merged, gone, out)
        assert sync.shared_json(again, gone2) == out, (i, out)


def test_a_removal_stays_until_the_project_is_changed_after_it():
    """"A removal stays": removed on one device, it doesn't come back from another's older copy; added or changed
    again after the removal, it is back."""
    rng = random.Random(1403)
    now = int(time.time())
    for i in range(CASES):
        theirs = side(rng)
        if not theirs:
            continue
        p = rng.choice(theirs)
        when = now - rng.randrange(1000)
        p.updated = when + rng.choice([-500, -1, 1, 500])
        got, gone = sync.merge("wulver", [], {p.path: when}, sync.shared_json(theirs, {}))
        assert (p.path in rows(got)) == (p.updated > when), (i, p, when)
        assert gone.get(p.path) == when, (i, gone)


# -- the shared file on the cluster --------------------------------------------------------------------------------

class FakeSession:
    def __init__(self, cid, name):
        self.cfg = ClusterConfig(cid, name)
        self.ssh, self.connected, self.said = LocalShell(), True, []

    def _log(self, line):
        self.said.append(line)


class FakeHub:
    def __init__(self, *sessions):
        self.sessions = {s.cfg.id: s for s in sessions}
        self.events = []

    def emit(self, name, data):
        self.events.append((name, data))

    def session(self, cluster):
        return self.sessions[cluster]

    def connected(self, cluster):
        return self.sessions[cluster]


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    """One connected cluster whose home is tmp/home (LocalShell); this computer's lists in tmp."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(store, "PROJECTS_FILE", tmp_path / "projects.toml")
    monkeypatch.setattr(api, "_homes", {})
    monkeypatch.setattr(api, "_synced", {})
    monkeypatch.setattr(api, "sync_soon", lambda cluster: None)
    monkeypatch.setattr(hub_mod, "_hub", FakeHub(FakeSession("wulver", "Wulver")))
    shared = home / ".hpc-hub" / "projects.json"
    shared.parent.mkdir()
    return home, shared


def _row(home, name="from the phone", **kw):
    return {"name": name, "path": str(home / "phone-proj"), "updated": int(time.time()) + 5, **kw}


OTHER_SHAPE = pytest.mark.xfail(strict=True, reason="_read_shared reads any JSON that isn't an object as {} and "
                                "never looks at 'version', so sync writes this computer's list over it with no "
                                ".bad copy: the other device's projects are gone")


@on_linux_cluster
@pytest.mark.parametrize("contents", [
    pytest.param("list", marks=OTHER_SHAPE), pytest.param("newer version", marks=OTHER_SHAPE), "removed as a list"])
def test_a_shared_list_in_another_shape_is_never_written_over_without_a_copy(cluster, contents):
    """A14: "projects.json damaged, empty, null, a list, from a newer version: never read as empty and written
    over" (past bugs damaged-list-overwritten, more-lists-overwritten). A list this HPC Hub can't read the way it
    expects is left as it is, or kept as a copy before the sync writes its own."""
    home, shared = cluster
    (home / "thesis").mkdir()
    api.add("thesis", "wulver", "~/thesis")
    text = json.dumps({
        "list": [_row(home)],
        "newer version": {"version": 2, "projects": {str(home / "phone-proj"): _row(home)}},
        "removed as a list": {"version": 1, "projects": [_row(home)], "removed": [str(home / "old")]},
    }[contents])
    shared.write_text(text)
    try:
        api.sync("wulver")
    except Exception:  # noqa: BLE001 - a sync that stops is fine here: the point is what is left on the cluster
        pass
    kept = [p.read_text() for p in shared.parent.iterdir() if p.name.startswith("projects.json.bad")]
    assert shared.read_text() == text or text in kept, (shared.read_text(), kept)


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="toml_value writes names with json.dumps, which leaves U+007F (DEL) as it is; "
                   "TOML 1.0 forbids it unescaped in a basic string, so tomllib refuses the whole projects.toml and "
                   "every projects call fails until the file is fixed by hand")
def test_a_name_from_another_device_with_a_control_character_keeps_the_list_readable(cluster):
    """A name another device put in the shared list (any JSON string) lands in this computer's projects.toml;
    the list must read back afterwards (TOML 1.0: control characters must be escaped, toml.io/en/v1.0.0#string)."""
    home, shared = cluster
    shared.write_text(json.dumps({"version": 1, "projects": [_row(home, name="old\x7fdraft")]}))
    api.sync("wulver")
    assert [p.name for p in store.load(store.PROJECTS_FILE)] == ["old\x7fdraft"]


def test_project_names_and_paths_round_trip_through_the_list_file(tmp_path):
    """Whatever you name a project (quotes, backslashes, tabs, newlines, emoji, controls TOML must escape) and
    wherever its folder is, it reads back the same."""
    rng = random.Random(1404)
    chars = SHELL_CHARS + "\x00\x01\x1f\u2028\ufeff"
    path = tmp_path / "p.toml"
    for i in range(40):
        items = [Project(random_text(rng, 20, chars), rng.choice(["wulver", "yale"]), "/" + random_text(rng, 20, chars),
                         main_tex=random_text(rng, 10, chars, least=0), opened=rng.randrange(2 ** 40))
                 for _ in range(rng.randint(1, 4))]
        store.save(items, path)
        assert store.load(path) == items, (i, [asdict(p) for p in items])


def test_a_save_that_cant_finish_leaves_the_old_list(tmp_path, monkeypatch):
    """store.save writes a temporary file and moves it over: a disk that fills up half way never leaves a half list
    (2026-12-07: a half-written list was read as empty and the next save lost it)."""
    path = tmp_path / "p.toml"
    store.save([Project("thesis", "wulver", "/home/jdoe/thesis")], path)
    before = path.read_bytes()
    real = type(path).write_text

    def full(self, data, *a, **kw):
        real(self, data[: len(data) // 2], *a, **kw)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(type(path), "write_text", full)
    with pytest.raises(OSError, match="No space"):
        store.save([Project("thesis", "wulver", "/home/jdoe/thesis"), Project("b", "wulver", "/b")], path)
    monkeypatch.undo()
    assert path.read_bytes() == before and [p.name for p in store.load(path)] == ["thesis"]


# -- paths in a copied chat ----------------------------------------------------------------------------------------

def test_a_copied_chat_points_at_the_new_folder_wherever_the_old_one_is_a_whole_path():
    """chat_copy.moved: "old folder -> new folder wherever it appears as a whole path (not /old2)". In JSON strings,
    tool inputs, after a space or a quote, at the end; a longer folder that only starts the same is left alone."""
    rng = random.Random(1405)
    for i in range(CASES):
        old = "/" + "/".join(random_text(rng, 8, "abcxyz019_-.") for _ in range(rng.randint(1, 3)))
        if old.endswith((".", "/")):
            continue
        new = "/expanse/lustre/projects/abc123/jdoe/" + random_text(rng, 6, "abc")
        sibling = old + rng.choice(["2", "-old", "_x", ".bak"])
        forms = ['{{"cwd":"{}"}}', '{{"file_path":"{}/src/a.py"}}', "see {} now", '{{"x":"{}\\nnext"}}']
        parts, want = [], []
        for _ in range(rng.randint(1, 6)):
            if rng.random() < 0.25:
                parts.append(f"{sibling}/x")
                want.append(parts[-1])
                continue
            form = rng.choice(forms)
            parts.append(form.format(old))
            want.append(form.format(new))
        got = chat_copy.moved("\n".join(parts).encode(), old, new).decode()
        assert got == "\n".join(want), (i, old, parts)


@pytest.mark.parametrize("around", ["`{}`", "({})", "{}, then", "{}: the folder"])
@pytest.mark.xfail(strict=True, reason="moved changes the old folder only when it is followed by /, a quote, a "
                   "backslash, a space or the end; in Markdown code (`/old`), in brackets or before , and : the old "
                   "path stays, so the copied chat sends the agent to a folder that isn't on the new cluster")
def test_a_path_in_markdown_or_before_punctuation_is_moved_too(around):
    """Claude writes paths as `/scratch/.../proj` in its answers; the copy's promise (chat_copy.py): "Paths under the
    chat's old folder are changed to the new one"."""
    old, new = "/scratch/mygroup/jdoe/proj", "/expanse/lustre/projects/abc123/jdoe/proj"
    data = json.dumps({"type": "assistant", "text": "It is in " + around.format(old)}).encode()
    assert old.encode() not in chat_copy.moved(data, old, new)


@pytest.mark.parametrize("removed,projects", [(["/scratch/mygroup/jdoe/p0"], []), ("p0", []), (3, None),
                                               ({}, 3), ({"/x": 1}, True)])
@pytest.mark.xfail(strict=True, reason="H34: merge calls .items() on 'removed' and iterates 'projects' as they come, "
                   "so a 'removed' that is a list (or a 'projects' that is a number) raises and the sync only logs it")
def test_merge_reads_a_shared_list_with_odd_shaped_fields(removed, projects):
    """H34: a shared list whose 'removed' or 'projects' has another shape merges as if that field were empty."""
    mine = [Project("thesis", "wulver", "/scratch/mygroup/jdoe/p2", updated=5)]
    merged, gone = sync.merge("wulver", mine, {}, {"version": 1, "projects": projects, "removed": removed})
    assert [p.path for p in merged] == ["/scratch/mygroup/jdoe/p2"] and set(gone) <= {"/x"}


@pytest.mark.xfail(strict=True, reason="toml_value writes a lone surrogate (a JSON '\\ud800' from another device) "
                   "as it is; writing projects.toml as UTF-8 then raises, so no project can be saved")
def test_a_name_with_a_lone_surrogate_keeps_the_list_writable(tmp_path):
    """Sibling of H05: a shared list is JSON, and JSON can hold a lone surrogate (\\ud800); the list file is still
    written and reads back, the odd character as U+FFFD."""
    path = tmp_path / "p.toml"
    store.save([Project("old\ud800draft", "wulver", "/home/jdoe/x")], path)
    assert [p.name for p in store.load(path)] == ["old\ufffddraft"]


@pytest.mark.parametrize("around", ["`{}`", "({})", "{}, then", "{}: the folder", "[{}]", "{}."])
@pytest.mark.xfail(strict=True, reason="VA-mv1: moved_from's Windows branch ends a whole path only at a quote, a "
                   "backslash, a space or the end, so C:\\Users\\jdoe\\proj in Markdown code or before , ) : stays")
def test_a_windows_path_in_markdown_or_before_punctuation_is_moved_too(around):
    """VA-mv1 (variant of H06): a chat copied from a Windows laptop has the laptop's folder changed to the
    cluster's wherever it is a whole path; a longer folder that only starts the same is left alone."""
    from hpc_hub.projects import from_laptop
    old, new = "C:\\Users\\jdoe\\proj", "/scratch/jdoe/proj"
    line = json.dumps({"text": "Work in " + around.format(old) + " and " + old + "2 too"}).encode()
    out = json.loads(from_laptop.moved_from(line, old, new))["text"]
    assert out == "Work in " + around.format(new) + " and " + old + "2 too", out
