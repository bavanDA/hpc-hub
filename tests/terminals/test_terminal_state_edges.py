"""Terminals' state when the cluster's side is odd: saved tabs and marks files of every JSON shape, tmux listings
with any label or folder, a node that didn't answer while its job runs, and the monitor bar on a host without
/proc/net/dev or with no disks. Seeded random cases, the same on every run."""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.terminals import marks, monitor, tmux
from hpc_hub.terminals import workspace as ws
from tests.helpers import CASES, GNU_PATH, random_text


def json_value(rng: random.Random, depth: int = 0):
    """A JSON value of any shape, with the keys the tabs file uses (finite numbers only: JSON has no other)."""
    r = rng.random()
    if depth > 3 or r < 0.35:
        return rng.choice([None, True, False, 0, -1, 7, 2 ** 40, 1.5, "", "live", "gone", "ended", "x" * 300,
                           "hpchub-term-1-ab", "12345", "a\nb", "\u00e9\U0001f642"])
    if r < 0.7:
        keys = [*ws.FIELDS, "state", "ended", "tabs", "jobs", "updated", "by", "version", "marks", "id", "end"]
        return {rng.choice(keys): json_value(rng, depth + 1) for _ in range(rng.randint(0, 6))}
    return [json_value(rng, depth + 1) for _ in range(rng.randint(0, 5))]


def test_a_saved_tabs_file_of_any_shape_with_lists_where_lists_go_reads_or_says_it_cant():
    """workspace.parse: "ValueError when it can't be read: the caller keeps a copy before anything writes over it"
    (2026-12-07, a torn file became empty). Whatever it reads is a workspace the app can show."""
    rng = random.Random(21)
    for case in range(CASES):
        data = json_value(rng)
        if isinstance(data, dict) and not isinstance(data.get("tabs"), (list, dict, str, type(None))):
            data["tabs"] = [data["tabs"]]  # the next test
        text = json.dumps(data)
        try:
            got = ws.parse(text)
        except ValueError:
            continue
        assert set(got) == {"version", "updated", "by", "tabs", "jobs"}, text
        assert all(set(x) == {*ws.FIELDS, "state", "ended"} and x["state"] in (ws.LIVE, ws.ENDED, ws.GONE)
                   for x in got["tabs"]), text
        json.dumps(ws.view(got))  # what the app gets can be sent


class Marks:
    """The marks file's text as the cluster answers it."""

    def __init__(self, text: str):
        self.text, self.lines = text, []

    def log(self, line: str) -> None:
        self.lines.append(line)

    def on_login(self, command, timeout=60, fast=None):
        return subprocess.CompletedProcess(command, 0, self.text, "")


@pytest.mark.parametrize("read, text", [
    pytest.param(ws.parse, '{"version": 1, "tabs": 5}', id="tabs-number"),
    pytest.param(ws.parse, '{"version": 1, "tabs": true}', id="tabs-true"),
    pytest.param(lambda text: marks.load(Marks(text), "hpchub-term-1"), '{"version": 1, "marks": 3}', id="marks"),
])
@pytest.mark.xfail(strict=True, reason="a tabs or marks list that is a number or true raises TypeError ('int object "
                   "is not iterable'): workspace.parse promises ValueError, so the copy-and-start-over path in "
                   "api/methods/workspace._load never runs and Terminals shows Python's words on every read and change")
def test_a_state_file_whose_list_is_a_number_reads_or_says_it_cant(read, text):
    try:
        read(text)
    except ValueError:
        pass


def test_a_torn_marks_file_reads_as_no_marks_and_says_so():
    """marks.load: "a torn one: start over rather than break the terminal, and say so"."""
    ssh = Marks('{"version": 1, "marks": [{"id": "ab12", "name": "Good run", "text": "lo')
    assert marks.load(ssh, "hpchub-term-11") == []
    assert len(ssh.lines) == 1 and "hpchub-term-11" in ssh.lines[0] and "start over" in ssh.lines[0]


def test_marks_of_any_shape_read_as_marks_with_ids():
    """Only marks the app can find again (dicts with an id) come back; the file is shared by every device."""
    rng = random.Random(22)
    for case in range(CASES):
        data = json_value(rng)
        if isinstance(data, dict) and not isinstance(data.get("marks"), (list, dict, str, type(None))):
            data["marks"] = [data["marks"]]  # the test above
        got = marks.load(Marks(json.dumps(data)), "hpchub-term-1")
        assert all(isinstance(m, dict) and m.get("id") for m in got), (case, data)


# --- tmux listings -------------------------------------------------------------------------------------------------

