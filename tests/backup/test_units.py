import ast
import io
import json
import ntpath
import os
import posixpath
import re
from pathlib import Path

import pytest

from hpc_hub.agents import catalog, schedules
from hpc_hub.backup import agent, copy, plan, policy, remind, scan, summarize
from hpc_hub.backup.classify import classify
from hpc_hub.backup.model import Destination, Purge
from hpc_hub.compute.usage import storage
from hpc_hub.core import hub_dir
from hpc_hub.core.config import AgentSettings, ComputeProfile

FIX = Path(__file__).parent / "fixtures"
DAY = 86400
NOW = 1793534400.0


def fixture(name):
    text = (FIX / name).read_text()
    return json.loads(text) if name.endswith(".json") else text


# -- policy -------------------------------------------------------------------------------------------------------

def test_policies_and_the_purged_column():
    assert (policy.resolve("wulver").days, policy.resolve("wulver").sooner_when_full_pct) == (30, 80)
    assert (policy.resolve("sdsc").days, policy.resolve("sdsc").basis) == (90, "created")
    assert policy.parse_purged(fixture("getquota_bouchet.txt")) == 30
    assert policy.parse_purged("project GRP 1 2 3 4 Yes No\n") == 0
    yale = policy.resolve("yale", fixture("getquota_bouchet.txt").replace("30 days", "60 days"))
    assert (yale.days, yale.from_cluster) == (60, True)  # what the cluster says beats the docs
    assert policy.resolve("elsewhere").days == 0


def test_the_timer_counts_from_the_oldest_date_when_not_known():
    a, m, c = NOW - 40 * DAY, NOW - 10 * DAY, NOW - 5 * DAY
    assert summarize.when(a, m, c, 0, "oldest") == (a, False)
    assert summarize.when(a, m, c, 0, "mtime") == (m, False)
    assert summarize.when(a, m, c, 0, "atime") == (a, False)
    assert summarize.when(a, m, c, 0, "created") == (m, True)  # no birth time: a guess, said so
    assert summarize.when(a, m, c, NOW - 2 * DAY, "created") == (NOW - 2 * DAY, False)


def test_storage_rows_carry_files_backup_and_purged():
    rows = storage.parse_getquota(fixture("getquota_bouchet.txt").splitlines())
    scratch = next(r for r in rows if r.label.endswith("scratch"))
    project = next(r for r in rows if r.label.endswith("project"))
    assert (scratch.files, scratch.file_limit, scratch.backup, scratch.purged) == (670344, 10000000, "No", 30)
    assert (project.backup, project.purged, project.mine) == ("Yes", 0, 1371)
    rows, _ = storage.parse_storage("@QUOTA\n" + fixture("quota_info_wulver.txt") + "@USERS\n")
    assert [r.label for r in rows] == ["mygroup project", "mygroup scratch", "Home"] and rows[0].files == 0


# -- sorting files ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path,kind", [
    ("run/results/table.csv", "results"), ("run/out.h5", "results"), ("run/train.py", "code"),
    ("repo/.git/objects/ab/cd", "code"), ("run/__pycache__/x.pyc", "regen"),
    ("env/lib/python3.11/site-packages/np/a.py", "regen"),
    ("node_modules/a/index.js", "regen"), ("run/ckpt_epoch3.pt", "checkpoint"), ("run/slurm-123.out", "logs"),
    ("paper/main.tex", "writing"), ("README.md", "writing"), ("cfg/params.yaml", "inputs"), ("x/blob.bin", "unsure"),
])
def test_classify(path, kind):
    assert classify(path) == kind


def test_summary_reads_odd_names_and_never_opens_files(tmp_path):
    def rec(path, days_old, size=10, kind="f", target=""):
        t = NOW - days_old * DAY
        return "\x1f".join(map(str, [t, t, t, "-", size, 8, 1, kind, target])).encode() + b"\0" + path.encode() + b"\0"

    names = ["a/new\nline.csv", "a/tab\tname.csv", "a/-rf", "a/résumé.md", "a/fresh.csv"]
    data = b"".join(rec(n, 1 if "fresh" in n else 40) for n in names) + rec("a/out", 40, kind="l", target="/etc")
    data += "\x1f".join(["1", "1", "1", "-", "1", "0", "1", "f", ""]).encode() + b"\0" + "a/bad\udcffbyte".encode(
        "utf-8", "surrogateescape") + b"\0"
    args = {"days": 30, "basis": "oldest", "horizon": 14, "now": NOW, "depth": 3, "busy": ["a"], "expected": 0,
            "scratch": str(tmp_path), "id": "x"}
    s = summarize.summarize(io.BytesIO(data), args, str(tmp_path))
    assert s["files"] == 7 and s["at_risk_files"] == 6
    f = s["folders"][0]
    assert f["path"] == "a" and f["links_out"] == 1 and f["busy"]
    listed = [os.fsdecode(r).split("\x1f")[-1] for r in (tmp_path / "files.list0").read_bytes().split(b"\0") if r]
    assert set(names) <= set(listed) and "a/bad\udcffbyte" in listed


