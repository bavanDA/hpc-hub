import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from hpc_hub.agents.chats import Chat
from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import projects as api
from hpc_hub.api.methods import projects_browse as browse
from hpc_hub.api.methods import projects_copy as copies
from hpc_hub.api.methods import projects_git as git
from hpc_hub.core import config
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.text import t
from hpc_hub.files import remote_fs, transfer
from hpc_hub.globus.api import TaskInfo
from hpc_hub.projects import store
from hpc_hub.projects.store import Project
from tests.helpers import LocalShell


class FakeSession:
    def __init__(self, cid, name, connected=True, collection=""):
        self.cfg = ClusterConfig(cid, name)
        self.cfg.globus.collection_id = collection
        self.ssh, self.connected = LocalShell(), connected


class FakeHub:
    def __init__(self, *sessions):
        self.sessions = {s.cfg.id: s for s in sessions}
        self.events = []

    def emit(self, name, data):
        self.events.append((name, data))

    def session(self, cluster):
        return self.sessions[cluster]

    def connected(self, cluster):
        s = self.sessions[cluster]
        if not s.connected:
            raise RuntimeError(f"Connect to {s.cfg.name} first")
        return s


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """Two connected clusters and one that is not; the store and settings in tmp, $HOME too (LocalShell)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(store, "PROJECTS_FILE", tmp_path / "projects.toml")
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    monkeypatch.setattr(browse, "_places", {})
    monkeypatch.setattr(api, "_synced", {})
    monkeypatch.setattr(api, "sync_soon", lambda cluster: None)  # tests call api.sync themselves
    h = FakeHub(FakeSession("wulver", "Wulver"), FakeSession("yale", "Yale"), FakeSession("sdsc", "Expanse", False))
    monkeypatch.setattr(hub_mod, "_hub", h)
    return h


def _finished(h, tid, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        done = [d for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
        if done and tid not in copies._running:
            return done[-1]
        time.sleep(0.02)
    raise AssertionError(f"{tid} did not finish")


def test_add_checks_the_folder_and_finds_papers(hub, tmp_path):
    paper = tmp_path / "home" / "paper"
    paper.mkdir()
    (paper / "main.tex").write_text("\\documentclass{article}\n")
    got = api.add(" paper ", "wulver", "~/paper")
    assert got["path"] == str(paper) and got["latex"] and got["cluster_name"] == "Wulver"
    with pytest.raises(RuntimeError, match="No folder"):
        api.add("x", "wulver", "~/missing")
    with pytest.raises(ValueError, match="already"):
        api.add("again", "wulver", str(paper))
    with pytest.raises(ValueError, match="name"):
        api.add(" ", "wulver", "~")
    # not connected: kept as typed, checked when you open it
    assert api.add("sims", "sdsc", "~/sims")["path"] == "~/sims"


def test_list_hides_papers_while_experimental(hub, tmp_path):
    store.save([Project("paper", "wulver", "/p", main_tex="main.tex", opened=1),
                Project("thesis", "yale", "/t", kind="code", opened=9)], store.PROJECTS_FILE)
    got = api.list_projects()
    assert [p["name"] for p in got["projects"]] == ["thesis", "paper"] and not got["experimental"]
    assert {c["id"]: c["connected"] for c in got["clusters"]} == {"wulver": True, "yale": True, "sdsc": False}
    config.APP_FILE.write_text("[app]\nexperimental = true\n")
    got = api.list_projects()
    assert got["experimental"] and [p["name"] for p in got["projects"]] == ["thesis"]
    config.APP_FILE.write_text("[app]\nexperimental_papers = false\nexperimental_skills = true\n")
    assert not api.list_projects()["experimental"]
    config.APP_FILE.write_text("[app]\nexperimental_papers = true\n")
    assert api.list_projects()["experimental"]


def test_create_update_remove(hub, tmp_path):
    p = api.create("wulver", "~/work", "My thesis", "LaTeX paper", git=False)
    folder = tmp_path / "home" / "work" / "My-thesis"
    assert p["path"] == str(folder) and (folder / "main.tex").exists() and p["latex"]
    with pytest.raises(RuntimeError, match="exist"):
        api.create("wulver", "~/work", "My thesis", "Empty", git=False)
    with pytest.raises(RuntimeError, match="Connect to Expanse"):
        api.create("sdsc", "~", "x")
    (tmp_path / "home" / "other").mkdir()
    q = api.update(p["id"], "thesis", "wulver", "~/other")
    assert q["name"] == "thesis" and q["path"].endswith("/other") and not q["main_tex"]
    api.opened("thesis")
    assert store.load(store.PROJECTS_FILE)[0].opened > 0
    api.remove(q["id"])
    assert api.list_projects()["projects"] == [] and folder.exists()  # the folder stays


def test_status_reads_git_of_every_project_at_once(hub, tmp_path, monkeypatch):
    home = tmp_path / "home"
    repo, plain, tilde = home / "thesis", home / "notes", home / "paper"
    for d in (repo, plain, tilde):
        d.mkdir()
    for d in (repo, tilde):
        subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True)
    (repo / "a.py").write_text("x")
    (repo / "b.py").write_text("y")
    store.save([Project("thesis", "wulver", str(repo)), Project("notes", "wulver", str(plain)),
                Project("paper", "wulver", "~/paper"), Project("sims", "sdsc", "/s")], store.PROJECTS_FILE)
    commands = []
    read = hub.sessions["wulver"].ssh.read
    monkeypatch.setattr(hub.sessions["wulver"].ssh, "read", lambda c, **k: commands.append(c) or read(c, **k))
    got = git.status("wulver")
    assert got == {str(repo): {"branch": "main", "changed": 2}, "~/paper": {"branch": "main", "changed": 0}}
    assert len([c for c in commands if "git" in c]) == 1  # one ssh command for all of them
    assert git.status("sdsc") == {} and git.status("yale") == {}


def test_browse_lists_folders_only(hub, tmp_path):
    home = tmp_path / "home"
    for d in ("b", "a", ".hidden"):
        (home / d).mkdir()
    (home / "file.txt").write_text("x")
    got = browse.browse("wulver", "~")
    assert got["path"] == str(home) and got["folders"] == [".hidden", "a", "b"]
    browse.mkdir("wulver", str(home / "a" / "new"))
    assert browse.browse("wulver", str(home / "a" / ".."))["path"] == str(home)
    assert browse.browse("wulver", "~/a")["folders"] == ["new"]
    with pytest.raises(RuntimeError, match="Connect"):
        browse.browse("sdsc", "~")
    assert browse.places("wulver")["storage"][0] == {"label": "Home", "path": "~", "kind": "home", "group": ""}


def _project(tmp_path):
    src = tmp_path / "home" / "proj"
    (src / "code").mkdir(parents=True)
    (src / "code" / "run.py").write_text("print(1)\n")
    (src / "data").mkdir()
    (src / "data" / "big.bin").write_bytes(b"0" * 50000)
    store.save([Project("proj", "wulver", str(src))], store.PROJECTS_FILE)
    return src


def test_copy_plan_sizes_and_chats(hub, tmp_path, monkeypatch):
    src = _project(tmp_path)
    found = [Chat("c1", str(src), "Fix the run", "", "", 1, 300), Chat("c2", str(src / "code"), "", "Hi", "", 1, 9),
             Chat("c3", "/elsewhere", "Other", "", "", 1, 5)]
    monkeypatch.setattr(copies.chat_list, "list_chats", lambda ssh, agent, limit, full_size=False: found)
    got = copies.copy_plan("proj")
    assert [x["name"] for x in got["parts"]] == ["data", "code"] and got["parts"][0]["size"] >= 50000
    assert [c["id"] for c in got["chats"]] == ["c1", "c2"] and got["chats"][1]["name"] == "Hi"
    with pytest.raises(RuntimeError, match="Connect"):
        store.save([Project("s", "sdsc", "/x")], store.PROJECTS_FILE)
        copies.copy_plan("s")


def test_copy_through_the_laptop_leaves_out_what_you_skip(hub, tmp_path):
    _project(tmp_path)
    targets = copies.copy_targets("proj")["targets"]
    assert [t["id"] for t in targets] == ["wulver", "yale", "sdsc"] and targets[0]["same"]
    assert "Globus app id" in targets[1]["globus_missing"]
    got = copies.copy("proj", "yale", str(tmp_path / "there"), skip=["data"])
    last = _finished(hub, got["id"])
    assert not last["error"] and last["status"].startswith("Done") and got["chats"] == ""
    assert (tmp_path / "there" / "proj" / "code" / "run.py").exists()
    assert not (tmp_path / "there" / "proj" / "data").exists()
    assert store.load(store.PROJECTS_FILE)[0].copy_to == "yale"
    with pytest.raises(RuntimeError, match="Globus needs"):
        copies.copy("proj", "yale", "~", how="globus")


class FakeGlobus:
    logged_in = True

    def __init__(self):
        self.asked, self.submitted = 0, None

    left = ([], [])

    def path_for(self, collection, real):
        return real

    def not_copied(self, collection, folder, skip=None):
        self.looked = (collection, folder, skip)
        return self.left

    def submit(self, *args, **kw):
        self.submitted = (args, kw)
        return "task1"

    def task(self, task_id):
        self.asked += 1
        status = "SUCCEEDED" if self.asked > 1 else "ACTIVE"
        return TaskInfo(status, 2000, self.asked, 2, 0, "")

    def cancel(self, task_id):
        pass


def test_globus_sync_is_polled_into_transfer_events(hub, tmp_path, monkeypatch):
    src = _project(tmp_path)
    hub.sessions["wulver"].cfg.globus.collection_id = "a"
    hub.sessions["yale"].cfg.globus.collection_id = "b"
    client = FakeGlobus()
    monkeypatch.setattr(copies, "_globus_client", lambda: client)
    monkeypatch.setattr(copies, "GLOBUS_POLL", 0.01)
    got = copies.copy("proj", "yale", "/dest", how="globus", skip=["data"])
    last = _finished(hub, got["id"])
    args, kw = client.submitted
    assert args[:4] == ("a", str(src), "b", "/dest/proj") and kw == {"sync_level": 0, "skip": ["data"]}
    assert last["status"] == "Done · 2.0 kB · 2 files" and last["done"] == 2 and not last["error"]
    assert any(d["status"].startswith("Copying") for n, d in hub.events if d.get("id") == got["id"])


def test_a_project_copied_with_globus_says_which_links_stayed(hub, tmp_path, monkeypatch):
    src = _project(tmp_path)
    client = FakeGlobus()
    client.left = (["latest"], [])
    _globus_ready(hub, monkeypatch, client)
    monkeypatch.setattr(copies, "GLOBUS_POLL", 0.01)
    last = _finished(hub, copies.copy("proj", "yale", "/dest", how="globus", skip=["data"])["id"])
    assert last["status"] == "Copied proj, but Globus leaves links out: latest" and not last["error"]
    assert client.looked == ("c-wulver", str(src), ["data"])


def test_cancel_stops_a_running_copy(hub, monkeypatch):
    def slow(p, report):
        p.cancelled.wait(120)
        raise RuntimeError("stopped")
    tid = copies._start("t", slow)
    copies.cancel_copy(tid)
    last = _finished(hub, tid)
    assert last["status"] == "Cancelled" and last["error"] == "Cancelled"


def test_projects_are_shared_through_the_cluster(hub, tmp_path):
    (tmp_path / "home" / "thesis").mkdir()
    (tmp_path / "home" / "old").mkdir()
    api.add("thesis", "wulver", "~/thesis")
    api.add("old", "wulver", "~/old")
    api.sync("wulver")
    shared = tmp_path / "home" / ".hpc-hub" / "projects.json"
    assert [r["name"] for r in json.loads(shared.read_text())["projects"]] == ["old", "thesis"]

    # the phone renames thesis and removes old; this side hears it on the next sync
    data = json.loads(shared.read_text())
    later = int(time.time()) + 5
    data["projects"] = [{**r, "name": "Thesis 2", "updated": later} for r in data["projects"] if r["name"] == "thesis"]
    data["removed"] = {str(tmp_path / "home" / "old"): later}
    shared.write_text(json.dumps(data))
    assert api.sync("wulver") and ("projects", {"cluster": "wulver"}) in hub.events
    assert [p.name for p in store.load(store.PROJECTS_FILE)] == ["Thesis 2"]

    # removed here: it leaves the shared file too, and does not come back
    api.remove(f"wulver:{tmp_path / 'home' / 'thesis'}")
    api.sync("wulver")
    assert json.loads(shared.read_text())["projects"] == [] and not store.load(store.PROJECTS_FILE)


def test_a_cluster_that_is_not_connected_is_left_alone(hub):
    assert api.sync("sdsc") is False


def test_copy_into_another_group_on_the_same_cluster(hub, tmp_path, monkeypatch):
    _project(tmp_path)
    with pytest.raises(RuntimeError, match="compute node"):  # never on the login node
        copies.copy("proj", "wulver", str(tmp_path / "groupB"))
    hub.sessions["wulver"].allocation = SimpleNamespace(job_id="123")
    plain = transfer.rsync_command
    ran_on = []
    monkeypatch.setattr(transfer, "rsync_command",  # no Slurm here: run it as the node would
                        lambda src, dest, skip=None, job="", *rest: ran_on.append(job)
                        or plain(src, dest, skip, "", *rest))
    got = copies.copy("proj", "wulver", str(tmp_path / "groupB"), skip=["data"])
    last = _finished(hub, got["id"])
    assert not last["error"] and last["status"].startswith("Done")
    assert (tmp_path / "groupB" / "proj" / "code" / "run.py").exists() and ran_on == ["123"]
    assert not (tmp_path / "groupB" / "proj" / "data").exists()
    with pytest.raises(ValueError, match="outside the project"):
        copies.copy("proj", "wulver", str(tmp_path / "home" / "proj" / "code"))


# a shared list that can't be read is kept as a copy before the sync writes over it (2026-12-07: a half-written list
# was read as empty, and the next sync wrote it again with only this computer's projects: the rest was lost)

def _said(hub):
    lines = []
    hub.sessions["wulver"]._log = lines.append
    return lines


def test_a_shared_list_that_cant_be_read_is_kept_before_the_sync_writes_over_it(hub, tmp_path):
    lines = _said(hub)
    (tmp_path / "home" / "thesis").mkdir()
    api.add("thesis", "wulver", "~/thesis")
    shared = tmp_path / "home" / ".hpc-hub" / "projects.json"
    shared.parent.mkdir()
    half = '{"projects": [{"name": "from the phone", "path": "/home/jdoe/ph'
    shared.write_text(half)
    api.sync("wulver")
    kept = tmp_path / "home" / ".hpc-hub" / "projects.json.bad"
    assert kept.read_text() == half
    assert [r["name"] for r in json.loads(shared.read_text())["projects"]] == ["thesis"]
    assert f"Couldn't read your shared project list on Wulver; kept a copy at {kept}." in lines
    assert any(getattr(x, "key", "") == "backend.projects.sharedListKept" for x in lines)  # the app's language

    api.sync("wulver")  # readable again: no new copy, no new word
    assert sorted(p.name for p in shared.parent.iterdir()) == ["projects.json", "projects.json.bad"]
    assert len([x for x in lines if "kept a copy" in x]) == 1


def test_a_second_bad_list_never_writes_over_the_first_copy(hub, tmp_path):
    lines = _said(hub)
    shared = tmp_path / "home" / ".hpc-hub" / "projects.json"
    shared.parent.mkdir()
    for text in ("{oops", "[unfinished"):
        shared.write_text(text)
        api.sync("wulver")
    assert (shared.parent / "projects.json.bad").read_text() == "{oops"
    assert (shared.parent / "projects.json.bad2").read_text() == "[unfinished"
    assert lines[-1].endswith(f"kept a copy at {shared.parent / 'projects.json.bad2'}.")


def test_a_bad_list_that_cant_be_copied_is_left_as_it_is(hub, tmp_path, monkeypatch):
    (tmp_path / "home" / "thesis").mkdir()
    api.add("thesis", "wulver", "~/thesis")
    shared = tmp_path / "home" / ".hpc-hub" / "projects.json"
    shared.parent.mkdir()
    shared.write_text("{oops")

    def full(ssh, path):
        raise remote_fs.FsError("No space left on device")
    monkeypatch.setattr(remote_fs, "keep_bad_copy", full)
    with pytest.raises(RuntimeError, match="or keep a copy of it, so it is left as it is: No space left"):
        api.sync("wulver")
    assert shared.read_text() == "{oops"


# 2026-12-08: a project in the home folder on Expanse, whose Globus collection has only projects and scratch, was
# sent with Globus and failed after it started. Now Globus is checked first: the dialog says so and picks the laptop.
class OutsideGlobus(FakeGlobus):
    def __init__(self, outside=("/",)):
        super().__init__()
        self.outside = outside

    def path_for(self, collection, real):
        from hpc_hub.globus.api import collection_path
        if any(real.startswith(o) for o in self.outside):
            return collection_path(real, {"projects", "scratch"})  # raises NotInCollection
        return real


def _globus_ready(hub, monkeypatch, client):
    for c in ("wulver", "yale", "sdsc"):
        hub.sessions[c].cfg.globus.collection_id = f"c-{c}"
    monkeypatch.setattr(copies, "_globus_client", lambda: client)


def test_a_folder_globus_cannot_reach_is_said_before_choosing(hub, tmp_path, monkeypatch):
    src = _project(tmp_path)
    _globus_ready(hub, monkeypatch, OutsideGlobus())
    targets = copies.copy_targets("proj")["targets"]
    other = targets[1]
    assert other["globus_missing"] == ""
    assert "Globus can't reach" in other["globus_cant"] and str(src) in other["globus_cant"]
    assert "projects, scratch" in other["globus_cant"]
    assert targets[0]["globus_cant"] == ""  # its own cluster never copies with Globus


def test_globus_is_not_started_for_a_folder_it_cannot_reach(hub, tmp_path, monkeypatch):
    _project(tmp_path)
    client = OutsideGlobus()
    _globus_ready(hub, monkeypatch, client)
    with pytest.raises(RuntimeError, match="Globus can't reach"):
        copies.copy("proj", "yale", "/dest", how="globus")
    assert client.submitted is None  # nothing sent, nothing to fail half way


def test_a_destination_outside_the_collection_is_said_too(hub, tmp_path, monkeypatch):
    _project(tmp_path)
    client = OutsideGlobus(outside=("/dest",))
    _globus_ready(hub, monkeypatch, client)
    with pytest.raises(RuntimeError, match="/dest/proj"):
        copies.copy("proj", "yale", "/dest", how="globus")
    assert client.submitted is None


def test_globus_that_cannot_answer_now_does_not_block_the_copy(hub, tmp_path, monkeypatch):
    from hpc_hub.globus.api import GlobusError

    class Away(FakeGlobus):
        def path_for(self, collection, real):
            raise GlobusError("Globus is busy")
    _project(tmp_path)
    _globus_ready(hub, monkeypatch, Away())
    assert copies.copy_targets("proj")["targets"][1]["globus_cant"] == ""


def test_a_sign_in_globus_wants_is_said_before_choosing(hub, tmp_path, monkeypatch):
    """A collection that wants a sign-in (Yale: a yale.edu account) was passed over in silence, so Globus was picked
    and the copy failed later. It is said up front, for the cluster that wants it."""
    from hpc_hub.api.methods import globus as globus_methods
    from hpc_hub.globus.api import SessionRequired

    class Wants(FakeGlobus):
        def __init__(self, src=False):
            super().__init__()
            self.src = src

        def path_for(self, collection, real):
            if self.src:
                raise SessionRequired(["example.edu"])
            return real

        def needs(self, collection):
            return SessionRequired(["example.edu"]) if collection == "c-yale" else None

    _project(tmp_path)
    monkeypatch.setattr(globus_methods, "_wants", {})
    _globus_ready(hub, monkeypatch, Wants())
    by_id = {x["id"]: x for x in copies.copy_targets("proj")["targets"]}
    sign_in = t("backend.globus.signInWith", domain="example.edu")
    assert by_id["yale"]["globus_cant"] == sign_in
    assert all(not x["globus_cant"] for c, x in by_id.items() if c != "yale")
    assert list(globus_methods._wants) == ["yale"]

    monkeypatch.setattr(globus_methods, "_wants", {})
    _globus_ready(hub, monkeypatch, Wants(src=True))
    by_id = {x["id"]: x for x in copies.copy_targets("proj")["targets"]}
    assert all(x["globus_cant"] == sign_in for c, x in by_id.items() if c != "wulver")
    assert list(globus_methods._wants) == ["wulver"]


def test_a_clusters_home_is_found_again_when_it_signs_in_as_someone_else(hub, tmp_path, monkeypatch):
    assert api._home("wulver") == str(tmp_path / "home")
    other = tmp_path / "other-home"
    other.mkdir()
    monkeypatch.setenv("HOME", str(other))
    hub.sessions["wulver"].ssh = LocalShell()  # its settings changed: a new sign-in, maybe another account
    assert api._home("wulver") == str(other)


@pytest.mark.skipif(sys.platform != "linux", reason="the cluster's shell and file modes (BSD chmod takes no --)")
def test_the_shared_list_folder_is_made_private(hub, tmp_path):
    """Sync runs at every sign-in, so it is often the first to write ~/.hpc-hub: it makes it private (700)."""
    import os
    import stat
    old = os.umask(0o022)  # the usual umask on a cluster
    try:
        api.sync("wulver")
    finally:
        os.umask(old)
    assert stat.S_IMODE(os.stat(tmp_path / "home" / ".hpc-hub").st_mode) == 0o700
