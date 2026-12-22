"""Jobs, terminals, agents and the code editor say what they say by key (hpc_hub/locales/en.json, backend.*), so the
app can put it in its language: each message is a Text that goes to the app as {"$t": key, ...}, its English the
same as before. Made-up clusters, people and jobs only."""

import json
import re
from pathlib import Path

import pytest

from hpc_hub.agents import catalog, chat_view, permissions, research, schedules
from hpc_hub.agents.lock import activity
from hpc_hub.api import server as rpc
from hpc_hub.api.methods import jobs as job_methods
from hpc_hub.api.methods import schedules as schedule_methods
from hpc_hub.api.methods import terminals  # noqa: F401 - its methods, for the rpc call below
from hpc_hub.code import asks, edit
from hpc_hub.compute import desktop_job, job_text, limits, slurm_args
from hpc_hub.compute.jobs import JobInfo
from hpc_hub.compute.slurm import SlurmError
from hpc_hub.core import text
from hpc_hub.core.config import ComputeProfile
from hpc_hub.core.text import Text
from tests.compute.test_limits import WULVER
from tests.core.test_text import without_mutants

ROOT = Path(__file__).resolve().parents[2]


def said(x) -> dict:
    assert isinstance(x, Text), f"plain text, not a Text: {x!r}"
    return x.wire()


def test_a_job_profile_with_two_problems_says_both_each_by_key():
    with pytest.raises(SlurmError) as e:
        slurm_args.checked(ComputeProfile(cpus=0, mem_gb=8, time="soon"))
    got = said(text.message(e.value))
    assert str(e.value) == "Cores must be at least 1; Time must look like 04:00:00 or 1-00:00:00"  # as before
    assert got["$t"] == "backend.compute.joinSemicolon"
    assert got["v"]["first"]["$t"] == "backend.compute.coresAtLeast1"
    assert got["v"]["rest"]["$t"] == "backend.compute.timeFormat"


def test_a_waiting_job_and_its_details_come_by_key_with_ids_the_app_goes_by():
    reason = job_text.reason_text("(QOSMaxJobsPerUserLimit)")
    assert said(reason) == {"$t": "backend.jobs.reason.jobLimit", "en": "Waiting: one of your jobs must end first"}
    assert said(job_text.reason_text("(SomethingNew)"))["v"] == {"reason": "SomethingNew"}
    assert said(job_text.duration_text(93600)) == {
        "$t": "backend.compute.duration.two", "en": "1 day 2 h",
        "v": {"a": {"$t": "backend.compute.duration.days", "en": "1 day", "v": {}, "n": 1},
              "b": {"$t": "backend.compute.duration.hours", "en": "2 h", "v": {"h": 2}}}}
    groups = job_text.detail_groups({"State": "FAILED", "Elapsed": "01:30:00", "Timelimit": "04:00:00",
                                     "WorkDir": "/home/jdoe", "ExitCode": "2:0"})
    assert [g["id"] for g in groups] == ["status", "resources", "files"]
    status = {r["id"]: r for r in groups[0]["rows"]}
    assert said(groups[0]["title"])["$t"] == "backend.jobs.details.group.status"
    assert said(status["state"]["value"])["$t"] == "backend.jobs.state.failed"
    assert said(status["exitCode"]["value"]) == {"$t": "backend.jobs.exit.error", "v": {"code": "2"},
                                                 "en": "2, the program reported an error"}
    assert groups[2]["rows"][0]["id"] == "workFolder" and groups[2]["rows"][0]["label"] == "Work folder"


def test_a_free_job_says_free_by_key():
    j = JobInfo("4242", "train", "jdoe", "general", "RUNNING", "1:00:00", "4:00:00", "8", "16G", "n0042", "free")
    j.factor = 0
    assert said(job_methods.su_text(j)) == {"$t": "backend.jobs.free", "en": "free"}


