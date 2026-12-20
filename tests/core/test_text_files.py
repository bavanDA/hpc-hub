"""The Files, Projects, Backup and Globus messages come from the words file by key (core/text.py), so the app can
say them in its language. Made-up names and paths only."""

import pytest

from hpc_hub.api.methods import files_copy, projects, projects_copy
from hpc_hub.backup import copy as backup_copy
from hpc_hub.backup import plan, remind, scan
from hpc_hub.backup.model import Destination, Progress
from hpc_hub.core import text
from hpc_hub.core.text import Text, t
from hpc_hub.files import remote_fs, transfer
from hpc_hub.files.status import size_text, task_line
from hpc_hub.globus import api as globus
from hpc_hub.globus.api import TaskInfo


def keyed(said, key: str) -> Text:
    assert isinstance(said, Text) and said.key == key, (said, getattr(said, "key", None))
    return said


def test_a_files_error_is_raised_with_its_key():
    with pytest.raises(remote_fs.FsError) as e:
        remote_fs.zip_many_command(["/home/jdoe/a.txt", "/scratch/jdoe/b.txt"], "both")
    said = keyed(text.message(e.value), "backend.files.pickFromOneFolder")
    assert said == "Pick files and folders from one folder"
    assert text.wire({"error": said}) == {"error": {"$t": "backend.files.pickFromOneFolder",
                                                    "en": "Pick files and folders from one folder"}}


def test_why_a_move_stayed_put_names_the_file_in_a_slot():
    class Ssh:
        def run(self, command, timeout=60, fast=None):
            import subprocess
            return subprocess.CompletedProcess(command, 0, "taken\0a.txt\0inside\0data\0", "")

    why = remote_fs.move(Ssh(), ["/home/jdoe/a.txt", "/home/jdoe/data"], "/home/jdoe/data/in")
    assert why == ["a.txt is already there", "data can't go inside itself"]
    assert text.wire(why[0]) == {"$t": "backend.files.alreadyThere", "en": "a.txt is already there",
                                 "v": {"name": "a.txt"}}
    keyed(why[1], "backend.files.cantGoInside")


def test_counts_pick_one_or_other():
    assert size_text(1) == "1 byte" and size_text(999) == "999 bytes"
    one, four = task_line(TaskInfo("SUCCEEDED", 5000, 1, 1, 0, "")), task_line(TaskInfo("SUCCEEDED", 5000, 4, 4, 0, ""))
    assert one == "Done · 5.0 kB · 1 file" and four == "Done · 5.0 kB · 4 files"
    assert text.wire(four) == {"$t": "backend.files.globusDone", "en": "Done · 5.0 kB · 4 files", "n": 4,
                               "v": {"size": "5.0 kB"}}
    line = task_line(TaskInfo("ACTIVE", 2000, 1, 4, 1500.5, ""))
    assert line == "Copying · 2.0 kB · 1 of 4 files · 1.5 kB/s"
    assert keyed(line.values["what"], "backend.files.copying")  # the inner word keeps its key too


def test_a_failed_copy_keeps_both_keys_and_says_it_was_not_cancelled(monkeypatch):
    monkeypatch.setattr(files_copy, "emit", lambda x: None)
    x = files_copy.Transfer("ab12", "data: alpha → beta:/scratch/jdoe", "laptop")
    keyed(x.status, "backend.files.starting")

    def fails(_):
        raise transfer.TransferError(t("backend.files.readingSourceFailed"))
    files_copy._run(x, fails)
    row = text.wire(x.json())
    assert row["status"] == {"$t": "backend.files.failed", "en": "Failed: Reading source failed",
                             "v": {"error": {"$t": "backend.files.readingSourceFailed",
                                             "en": "Reading source failed"}}}
    assert row["finished"] and not row["cancelled"] and not row["cancelling"]


