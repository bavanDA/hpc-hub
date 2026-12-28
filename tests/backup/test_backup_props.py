"""Backup rules as properties over random scans: what the copy job's file list (listfilter.py) may hold, which rsync
options can ever reach the copy, and progress caught half written. Expected behavior: hpc_hub/backup/copy.py's
promise ("nothing that deletes or follows links, a newer file in project is never overwritten"), listfilter.py's
("Files changed in the last 30 minutes wait"), en.json backend.backup.why.checkpoint ("Old checkpoints. The newest
one is kept."), and plans/feature-test-plan.md A18 ("files with newline names", "never deletes" as a property)."""

import json
import os
import random
import sys

import pytest

from hpc_hub.backup import copy, listfilter
from tests.helpers import CASES, random_text

NOW = 1_800_000_000
DAY = 86400


def scratch_tree(tmp, rng, n):
    """n files in scratch with odd names (newline, \\x1f, bytes that aren't UTF-8), old or just written."""
    scratch = tmp / "scratch"
    scratch.mkdir()
    files = []
    for i in range(n):
        name = f"f{i}" + random_text(rng, 6, chars="ab \n\t\u00e9\x1f*?[") + rng.choice(["", ".ckpt", ".out"])
        raw = os.fsencode(name) + (b"\xff\xfe" if rng.random() < 0.2 else b"")
        folder = rng.choice(["runs/a", "runs/b", "data"])
        (scratch / folder).mkdir(parents=True, exist_ok=True)
        path = os.fsencode(folder) + b"/" + raw
        full = os.path.join(os.fsencode(scratch), path)
        with open(full, "wb") as fh:
            fh.write(b"x")
        mtime = NOW - rng.choice([60, 600, 2 * DAY, 40 * DAY])
        os.utime(full, (mtime, mtime))
        files.append({"path": os.fsdecode(path), "folder": folder, "cls": rng.choice(["checkpoint", "results"]),
                      "size": rng.randint(1, 10 ** 9), "left": rng.choice(["", "3", "10", "30"]), "mtime": mtime})
    return scratch, files


def write_inputs(out, files, rules, horizon, scope):
    out.mkdir()
    with open(out / "files.list0", "wb") as fh:
        for f in files:
            rec = "\x1f".join([f["cls"], str(f["size"]), f["left"], str(f["mtime"]), "f", f["path"]])
            fh.write(os.fsencode(rec) + b"\0")
    (out / "rules.json").write_text(json.dumps({"hash": "abc123", "horizon": horizon, "scope": scope,
                                                "rules": rules}))


def listed(out, name):
    data = (out / name).read_bytes()
    names = [os.fsdecode(p) for p in data.split(b"\0") if p]
    assert all(n.startswith("/") for n in names)  # rsync passes over a line that begins with # or ;
    return [n[1:] for n in names]


@pytest.mark.skipif(sys.platform != "linux", reason="the copy's file list is made on the cluster, which runs Linux "
                    "(macOS and Windows refuse some of its names)")
def test_the_copy_list_holds_only_what_the_plan_keeps_and_never_a_busy_file(tmp_path):
    rng = random.Random(1801)
    for case in range(40):
        root = tmp_path / str(case)
        root.mkdir()
        scratch, files = scratch_tree(root, rng, rng.randint(1, 25))
        rules = [{"folder": folder, "class": cls, "keep": rng.random() < 0.5,
                  "except_newest": rng.choice([0, 1, 2]), "to": rng.choice(["project", "home"])}
                 for folder in ("runs/a", "runs/b", "data") for cls in ("checkpoint", "results")]
        horizon, scope = rng.choice([7, 14]), rng.choice(["at_risk", "everything"])
        out = root / "work"
        write_inputs(out, files, rules, horizon, scope)
        listfilter.main(str(scratch), str(out), NOW)
        project, home = listed(out, "copy.list0"), listed(out, "copy-home.list0")
        assert len(project) == len(set(project)) and not set(project) & set(home), case
        by_path = {f["path"]: f for f in files}
        assert set(project) | set(home) <= set(by_path), case  # names come back byte for byte
        summary = json.loads((out / "filter.json").read_text())
        for path in project + home:
            f = by_path[path]
            rule = next(r for r in rules if r["folder"] == f["folder"] and r["class"] == f["cls"])
            assert path in (project if rule["to"] == "project" else home), (case, path)
            assert NOW - f["mtime"] >= listfilter.BUSY_SECONDS, (case, path)  # a job may still be writing it
            if scope == "at_risk":
                assert f["left"] != "" and int(f["left"]) <= horizon, (case, path)
            if not rule["keep"]:  # left out, but the newest except_newest of its kind go anyway
                group = [g for g in files if g["folder"] == f["folder"] and g["cls"] == f["cls"]
                         and (scope == "everything" or (g["left"] != "" and int(g["left"]) <= horizon))]
                newest = sorted(group, key=lambda g: (g["mtime"], g["path"]), reverse=True)[:rule["except_newest"]]
                assert f in newest, (case, path)
        assert summary["files"] == len(project) + len(home), case
        assert summary["bytes"] == sum(by_path[p]["size"] for p in project + home), case
        assert summary["hash"] == "abc123" and set(summary["busy"]) <= set(by_path), case