@pytest.mark.parametrize("target", ["/elsewhere\x1f40\x1fb/c", "\x1f", "t\x1f\x1f"])
def test_a_link_whose_target_holds_the_separator_keeps_its_record(tmp_path, target):
    """a link whose target holds \\x1f; the scan's records (find's
    real output, as the job runs it) still name each file as it is, the link as a link."""
    import shutil
    import subprocess
    if not shutil.which("find") or subprocess.run(["find", "--version"], capture_output=True).returncode:
        pytest.skip("GNU find runs the scan on the cluster")
    scratch = tmp_path / "scratch"
    (scratch / "a").mkdir(parents=True)
    os.symlink(target, scratch / "a" / "link")
    (scratch / "a" / "f.csv").write_text("x")
    walk = scan.walk_command(str(scratch), True, Purge(days=0), 14, 0, 60)
    stream = subprocess.run(["bash", "-c", walk], capture_output=True, env={**os.environ, "S": str(scratch)}).stdout
    out = tmp_path / "out"
    out.mkdir()
    args = {"days": 30, "basis": "oldest", "horizon": 14, "now": NOW, "depth": 3, "busy": [], "expected": 0,
            "scratch": str(scratch), "id": "x"}
    s = summarize.summarize(io.BytesIO(stream), args, str(out))
    listed = sorted(os.fsdecode(r).split("\x1f", 5)[5] for r in (out / "files.list0").read_bytes().split(b"\0") if r)
    kinds = sorted(os.fsdecode(r).split("\x1f", 5)[4] for r in (out / "files.list0").read_bytes().split(b"\0") if r)
    assert s["files"] == 2 and listed == ["a/f.csv", "a/link"] and kinds == ["f", "l"], (listed, kinds)
    assert s["folders"][0]["links_out"] == 1


def test_remote_scripts_run_on_old_python():
    for src in (scan.remote_source("classify", "summarize"), scan.remote_source("context"),
                scan.remote_source("listfilter")):
        assert "hpc_hub" not in src
        ast.parse(src, feature_version=(3, 6))
        assert not re.search(r"\b(list|dict|tuple)\[", src)  # 3.6 can't run these annotations


# -- the agent ----------------------------------------------------------------------------------------------------

def test_the_agent_answer_is_checked():
    raw = json.dumps({
        "folders": [{"path": "runs/a", "class": "regen", "keep": False, "why": "Can be made again — easily"},
                    {"path": "../../etc", "keep": True}, {"path": "/home/jdoe", "keep": True},
                    {"path": "runs/b", "class": "rm -rf", "keep": "yes"},
                    {"path": "runs/b", "class": "made-up", "keep": True, "why": "x\x1b[31m"}],
        "patterns": [{"folder": "runs/a", "glob": "ckpt_*.pt", "keep": False, "except_newest": 99},
                     {"folder": "runs/a", "glob": "../*", "keep": True},
                     {"folder": "runs/a", "glob": "$(rm -rf ~)", "keep": True},
                     {"folder": "runs/a", "glob": "a/b", "keep": True}],
        "summary": "Run `rm -rf /scratch` now", "commands": ["rm -rf /scratch"]})
    got = agent.validate(raw, ["runs/a", "runs/b"])
    assert got["folders"] == [{"path": "runs/a", "class": "regen", "keep": False, "why": "Can be made again, easily"},
                              {"path": "runs/b", "class": "", "keep": True, "why": "x[31m"}]
    assert got["patterns"] == [{"folder": "runs/a", "glob": "ckpt_*.pt", "keep": False, "except_newest": 0,
                                "why": ""}]
    assert "commands" not in got  # an answer is data: nothing in it is run
    assert agent.validate("not json", ["a"]) == agent.validate("[]", ["a"]) == {"folders": [], "patterns": [],
                                                                               "summary": ""}