def test_a_queue_that_refuses_the_priority_says_why_by_key():
    lim = limits.parse(WULVER)
    lim.rules = {"debug": {"AllowQos": "debug"}, "general": {}}
    got = said(lim.refused_qos("debug", "low"))
    assert got == {"$t": "backend.compute.queueTakesPriority", "en": "The debug queue takes priority debug, not low.",
                   "v": {"queue": "debug", "choices": "debug", "qos": "low"}}
    _, note = lim.fit(ComputeProfile(time="5-00:00:00", partition="general", qos="standard"))
    assert said(note)["$t"] == "backend.compute.timeCut"
    assert note == "Time cut from 5 days to 3 days (QoS standard limit)"  # the English as before


def test_a_bad_paste_is_refused_by_key_over_rpc():
    out: list[str] = []

    class Out:
        def write(self, line):
            out.append(line)

        def flush(self):
            pass

    rpc.Server(out=Out())._call({"id": 7, "method": "terminals.paste_image",
                                 "params": {"cluster": "wulver", "data": "", "kind": "image/bmp"}})
    error = json.loads(out[-1])["error"]["message"]
    assert error == {"$t": "backend.terminals.notAnImage",
                     "en": "Not an image HPC Hub can paste (PNG, JPEG, GIF or WebP)"}


def test_chat_notes_and_questions_come_by_key():
    got = chat_view.events([{"type": "system", "subtype": "compact_boundary", "uuid": "c1"}])
    assert said(got[0]["text"]) == {"$t": "backend.chat.compacted", "en": "The conversation was compacted"}
    screen = chat_view.parse_screen("\n".join(["Security notes:", "  Claude can make mistakes",
                                               "Press Enter to continue"]))
    assert said(screen["ask"]["options"][0]["label"])["$t"] == "backend.chat.continue"


def test_schedules_say_when_and_what_to_fix_by_key():
    sc = schedules.Schedule("nightly", "claude", "~", "tidy", "02:00", [1, 3])
    got = said(sc.when)
    assert sc.when == "Mon, Wed at 02:00" and got["$t"] == "backend.schedules.onDays"
    assert got["v"]["days"]["v"]["first"]["$t"] == "backend.schedules.day.mon"
    with pytest.raises(ValueError) as e:
        schedule_methods.clean({"name": "nightly", "task": "tidy", "time": "2am"})
    assert said(text.message(e.value))["$t"] == "backend.schedules.timeFormat"


def test_the_code_editor_and_asks_say_why_by_key():
    *_, reason = edit.decode(b"\0\1", 2, 100, True)
    assert said(reason) == {"$t": "backend.code.notText", "en": "Not a text file"}
    assert said(asks.detail("running", "Claude", "/home/jdoe/train.py")) == {
        "$t": "backend.code.ask.reading", "en": "Claude is reading train.py",
        "v": {"agent": "Claude", "file": "train.py"}}


def test_the_desktop_lock_and_tools_say_it_by_key():
    gone = desktop_job.status("4242", "@@state \n@@end\n")["problem"]
    assert said(gone)["v"]["why"]["$t"] == "backend.desktop.jobGone"
    assert said(activity.activity("2026-10-24 09:12:03 wrong code 2 of 3 in main")) == {
        "$t": "backend.agents.lock.line", "en": "Oct 24, 09:12 · Wrong code, 2 of 3",
        "v": {"month": {"$t": "backend.dates.month.oct", "en": "Oct"}, "day": 24, "clock": "09:12",
              "what": {"$t": "backend.agents.lock.wrongCode", "en": "Wrong code, 2 of 3", "v": {"a": "2", "b": "3"}}}}
    assert said(research.token_error("HTTP 401: Bad credentials"))["$t"] == "backend.research.tokenRefused"


