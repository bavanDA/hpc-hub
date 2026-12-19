"""HPC Hub's visits to the clusters of a run that have no agent (multirun/visits.py), with ops.tidy stood in for."""

import json
import threading
import time

import pytest

from hpc_hub.multirun import visits

RUN = {"id": "r3fa91c", "clusters": [{"id": "wulver", "agent": "claude"}, {"id": "yale", "agent": ""},
                                     {"id": "sdsc", "agent": ""}]}
SENT = {"wulver": {}, "yale": {}, "sdsc": {}}


@pytest.fixture
def tidy(tmp_path, monkeypatch):
    """says: what each cluster answers; done: (run, cluster) asked."""
    monkeypatch.setattr(visits, "FILE", tmp_path / "turbo-runs.json")

    class Tidy:
        says: dict = {}
        done: list = []

        def __call__(self, s, rid, cid):
            self.done.append((rid, cid))
            got = self.says.get(cid, "open")
            if isinstance(got, Exception):
                raise got
            return got
    t = Tidy()
    t.says, t.done = {}, []
    monkeypatch.setattr(visits.ops, "tidy", t)
    return t


UP = {"wulver": object(), "yale": object(), "sdsc": object()}


def test_only_the_clusters_without_the_agent_are_visited(tidy):
    visits.add(RUN, SENT)
    assert visits.visit(UP) == 2
    assert tidy.done == [("r3fa91c", "yale"), ("r3fa91c", "sdsc")]


def test_a_cluster_is_visited_until_it_is_done(tidy):
    visits.add(RUN, SENT)
    tidy.says = {"yale": "done"}
    assert visits.visit(UP) == 1
    tidy.done.clear()
    tidy.says = {"sdsc": "stopped"}
    assert visits.visit(UP) == 0 and tidy.done == [("r3fa91c", "sdsc")]
    assert visits.load() == {}


def test_one_that_is_not_connected_or_does_not_answer_stays(tidy):
    visits.add(RUN, SENT)
    tidy.says = {"yale": OSError("connection reset")}
    assert visits.visit({"yale": object()}) == 2
    tidy.says = {"yale": ""}  # it answered something else
    assert visits.visit({"yale": object()}) == 2


def test_an_older_run_with_an_agent_everywhere_is_left_to_them(tidy):
    visits.add({"id": "r000001", "clusters": [{"id": "yale", "agent": "codex"}]}, {"yale": {}})
    visits.add(RUN, {"wulver": {}})  # the others got no jobs
    assert visits.load() == {} and visits.visit(UP) == 0


def test_a_run_nobody_finished_is_forgotten_after_60_days(tidy):
    visits.add(RUN, SENT)
    data = json.loads(visits.FILE.read_text())
    data["r3fa91c"]["created"] = int(time.time()) - 61 * 24 * 3600
    visits.FILE.write_text(json.dumps(data))
    assert visits.visit(UP) == 0 and visits.load() == {}


def test_what_is_kept_is_only_ids(tidy):
    visits.add({**RUN, "project": "genes", "jobs": [{"name": "g00"}]}, SENT)
    assert set(json.loads(visits.FILE.read_text())["r3fa91c"]) == {"clusters", "created"}


def test_a_broken_file_is_no_runs(tidy):
    visits.FILE.write_text("{nonsense")
    assert visits.load() == {}
    visits.FILE.write_text('{"r1": 3}')
    assert visits.load() == {}


def test_a_run_submitted_during_a_round_is_kept(tidy, monkeypatch):
    visits.add(RUN, SENT)

    def tidy_(s, rid, cid):
        visits.add({**RUN, "id": "r000002"}, SENT)
        return "done"
    monkeypatch.setattr(visits.ops, "tidy", tidy_)
    visits.visit(UP)
    assert list(visits.load()) == ["r000002"]


def test_the_rounds_end_by_themselves_and_start_again(tidy):
    visits.add(RUN, SENT)
    v = visits.Visits(lambda: UP, every=0.01)
    v.start()
    end = time.monotonic() + 10
    while len(tidy.done) < 4 and time.monotonic() < end:
        time.sleep(0.01)
    assert len(tidy.done) >= 4  # round after round while there is something to visit
    tidy.says = {"yale": "done", "sdsc": "done"}
    while v._thread is not None and time.monotonic() < end:
        time.sleep(0.01)
    assert v._thread is None and "turbo-visits" not in [t.name for t in threading.enumerate()]
    tidy.done.clear()
    visits.add(RUN, SENT)
    v.start()
    while not tidy.done and time.monotonic() < end:
        time.sleep(0.01)
    assert tidy.done
    # its round ends here too: a round still running after the test met the real ops.tidy, which failed on these
    # stand-in clusters, and went on every 10 ms writing "Turbo: ... no attribute 'ssh'" into later tests' logs
    while v._thread is not None and time.monotonic() < end:
        time.sleep(0.01)
    assert v._thread is None


@pytest.mark.xfail(strict=True, reason="VA-rmw1: one entry without 'created' made the whole file read as {} and "
                   "add() then wrote only the new run over it, with no .bad copy: the other runs were never visited")
def test_one_odd_entry_never_loses_the_other_runs(tmp_path, monkeypatch):
    f = tmp_path / "turbo-runs.json"
    f.write_text(json.dumps({"r-old": {"clusters": ["wulver"], "created": 1_900_000_000},
                             "r-older": {"clusters": ["delta"]}, "r-odd": {"clusters": 7}}))
    before = f.read_text()
    monkeypatch.setattr(visits, "FILE", f)
    visits.add({"id": "r-new", "clusters": [{"id": "expanse"}]}, {"expanse": {}})
    kept = json.loads(f.read_text())
    assert kept["r-old"]["clusters"] == ["wulver"] and kept["r-new"]["clusters"] == ["expanse"]
    assert kept["r-older"]["clusters"] == ["delta"] and kept["r-older"]["created"] > 0  # no time: from now on
    assert (tmp_path / "turbo-runs.json.bad").read_text() == before  # what couldn't be read is kept aside


@pytest.mark.xfail(strict=True, reason="VA-rmw1: a file that isn't JSON was written over by the next add, no copy")
def test_a_file_that_cant_be_read_is_kept_aside_before_it_is_written_over(tmp_path, monkeypatch):
    f = tmp_path / "turbo-runs.json"
    f.write_text('{"r-old": {"clusters": ["wulver"], "created": 19')
    monkeypatch.setattr(visits, "FILE", f)
    visits.add({"id": "r-new", "clusters": [{"id": "expanse"}]}, {"expanse": {}})
    assert (tmp_path / "turbo-runs.json.bad").read_text().startswith('{"r-old"')
    assert list(json.loads(f.read_text())) == ["r-new"]