def test_the_agent_gets_no_shell():
    line = agent.agent_command(catalog.CLAUDE, AgentSettings())
    assert "--disallowedTools 'Bash," in line and "Read,Write" not in line  # its file tools: its folders only
    assert "—" not in agent.PROMPT and "–" not in agent.PROMPT


# -- the plan -----------------------------------------------------------------------------------------------------

def project(**kw):
    return Destination(**{**fixture("summary.json")["destinations"][0], **kw})


def test_the_plan_fixture_is_what_build_makes():
    p = plan.build(fixture("summary.json"), project(), agent=fixture("agent.json"))
    assert plan.to_dict(p) == fixture("plan.json")


def test_plan_keeps_results_and_code_and_leaves_regen_out():
    p = plan.build(fixture("summary.json"), project(), agent=fixture("agent.json"))
    kept = {(i.folder, i.kind): i.by for i in p.items}
    left = {(i.folder, i.kind): i.by for i in p.left_out}
    assert kept[("runs/sweep-lr", "results")] == "rule" and ("runs/sweep-lr", "code") in kept
    assert ("proj/mdsim", "results") in kept  # a git repository goes whole
    assert left[("envs/torch", "regen")] == "rule" and left[("data/raw", "inputs")] == "agent"
    ckpt = next(r for r in p.rules if r["folder"] == "runs/sweep-lr" and r["class"] == "checkpoint")
    assert not ckpt["keep"] and ckpt["except_newest"] == 1
    assert not any(i.folder == "runs/today" for i in p.items + p.left_out)  # nothing at risk there yet
    assert round(p.bytes / plan.GB, 1) == 45.2 and p.space.fits and p.space.after_gb == 1508.2


def test_your_choices_beat_the_agent_and_change_the_hash():
    s, a = fixture("summary.json"), fixture("agent.json")
    base = plan.build(s, project(), agent=a)
    mine = plan.build(s, project(), agent=a, choices=[{"path": "data/raw", "keep": True}])
    assert ("data/raw", "inputs") in {(i.folder, i.kind) for i in mine.items}
    assert next(i for i in mine.items if i.folder == "data/raw").by == "you"
    assert mine.hash != base.hash and round(mine.bytes / plan.GB, 1) == 165.2


def test_space_says_when_it_does_not_fit():
    s = fixture("summary.json")
    tight = plan.build(s, project(used_gb=2040.0), choices=[{"path": "data/raw", "keep": True}])
    assert not tight.space.fits and "does not fit" in tight.space.warn and "8 GB free" in tight.space.warn
    files = plan.build(s, project(files=4_999_000))
    assert not files.space.fits and "files" in files.space.warn
    full = plan.build(s, project(used_gb=1800.0))
    assert full.space.fits and "fills project to 96%" in full.space.warn


def test_copies_only_go_to_from_scratch():
    dests = [project(), Destination("/home/jdoe", "Home")]
    assert plan.check_dest("/project/mygroup/jdoe/from-scratch", dests, "/scratch/jdoe")
    for bad in ("/project/mygroup/jdoe", "/project/mygroup/other/from-scratch", "/scratch/jdoe/from-scratch",
                "/project/mygroup/jdoe/from-scratch/../x"):
        with pytest.raises(ValueError):
            plan.check_dest(bad, dests, "/scratch/jdoe")
    with pytest.raises(ValueError):
        plan.check_dest("/scratch/jdoe/from-scratch", [Destination("/scratch/jdoe", "Project")], "/scratch/jdoe")


# -- rsync and the job scripts ------------------------------------------------------------------------------------

def test_rsync_only_gets_allowed_flags():
    for kind in ("dry", "copy", "check"):
        argv = copy.rsync_argv(kind, "copy.list0", "/s", "/p/from-scratch", hardlinks=True, checksum=True,
                               stamp="2026")
        assert not set(argv) & set(copy.FORBIDDEN)
    copy_argv = copy.rsync_argv("copy", "l", "/s", "/d")
    assert "--update" in copy_argv and "--backup" in copy_argv and "--partial" in copy_argv
    assert any(a.startswith("--backup-dir=/d/.hpc-hub-replaced/") for a in copy_argv)
    for bad in ("--delete", "--delete-after", "--remove-source-files", "-L", "--copy-links", "-a", "--chmod=777",
                "--inplace", "-e", "--rsh=ssh", "--exclude=*"):
        with pytest.raises(ValueError):
            copy.check_flags(["rsync", "-r", bad, "/s/", "/d/"])