NAME_CHARS = "abcXYZ019_-"  # tmux(1): a session name has no "." or ":"
TEXT = " \t'\"$`\\;&|<>(){}[]*?!#~=%^,.:@+-_aZ09\u00e9\u4e2d\U0001f642"  # a label or folder: anything but a newline


def random_session(rng: random.Random, node: str) -> tmux.Session:
    return tmux.Session(
        name="hpchub-" + rng.choice(["claude", "term", "codex"]) + "-" + "".join(rng.choice(NAME_CHARS) for _ in
                                                                                  range(rng.randint(1, 12))),
        created=rng.randint(1, 2 ** 31), attached=rng.randint(0, 3), label=random_text(rng, 30, TEXT, 0),
        color=rng.choice(["", "#d97757"]), command=rng.choice(["bash", "claude", "node", ""]),
        windows=rng.randint(1, 5), path="/" + random_text(rng, 40, TEXT, 0), remote=rng.choice(["", "code:AB12-CD34"]),
        node=node)


def line_of(s: tmux.Session) -> str:
    return tmux.SEP.join([s.name, str(s.created), str(s.attached), s.label, s.color, s.command, str(s.windows),
                          s.path, s.remote])


def test_a_listing_reads_back_every_session_with_any_label_or_folder():
    """tmux list-sessions -F with the app's fields joined by \\037: a label or folder with spaces, quotes, $ or
    unicode reads back as it is, on the node it runs on (2026-11-23: a tab said ended while its session ran on)."""
    rng = random.Random(23)
    for case in range(CASES // 3):
        nodes = sorted({f"n{rng.randint(1, 99):04d}" for _ in range(rng.randint(0, 3))})
        login = [random_session(rng, "") for _ in range(rng.randint(0, 4))]
        on = {n: [random_session(rng, n) for _ in range(rng.randint(0, 3))] for n in nodes}
        text = ("login1\x1f/home/jdoe\x1f/mmfs1/home/jdoe\nTMUX_OK\n" + "".join(line_of(s) + "\n" for s in login)
                + "SCREEN_LIST\nNo Sockets found.\nJOB_LIST\n"
                + "".join(f"{100 + i} {n}\n" for i, n in enumerate(nodes))
                + "NODE_LIST\n" + "".join(f"{tmux.NODE_MARK}{n}\n" + "".join(line_of(s) + "\n" for s in on[n])
                                          + tmux.READ_MARK + "\n" for n in nodes))
        got = tmux.parse(text)
        want = login + [s for n in nodes for s in on[n]]
        key = lambda s: (s.node, s.name, s.created)  # noqa: E731
        assert sorted(got.sessions, key=key) == sorted(want, key=key), f"case {case}"
        assert got.read == ["", *nodes] and got.homes == ["/home/jdoe", "/mmfs1/home/jdoe"] and got.has_tmux
        assert got.nodes == {str(100 + i): n for i, n in enumerate(nodes)}


def random_tabs(rng: random.Random, nodes: list[str]) -> dict:
    tabs = []
    for i in range(rng.randint(1, 8)):
        name = rng.choice([f"hpchub-term-{i}-{rng.randint(1, 9999)}", f"hpchub-claude-{rng.randint(1, 99)}-{i:08x}",
                           f"work{i}"])
        tabs.append({"session": name, "node": rng.choice(["", *nodes]), "job": rng.choice(["", "", "501", "502"])})
    data = ws.change(ws.empty(), tabs, [])
    for x in data["tabs"]:
        x["state"] = rng.choice([ws.LIVE, ws.LIVE, ws.ENDED, ws.GONE])
        x["ended"] = 0 if x["state"] == ws.LIVE else rng.randint(1, 10 ** 6)
    return data


def test_a_session_is_never_called_ended_or_gone_while_it_may_still_run():
    """workspace.classify's rules: listed is live; not listed on the login node, or on a node that answered while its
    job runs, ended by itself; its job not running, gone with its node; its node didn't answer while its job runs,
    or squeue didn't answer: left as it was. Ended and gone stay so (feature-test-plan A7: "never 'ended' while it
    runs", 2026-11-23)."""
    rng = random.Random(24)
    for case in range(CASES):
        nodes = ["n0001", "n0002", "n0003"]
        data = random_tabs(rng, nodes)
        before = {x["session"]: dict(x) for x in data["tabs"]}
        alive = {x["session"]: {"node": x["node"], "path": "/home/jdoe"} for x in data["tabs"] if rng.random() < 0.3}
        read = [p for p in ["", *nodes] if rng.random() < 0.6]
        running = None if rng.random() < 0.2 else {j: n for j, n in (("501", "n0001"), ("502", "n0002"))
                                                   if rng.random() < 0.6}
        newly = ws.classify(data, alive, read, running, now=2 * 10 ** 6)
        for x in data["tabs"]:
            was = before[x["session"]]
            runs = running is not None and ((was["job"] and was["job"] in running)
                                            or (not was["job"] and was["node"] in running.values()))
            if x["session"] in alive:
                want = ws.LIVE
            elif was["state"] != ws.LIVE:
                want = was["state"]
            elif not was["node"]:
                want = ws.ENDED
            elif running is None or (runs and was["node"] not in read):
                want = ws.LIVE
            else:
                want = ws.ENDED if runs else ws.GONE
            assert x["state"] == want, (case, was, alive.get(x["session"]), read, running)
            if want == was["state"] and x["session"] not in alive:
                assert x["ended"] == was["ended"], (case, was)
        gone_jobs = {before[x["session"]]["job"] for x in data["tabs"]
                     if x["state"] == ws.GONE and before[x["session"]]["state"] == ws.LIVE} - {""}
        assert sorted(newly) == sorted(gone_jobs) and len(newly) == len(set(newly)), case


# --- the monitor bar's script, on a made-up /proc ------------------------------------------------------------------

posix = pytest.mark.skipif(sys.platform == "win32", reason="posix: a local sh stands in for the cluster")


def fake_host(tmp_path: Path, net: bool, df: str) -> tuple[str, dict]:
    """The monitor's script reading tmp_path's /proc and /sys, 3 samples, no waiting; its own df and who."""
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "stat").write_text("cpu  100 0 50 1000 10 0 0 0 0 0\ncpu0 100 0 50 1000 10 0 0 0 0 0\n")
    (proc / "meminfo").write_text("MemTotal:       16000000 kB\nMemFree: 1 kB\nMemAvailable:    4000000 kB\n")
    (proc / "uptime").write_text("1234.56 4321.00\n")
    if net:
        (proc / "net" / "dev").write_text("Inter-| Receive | Transmit\n face |bytes packets|bytes packets\n"
                                          "  eth0: 1000 9 0 0 0 0 0 0 2000 8 0 0 0 0 0 0\n")
    (tmp_path / "sys" / "class" / "net").mkdir(parents=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in (("df", df), ("who", "echo 'jdoe pts/0'; echo 'asmith pts/1'")):
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)
    script = (monitor.SCRIPT.replace("/proc/", f"{proc}/").replace("/sys/class/net", f"{tmp_path}/sys/class/net")
              .replace(f"sleep {monitor.INTERVAL}", "sleep 0").replace(f"-lt {monitor.MAX_SAMPLES}", "-lt 3"))
    assert script.count(str(proc)) == 4 and "-lt 3" in script and "sleep 0" in script  # every read is the fake's
    return script, {"PATH": os.pathsep.join([str(bin_), *GNU_PATH, "/usr/bin", "/bin"])}  # macOS: GNU timeout