def test_the_app_knows_a_cancel_by_a_flag_not_by_the_words(monkeypatch):
    """The words come in the app's language, so "Cancelled" can't be compared there."""
    monkeypatch.setattr(files_copy, "emit", lambda x: None)
    x = files_copy.Transfer("ab12", "data", "laptop")
    x.progress.cancelled.set()
    assert x.json()["cancelling"] and not x.json()["cancelled"]

    def stopped(_):
        raise RuntimeError(t("backend.files.cancelled"))
    files_copy._run(x, stopped)
    row = x.json()
    assert row["cancelled"] and not row["cancelling"] and keyed(row["status"], "backend.files.cancelled")
    later = files_copy.Transfer("cd34", "data", "globus")  # cancelled elsewhere: Globus said so
    later.progress.error, later.progress.finished = t("backend.files.cancelled"), True
    assert later.json()["cancelled"]


def test_a_project_message_names_its_values(monkeypatch):
    with pytest.raises(ValueError) as e:
        projects._valid("", "/home/jdoe/thesis")
    keyed(text.message(e.value), "backend.projects.giveName")
    with pytest.raises(ValueError) as e:
        projects._find([], "alpha:/home/jdoe/thesis")
    assert text.wire(text.message(e.value)) == {"$t": "backend.projects.noProject",
                                                "en": "No project alpha:/home/jdoe/thesis",
                                                "v": {"id": "alpha:/home/jdoe/thesis"}}


def test_what_globus_still_needs_is_one_text_of_keyed_parts():
    parts = [t("backend.projects.globusAppId"), t("backend.projects.signingIn"),
             t("backend.projects.globusCollectionFor", cluster="Beta")]
    said = t("backend.projects.globusNeeds", missing=projects_copy.listed(parts))
    assert said == ("Globus needs your Globus app id, signing in, a Globus collection for Beta. Set it up on the "
                    "Globus page")
    missing = text.wire(said)["v"]["missing"]
    assert missing["$t"] == "backend.projects.list" and missing["v"]["first"]["$t"] == "backend.projects.globusAppId"
    assert projects_copy.listed([]) == ""


def test_globus_sign_in_wants_come_with_their_keys():
    keyed(text.message(globus.ConsentRequired(["scope"])), "backend.globus.needsPermission")
    one = text.message(globus.SessionRequired(["example.edu"]))
    assert keyed(one, "backend.globus.signInWith") == "Sign in with your example.edu account"
    two = text.message(globus.SessionRequired(["a.edu", "b.edu"]))
    assert keyed(two, "backend.globus.signInWithEither") == "Sign in with your a.edu or b.edu account"


def test_the_scratch_alert_counts_files_and_days():
    title, said = remind.message("Alpha", {"files": 1, "bytes": 3 * 1024 ** 3, "soonest_days": 1})
    keyed(title, "backend.backup.alertTitle")
    assert keyed(said, "backend.backup.alertText") == "1 file in scratch will be deleted tomorrow. 3 GB."
    _, many = remind.message("Alpha", {"files": 1200, "bytes": 0, "soonest_days": 5})
    assert many == "1200 files in scratch will be deleted in 5 days. 0 GB."  # the app writes 1,200
    when = text.wire(many)["v"]["when"]
    assert text.wire(many)["n"] == 1200 and (when["$t"], when["en"], when["n"]) == ("backend.backup.inDays",
                                                                                    "in 5 days", 5)


def test_backup_plan_and_progress_lines_have_keys():
    dest = Destination(path="/project/ab12", label="Project", used_gb=1, quota_gb=1000, files=90, file_limit=100)
    space = plan.space(dest, 0, 20)
    assert keyed(space.warn, "backend.backup.tooManyFiles") == "This adds 20 files. Project allows 100 and has 90."
    with pytest.raises(ValueError) as e:
        plan.check_dest("/scratch/jdoe/from-scratch", [dest], "/scratch/jdoe")
    keyed(text.message(e.value), "backend.backup.destOnly")
    keyed(scan.detail("starting", {}), "backend.backup.waitingForNode")
    assert scan.detail("scanning", {"checked": 5, "expected": 1}) == "Checked 5 of about 1 file"
    copying = backup_copy.detail(Progress(state="copying", done_bytes=2 * 1024 ** 3, eta_s=0))
    assert keyed(copying, "backend.backup.gbDone") == "2.0 GB done"
    keyed(backup_copy.detail(Progress(state="cancelled")), "backend.backup.copyStopped")