def test_no_job_script_can_change_scratch():
    p = plan.build(fixture("summary.json"), project())
    scripts = [scan.script(scan.new_id(NOW), "/scratch/jdoe", Purge(days=30), 14, ComputeProfile(),
                           agent_cmd=agent.agent_command(catalog.CLAUDE, AgentSettings())),
               copy.script("dry", "20261101-120000-a1b2", "/scratch/jdoe", p.dest, "", p.hash, ComputeProfile()),
               copy.script("copy", "20261101-120000-a1b2", "/scratch/jdoe", p.dest, "/home/jdoe/from-scratch",
                           p.hash, ComputeProfile(), total_bytes=10 ** 13),
               remind.scheduled_script(remind.schedule("/scratch/jdoe", Purge(days=30), "wulver"), ComputeProfile())]
    for text in scripts:
        text = text.replace(hub_dir.PRIVATE, "")  # keeps ~/.hpc-hub private: never scratch
        for word in ("--delete", "remove-source", "touch ", "chmod", "chown", "setfattr", "lfs migrate",
                     "lfs setstripe", "utime", "truncate", "unlink", "shutil", "rmdir"):
            assert word not in text
        for line in text.splitlines():
            assert not re.search(r"\b(rm|mv)\b.*\$S\b", line), line
    assert "--checksum" not in scripts[2].split("state verifying")[1].split("if [ -s mismatch")[0]  # 10 TB: quick
    assert "--signal=B:USR1@300" in scripts[2] and "--update" in scripts[2]


def test_progress_and_result():
    text = ("copying\x1f      1,234,567,890  42%   10.00MB/s    0:12:34 (xfr#120, to-chk=380/500)\r"
            "\x1f" + json.dumps({"files": 500, "bytes": 3_000_000_000}) + "\x1f2\x1f")
    p = copy.parse_progress(text)
    assert (p.done_bytes, p.eta_s, p.files_done, p.files_total, p.resubmits) == (1234567890, 754, 120, 500, 2)
    assert p.detail == "1.1 GB done, about 12 min left"
    failed = copy.parse_progress("failed\x1f\x1f\x1f\x1fNot enough space.")
    assert failed.state == "failed" and failed.detail == "Not enough space."
    assert copy.parse_result(json.dumps(fixture("result.json"))).mismatches == 0
    assert copy.parse_result("junk").copied_files == 0


def test_a_result_that_isnt_an_object_is_logged_not_a_crash(monkeypatch):
    """2026-12-06: result.json holding null or a list raised AttributeError, so the copy's page failed."""
    from hpc_hub.core import applog
    lines: list[str] = []
    monkeypatch.setattr(applog, "note", lines.append)
    assert copy.parse_result("null").copied_files == 0
    assert copy.parse_result("[1, 2]").copied_files == 0
    assert copy.parse_result("").copied_files == 0  # not written yet: no news
    assert lines == ["backup: the copy's result.json isn't an object but NoneType",
                     "backup: the copy's result.json isn't an object but list"]
    lines.clear()
    assert agent.validate("not json", ["a"])["folders"] == []
    assert len(lines) == 1 and lines[0].startswith("backup: the agent's answer isn't JSON")


def test_scan_ids_and_fetches_are_checked():
    with pytest.raises(ValueError):
        scan.check_id("../x")
    with pytest.raises(ValueError):
        scan.fetch_command(scan.new_id(NOW), "../../.ssh/id_ed25519")
    assert scan.job_profile(ComputeProfile(cpus=32, mem_gb=200, gpus=4), "sdsc").extra_args == "--constraint=lustre"


# -- reminders ----------------------------------------------------------------------------------------------------

def test_alerts_move_with_the_days():
    s = fixture("summary.json")
    a = remind.alert(s, s["started"])
    assert a["files"] == 892 + 1642 + 48210 and a["soonest_days"] == 1  # within the week
    later = remind.alert(s, s["started"] + 5 * DAY)
    assert later["files"] == a["files"] + 212 + 77 and later["soonest_days"] == 0
    assert remind.alert(s, s["started"], copied=10 ** 9) is None
    assert remind.alert({**s, "purge": {"days": 0}}, NOW) is None
    title, text = remind.message("Wulver", a)
    assert title == "Scratch on Wulver" and "tomorrow" in text and "—" not in text