def samples(script: str, env: dict) -> list[dict]:
    got: list[dict] = []
    sampler = monitor.Sampler(None, "n0001")
    sampler.watchers[1] = got.append
    proc = subprocess.Popen(["sh", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            env=env)
    try:
        assert sampler._read(proc) == 3
        assert proc.wait(timeout=10) == 0  # it ends by itself after its samples (monitor.MAX_SAMPLES)
    finally:
        if proc.poll() is None:
            proc.kill()
    return got


DF_HEADER = "echo 'Filesystem 1024-blocks Used Available Capacity Mounted on'"


@posix
def test_a_host_without_proc_net_dev_still_shows_cpu_and_memory(tmp_path):
    """feature-test-plan A7: "Monitor bar on a host without /proc/net/dev": its network reads 0, nothing else goes."""
    got = samples(*fake_host(tmp_path, net=False, df=DF_HEADER + "; echo '/dev/sda2 1000 850 150 85% /'"))
    assert [x["mem_total"] for x in got] == [16000000 * 1024] * 3
    assert all(x["nets"] == [] and x["host"] for x in got)
    assert got[0]["users"] == 2 and [d["mount"] for d in got[2]["disks"]] == ["/"]


@posix
def test_a_host_with_no_disks_listed_shows_none_and_goes_on(tmp_path):
    """df that lists nothing (feature-test-plan A7: 0 disks): no disks shown, the samples go on."""
    got = samples(*fake_host(tmp_path, net=True, df=DF_HEADER))
    assert [x["disks"] for x in got] == [[], [], []]
    assert got[2]["nets"] == ["eth0"] and got[2]["host"] and got[2]["uptime"] == 1234