@pytest.mark.source_scan
def test_every_key_made_from_parts_is_in_the_words_file():
    """The keys built at run time (a reason, a state, a row, a day) aren't seen by test_text's scan of t("...")."""
    keys = ([f"backend.jobs.reason.{k}" for _, k in job_text.REASONS]
            + [f"backend.jobs.state.{k}" for k in job_text.STATES.values()]
            + [f"backend.schedules.day.{k}" for k in schedules.DAY_KEYS]
            + [lay.stays for lay in research.LAYOUTS.values()]
            + [f"backend.agents.lock.{k}" for _, k in activity._EVENTS]
            + [f"backend.compute.invalidChars.{k}" for k in ("queue", "account", "billing", "gpuType")]
            + [f"backend.dates.month.{k}" for k in job_text.MONTHS]
            + [f"backend.schedules.preset.{role}" for role, _ in schedules.PRESETS]
            + [f"backend.agents.permissions.group.{g}.title" for g, _ in permissions.GROUPS]
            + [f"backend.agents.permissions.group.{g}.note" for g in permissions.NOTED]
            + [f"backend.agents.permissions.ask.{k}" for k in permissions.ASK_WORDS.values()])
    source = without_mutants((ROOT / "hpc_hub" / "compute" / "job_text.py").read_text(encoding="utf-8"))
    groups = ("status", "resources", "files")
    keys += [f"backend.jobs.details.group.{g}" for g in groups]
    keys += [f"backend.jobs.details.row.{k}" for k in re.findall(r'^\s+\("(\w+)", ', source, re.M)
             if k not in groups and k[0].islower()]
    keys += ["backend.jobs.details.row.ends", "backend.jobs.details.row.ended"]
    missing = [k for k in keys if text.lookup(k) is None]
    assert not missing, missing


def test_the_new_words_follow_the_wording_rules():
    words = json.loads((ROOT / "hpc_hub" / "locales" / "en.json").read_text(encoding="utf-8"))["backend"]
    areas = ("jobs", "compute", "terminals", "agents", "chat", "skills", "research", "code", "schedules", "vscode",
             "desktop")

    def every(tree):
        for v in tree.values():
            yield from every(v) if isinstance(v, dict) else [v]

    for area in areas:
        for s in every(words[area]):
            assert not re.search("[–—]", s) and s == s.strip() and "  " not in s, s


def test_lists_of_names_are_ids_with_words_by_key():
    """Permission groups, schedule presets and days, agent options and dates: the app compares the id and shows the
    words in its language."""
    group = permissions.group_json("jobs", ["squeue"])
    assert group["id"] == "jobs" and group["title"] == "Jobs" and said(group["title"])["$t"].endswith("jobs.title")
    assert permissions.group_json("latex", [])["note"] == ""
    assert said(permissions.ask_label("force_push")) == {"$t": "backend.agents.permissions.ask.forcePush",
                                                         "en": "Force push"}
    model = catalog.CLAUDE.options[0]
    assert model.label == "Model" and said(model.label)["$t"] == "backend.agents.option.model"
    assert model.choices[0] == ("", "Default") and said(model.choices[0][1])["$t"] == "backend.agents.choice.default"
    assert ("opus", "Opus 5.6") in model.choices  # a model's name stays as its maker writes it
    assert said(catalog.CLAUDE.remote_label)["$t"] == "backend.agents.remote.remoteControl"
    when = said(job_text.date_text("2026-10-24T09:31:05"))
    assert when["en"] == "Oct 24, 09:31" and when["v"]["month"]["$t"] == "backend.dates.month.oct"


def test_a_node_size_is_said_by_parts_each_by_key():
    """ComputeProfile.summary() ("4 cores · 16 GB · 4 h") is the card's line while a node is asked for."""
    size = ComputeProfile(cpus=1, mem_gb=16, time="1-12:30:00")
    got = said(size.summary())
    assert size.summary() == "1 core · 16 GB · 1 d 12 h 30 min"  # as before
    assert got["$t"] == "backend.compute.size"
    assert got["v"]["cores"] == {"$t": "backend.compute.cores", "en": "1 core", "v": {}, "n": 1}
    assert got["v"]["memory"]["$t"] == "backend.compute.memoryGb" and got["v"]["memory"]["v"] == {"gb": 16}
    assert got["v"]["time"]["$t"] == "backend.compute.duration.three"
    gpu = said(ComputeProfile(gpus=2, gpu_type="h100").summary())
    assert gpu["$t"] == "backend.compute.sizeGpu" and gpu["v"]["gpu"]["$t"] == "backend.compute.gpuCount"
    assert ComputeProfile(time="x").summary() == "2 cores · 16 GB · x"  # a time it can't read, as it is