def test_the_backup_check_is_a_scheduled_job():
    sc = remind.schedule("/scratch/jdoe", Purge(days=30), "wulver", days=[1, 4])
    assert sc.runner == "backup" and sc.name == remind.NAME
    text = schedules.script(sc, catalog.CLAUDE, AgentSettings(), ComputeProfile())
    assert "summarize.py" in text and "--begin" in text and "claude" not in text
    plain = schedules.script(schedules.Schedule(name="x", task="hi"), catalog.CLAUDE, AgentSettings(),
                             ComputeProfile())
    assert "summarize.py" not in plain
    st = schedules.parse_list("@@SCHED\n" + json.dumps({"name": "backup-check", "runner": "backup"}) + "\n")
    assert st[0].schedule.runner == "backup"


def test_home_is_found_by_kind_or_by_an_older_summary_label():
    assert Destination("/home/jdoe", "Home", kind="home").home
    assert Destination("/home/jdoe", "Home").home  # saved by an older version: no kind
    assert not Destination("/project/mygroup/jdoe", "Project", kind="project").home
    assert [storage.Storage(label, 1).kind for label in ("Home", "mygroup project", "mygroup scratch", "work")] == \
        ["home", "project", "scratch", ""]


def test_the_demo_shows_the_fixtures():
    text = (Path(__file__).parents[2] / "app/src/demo/backup_data.ts").read_text()
    found = dict(re.findall(r"^export const (\w+): \w+ = (.*)$", text, re.M))
    assert {k: json.loads(v) for k, v in found.items()} == {n: fixture(f"{n}.json")
                                                             for n in ("summary", "plan", "result")}


def test_a_record_with_an_empty_path_keeps_the_next_ones_in_step():
    """find prints the start folder itself with an empty %P (a link given as the place to scan): that record still
    takes its own path item, so the records after it pair as they are."""
    def head(kind="f", target=""):
        return "\x1f".join(["1", "2", "3", "4", "10", "8", "1", kind, target])
    stream = io.BytesIO("\0".join([head("l", "/elsewhere"), "", head(), "a/b.csv", head(), "c.txt", ""]).encode())
    got = [(f[7], path) for f, path in summarize.entries(stream)]
    assert got == [("l", ""), ("f", "a/b.csv"), ("f", "c.txt")]


# -- whether the search went through all of scratch -----------------------------------------------------------------

@pytest.mark.parametrize("code, said, unseen, unread", [
    ("0", [], "", []),
    ("1", ["find: '/s/me/a b\\n\\'x\\303\\251': Permission denied"], "", [["a b\n'x\u00e9", "Permission denied"]]),
    ("1", ["find: \u2018/s/me/shut\u2019: Permission denied"], "", [["shut", "Permission denied"]]),  # an older job's
    ("1", ["find: '/s/me/x': Input/output error", "find: '/s/me/went': No such file or directory"], "",
     [["x", "Input/output error"]]),
    ("1", ["find: '/s/me/went': No such file or directory"], "", []),
    ("1", [], "stopped", []),  # it says nothing: its errors could not be kept
    ("1", ["find: '/s/me': Permission denied"], "stopped", []),
    ("1", ["find: '/s/me/': No such file or directory"], "stopped", []),
    ("1", ["find: '/s/meow/a': Permission denied"], "stopped", []),
    ("1", ["find: '/s/me/a': Permission denied", "find: write error"], "stopped", [["a", "Permission denied"]]),
    ("124", ["find: '/s/me/a': Permission denied"], "time", [["a", "Permission denied"]]),
    # lfs find's words aren't known to say whether it went on; what they name is told
    ("91", ["lfs find: cannot open /s/me/a b: Permission denied (13)"] * 3, "stopped",
     [["a b", "Permission denied (13)"]]),
    ("91", ["error: find: '/s/me/c': failed: Permission denied"], "stopped", [["c", "Permission denied"]]),
    ("91", ["lfs find: /s/me: Permission denied", "lfs find: /s/meow/a: Permission denied"], "stopped", []),
    ("125", [], "stopped", []), ("127", ["timeout: failed to run command 'find'"], "stopped", []),
    ("137", [], "stopped", []), ("running", [], "stopped", []), ("", [], "stopped", []),
])
def test_a_search_is_whole_only_when_that_is_known(code, said, unseen, unread):
    lines = [s.encode() + b"\n" for s in said]
    assert summarize.judge(code, lines, "/s/me/") == (unseen, unread, len(unread))


def test_the_places_that_could_not_be_read_are_all_counted_and_the_first_named():
    lines = [b"find: '/s/me/%d': Permission denied\n" % i for i in range(1000)]
    unseen, places, count = summarize.judge("1", lines, "/s/me")
    assert (unseen, len(places), count) == ("", summarize.UNREAD_SHOWN, 1000)