@pytest.mark.skipif(sys.platform != "linux", reason="the scan runs on the cluster's Linux, with names macOS and "
                    "Windows refuse")
def test_a_file_gone_since_the_scan_is_left_out_not_an_error(tmp_path):
    rng = random.Random(1802)
    scratch, files = scratch_tree(tmp_path, rng, 3)
    for f in files:
        f["left"], f["mtime"] = "1", NOW - 2 * DAY
        os.utime(os.path.join(os.fsencode(scratch), os.fsencode(f["path"])), (f["mtime"], f["mtime"]))
    os.unlink(os.path.join(os.fsencode(scratch), os.fsencode(files[0]["path"])))
    rules = [{"folder": d, "class": c, "keep": True, "except_newest": 0} for d in ("runs/a", "runs/b", "data")
             for c in ("checkpoint", "results")]
    write_inputs(tmp_path / "work", files, rules, 14, "at_risk")
    listfilter.main(str(scratch), str(tmp_path / "work"), NOW)
    assert sorted(listed(tmp_path / "work", "copy.list0")) == sorted(f["path"] for f in files[1:])


OPTIONS = sorted(copy.ALLOWED) + list(copy.FORBIDDEN) + [
    "-rL", "-Lr", "-rlpt", "-av", "--delete-excluded", "--delete-before", "--del", "--copy-links=yes",
    "--remove-source-files", "--chmod=u+w", "--rsh=ssh", "-e", "--backup-dir=/d/.hpc-hub-replaced/x",
    "--files-from=copy.list0", "--existing", "--ignore-existing", "-u", "--max-delete=0", "-z", "--force"]
DELETES_OR_FOLLOWS = ("--del", "--remove-s", "-L", "--copy-", "-k", "--inplace", "--append", "-a", "--archive",
                      "--chmod", "--chown", "-o", "-g", "--force")


def test_no_option_that_deletes_follows_links_or_changes_owners_gets_past_check_flags():
    """copy.py: 'rsync only gets flags from check_flags: nothing that deletes or follows links'. Combined short
    options (-rL) are not on the allow list either, so they can't smuggle -L in."""
    rng = random.Random(1803)
    for case in range(CASES * 3):
        opts = [rng.choice(OPTIONS) for _ in range(rng.randint(1, 6))]
        try:
            copy.check_flags(["rsync", *opts, "/scratch/jdoe/", "/project/jdoe/from-scratch/"])
        except ValueError:
            assert any(o not in copy.ALLOWED and not o.startswith(copy.ALLOWED_PREFIX) for o in opts), (case, opts)
            continue
        for o in opts:
            assert not o.startswith(DELETES_OR_FOLLOWS), (case, o)
            assert not (o.startswith("-") and not o.startswith("--") and len(o) > 2), (case, o)


def test_the_copy_never_overwrites_a_newer_file_and_keeps_what_it_replaces():
    """copy.py: '--update' (a newer file in project is never overwritten) and '--backup' into .hpc-hub-replaced
    for the copy, and the check after it reads, never writes (-n)."""
    for checksum in (False, True):
        c = copy.rsync_argv("copy", "copy.list0", "/s", "/d", checksum=checksum, stamp="20261219")
        assert {"--update", "--backup", "-l"} <= set(c) and "--backup-dir=/d/.hpc-hub-replaced/20261219" in c
        for kind in ("dry", "check"):
            a = copy.rsync_argv(kind, "copy.list0", "/s", "/d", checksum=checksum)
            assert "-n" in a and "--update" in a and not any(o.startswith("--backup") for o in a)


GOOD = ("copying\x1f      1,234,567,890  42%   10.00MB/s    0:12:34 (xfr#120, to-chk=380/500)\r"
        "\x1f" + json.dumps({"files": 500, "bytes": 3_000_000_000}) + "\x1f2\x1f")


def test_progress_caught_half_written_reads_without_an_error():
    """copy.parse_progress: progress is read while the job writes it ('caught mid-write; the next look reads it
    whole'): every cut-off copy of a real progress text reads as a known state with no exception."""
    for cut in range(len(GOOD) + 1):
        p = copy.parse_progress(GOOD[:cut])
        assert p.state in copy.STATES and isinstance(p.detail, str), cut
        assert 0 <= p.done_bytes <= 1_234_567_890 and p.resubmits in (0, 2), cut
    whole = copy.parse_progress(GOOD)
    assert (whole.state, whole.done_bytes, whole.files_total) == ("copying", 1_234_567_890, 500)