def test_the_clusters_paths_are_read_the_same_on_every_system(monkeypatch):
    """The app reads what an earlier version's scan said on your own computer: Windows has other paths there."""
    said = [b"find: '/s/me/a/b': Permission denied\n", b"find: '/s/me/a/../c': Permission denied\n"]
    with monkeypatch.context() as m:
        m.setattr(summarize.os, "path", ntpath)
        got = summarize.judge("1", said, "/s/me/")
    assert got == ("", [["a/b", "Permission denied"], ["c", "Permission denied"]], 2)


def test_a_scan_that_kept_nothing_of_its_search_is_not_whole(tmp_path):
    assert summarize.ended(str(tmp_path), "/s/me")[0] == "stopped"
    (tmp_path / "find.rc").write_text("0\n")
    assert summarize.ended(str(tmp_path), "/s/me")[0] == "stopped"  # nor what it said
    (tmp_path / "find.err").touch()
    assert summarize.ended(str(tmp_path), "/s/me")[0] == ""


@pytest.mark.parametrize("mounts, disks", [
    ({"/": 1}, []),
    ({"/": 1, "/s": 5, "/s/me/a\\040b": 2, "/s/me/a\\040b/in": 3, "/s/meow": 4}, ["a b"]),  # one in another
    ({"/": 1, "/s/me/again": 5}, []),  # the same disk: find goes in
    ({"/s/me": 5, "/s/me/again": 5, "/s/me/root": 1}, ["root"]),
    ({"/s/me/went": FileNotFoundError, "/s/me/dead": OSError, "/s/me/shut": PermissionError}, ["dead", "shut"]),
    ({"/s/me/.snapshot/day": 2, "/s/me/z": 2, "/s/me/z-b": 3}, ["z", "z-b"]),
    ({"/s/me/caf\\303\\251": 2, "/s/me/x\\012y": 3}, ["caf\u00e9", "x\ny"]),
])
def test_other_disks_in_scratch_are_found(monkeypatch, mounts, disks):
    monkeypatch.setattr(posixpath, "realpath", lambda p: "/s/me")  # a link leads there
    monkeypatch.setattr(summarize.os, "path", posixpath)  # as on the cluster, on Windows too
    devices = {summarize.unescaped(at.encode()): dev for at, dev in mounts.items()}

    def device(path):
        dev = devices.get(path, 5)
        if not isinstance(dev, int):
            raise dev()
        return dev
    table = [f"30 1 8:1 / {at} rw - ext4 /dev/x rw\n".encode() for at in mounts]
    assert [summarize.shown(p) for p in summarize.other_disks("/link", table, device)] == disks


@pytest.mark.parametrize("progress, code, partial", [
    ({"unseen": ""}, "1", False), ({"unseen": "stopped"}, "0", True), ({"unseen": "time"}, "124", True),
    ({}, "0", False), ({}, "1", False), ({}, "124", True), ({}, "137", True), ({}, "", True)])
def test_the_list_of_scans_says_which_are_not_whole(progress, code, partial):
    rec = "\x1f".join([json.dumps({"id": "x"}), "done", json.dumps(progress), code, "", "1", ""]) + scan.SEP
    [row] = scan.parse_list(rec)
    assert row["partial"] is partial
    assert row["detail"] == ("The check did not see all of scratch" if partial else "Done")
    [runs] = scan.parse_list(rec.replace("\x1fdone\x1f", "\x1fscanning\x1f"))
    assert runs["partial"] is False


@pytest.mark.parametrize("unseen, unread", [("", 0), ("time", 0), ("stopped", 3), ("old", 0), ("", 2)])
def test_a_copys_job_says_all_only_for_a_whole_scan(unseen, unread):
    said = copy._not_seen(unseen, unread)
    assert bool(said) == bool(unseen or unread) and (str(unread) in said) == bool(unread)
    script = copy.script("copy", "20261222-120000-abcd", "/s/me", "/p/from-scratch", "", "h", ComputeProfile(),
                         unseen=unseen, unread=unread)
    assert f'"$VERIFIED" {unseen or chr(39) * 2} {unread} ||' in script


def test_a_copy_of_an_earlier_version_did_not_note_what_its_scan_saw():
    old = copy.parse_result('{"copied_files": 3, "verified": "checksum"}')
    assert old.unseen is None and copy.parse_result('{"verified": "checksum", "unseen": ""}').unseen == ""
