"""The app shell's own state at its edges: app.toml damaged or edited by hand, the one-HPC-Hub lock left behind or
raced for, HPC Hub's logs holding bytes that aren't text, and a cluster's settings given junk (preferences,
core/single.py, core/applog.py, cluster_settings). Made-up people and paths only; seeded cases (tests/helpers.py)."""

import copy
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.hub import Hub
from hpc_hub.api.methods import cluster_settings as cs
from hpc_hub.api.methods import preferences
from hpc_hub.core import applog, browser, config, single
from hpc_hub.core.text import Text
from tests.helpers import CASES

ROOT = Path(__file__).resolve().parents[2]
posix = pytest.mark.skipif(sys.platform == "win32", reason="the lock is held by a child that is killed with SIGKILL")


@pytest.fixture
def app_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "hpc-hub" / "app.toml")
    config.APP_FILE.parent.mkdir(parents=True)
    return config.APP_FILE


# -- app.toml --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("damaged", [b'[app]\nappearance = "dark"\nmenu_bar = tr', b"\xff\xfe[\x00a\x00", b"app = 5\n",
                                     b'[[app]]\nappearance = "dark"\n', b'[app\nappearance = "dark"\n'])
def test_preferences_on_a_damaged_app_toml_say_so_and_never_write_over_it(app_file, damaged):
    """Cross-cutting check "damaged state files": never read as empty and written over. A Settings change on a
    damaged app.toml must fail and leave the file as it was, so nothing the person set is lost."""
    app_file.write_bytes(damaged)
    with pytest.raises(Exception):  # noqa: B017 - which error is the app's to say; the file is the point
        preferences.set_(menu_bar=True)
    assert app_file.read_bytes() == damaged


@pytest.mark.xfail(strict=True, reason="toml_file.merge sets a bool field to bool(value) for any type, so a switch "
                   "written by hand as text (beta_updates = \"false\") turns ON; int and str fields of the wrong type "
                   "keep their default instead")
@pytest.mark.parametrize("written", ['"false"', '"no"', '"off"', '"0"'])
def test_a_switch_written_as_text_keeps_its_default(app_file, written):
    """toml_file.merge: "Copy known keys from data onto a dataclass, keeping defaults for the rest"; load_app keeps the
    usual values for what an app.toml edited by hand got wrong (test_preferences: sizes out of range). Beta updates
    are off unless turned on (app_settings.beta_updates: "less tested")."""
    app_file.write_text(f"[app]\nbeta_updates = {written}\nmenu_bar = {written}\n", encoding="utf-8")
    got = preferences.get()
    assert got["beta_updates"] is False and got["menu_bar"] is False


def test_hand_edited_values_of_the_wrong_type_never_break_the_settings_page(app_file):
    rng = random.Random("app-toml-types")
    values = ['"x"', "5", "-1", "true", "1.5", "[]", '["a"]', "{}", '"\u00e9\U0001f642"', '""', "99999999999"]
    keys = list(preferences.get())
    for case in range(CASES // 3):
        lines = [f"{k} = {rng.choice(values)}" for k in rng.sample(keys, rng.randint(1, 6))]
        app_file.write_text("[app]\n" + "\n".join(lines) + "\n", encoding="utf-8")
        got = preferences.get()
        assert got["appearance"] in config.APPEARANCES and got["text_size"] in config.TEXT_SIZES, (case, lines)
        low, high = config.FONT_SIZE_RANGE
        assert low <= got["terminal_font_size"] <= high and low <= got["code_font_size"] <= high, (case, lines)


# -- one HPC Hub at a time -------------------------------------------------------------------------------------------

HOLD = "from hpc_hub.core import single; import sys, time; print(single.take(), flush=True); time.sleep(60)"
TAKE = "from hpc_hub.core import single; print(single.take())"


def _env(run: Path) -> dict:
    return {"XDG_RUNTIME_DIR": str(run), "PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(run.parent),
            "PYTHONPATH": str(ROOT), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}


@pytest.fixture
def run(tmp_path, monkeypatch):
    d = tmp_path / "r"  # short: a runtime folder holds sockets too
    d.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(d))
    monkeypatch.setattr(single, "_held", None)
    yield d
    single.release()


@posix
def test_the_lock_of_an_hpc_hub_that_was_killed_is_free_at_once(run):
    """already-open-after-restart: a lock left by an HPC Hub that crashed or was killed never says "already open"
    (single.take: "The lock goes away by itself when the process ends")."""
    holder = subprocess.Popen([sys.executable, "-c", HOLD], stdout=subprocess.PIPE, text=True, env=_env(run),
                              cwd=ROOT)
    try:
        assert holder.stdout.readline().strip() == "True"
        assert single.take() is False  # the control: held while it runs
        os.kill(holder.pid, signal.SIGKILL)
        holder.wait(10)
    finally:
        holder.kill()
    assert (run / "hpc-hub" / "app.lock").exists()  # the file stays behind
    assert single.take() is True


def test_a_lock_file_with_junk_in_it_is_taken_and_kept(run):
    lock = run / "hpc-hub" / "app.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_bytes(b"\x00\xffpid 12345\n" * 100)
    assert single.take() is True
    other = subprocess.run([sys.executable, "-c", TAKE], capture_output=True, text=True, env=_env(run), cwd=ROOT,
                           timeout=60)
    assert other.stdout.strip() == "False", other.stderr


def test_of_hpc_hubs_starting_together_exactly_one_gets_the_lock(run):
    """core/single.py: "One HPC Hub at a time: two logging in at once fight over Duo"."""
    code = ("import sys, time; from hpc_hub.core import single; t = float(open('go').read())\n"
            "while time.time() < t: pass\nprint(single.take(), flush=True); sys.stdin.readline()")
    (run.parent / "go").write_text(str(time.time() + 2))
    procs = [subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              env=_env(run), cwd=run.parent) for _ in range(4)]
    try:
        said = [p.stdout.readline().strip() for p in procs]  # each holds on until all have said
    finally:
        for p in procs:
            p.communicate("\n", timeout=60)
    assert sorted(said) == ["False", "False", "False", "True"], said


def test_after_release_the_next_hpc_hub_gets_the_lock_without_waiting(run):
    """single.release: "the next one may take over now, not only once this process has ended"."""
    assert single.take() is True
    single.release()
    other = subprocess.run([sys.executable, "-c", TAKE], capture_output=True, text=True, env=_env(run), cwd=ROOT,
                           timeout=60)
    assert other.stdout.strip() == "True", other.stderr


# -- HPC Hub's logs ----------------------------------------------------------------------------------------------

def test_tail_reads_logs_that_hold_bytes_that_are_not_text(tmp_path, monkeypatch):
    """window-reader-non-utf8: the window's log can hold any bytes (a panic message, a program's output); a bug
    report still gets its end, and the lines around the bad bytes."""
    monkeypatch.setattr(applog, "log_dir", lambda: tmp_path)
    (tmp_path / applog.WINDOW).write_bytes(b"\xef\xbb\xbfstarted\r\nbad \xff\xfe\x80 bytes\x00 here\rnext\n"
                                           b"panic at end")
    got = applog.tail(20, applog.WINDOW)
    assert got[0].endswith("started") and got[-1] == "panic at end"
    assert any(line.startswith("bad ") and line.endswith(" here") for line in got)


def test_tail_is_the_end_of_the_log_and_the_one_before_for_any_sizes(tmp_path, monkeypatch):
    """applog.tail: "The last lines of a log ..., the file before included when it has fewer"."""
    monkeypatch.setattr(applog, "log_dir", lambda: tmp_path)
    rng = random.Random("tail")
    for case in range(CASES // 3):
        old = [f"old {case} {i}" for i in range(rng.randint(0, 30))]
        new = [f"new {case} {i}" for i in range(rng.randint(0, 30))]
        for name, lines in ((applog.NAME + ".1", old), (applog.NAME, new)):
            p = tmp_path / name
            if lines or rng.random() < 0.5:
                p.write_text("".join(x + "\n" for x in lines))
            elif p.exists():
                p.unlink()
        n = rng.randint(1, 70)
        assert applog.tail(n) == (old + new)[-n:], (case, n, len(old), len(new))


# -- a cluster's settings -------------------------------------------------------------------------------------------

class Session:
    def __init__(self, cfg):
        self.cfg = cfg


@pytest.fixture
def clusters(monkeypatch):
    h = Hub.__new__(Hub)  # no askpass socket, no config from disk
    h.clusters = config.default_clusters()
    h.sessions = {c.id: Session(c) for c in h.clusters}
    h.saved = 0

    def save():
        h.saved += 1
    h.save_clusters = save
    monkeypatch.setattr(hub_mod, "_hub", h)
    monkeypatch.setattr(browser, "chrome", lambda: "/usr/bin/google-chrome")
    return h


JUNK = [None, 5, -1, 2 ** 70, 1.5, True, "", "x", "a\nb", "\x00", "x" * 5000, [], [1], {}, {"x": 1},
        "-oProxyCommand=x", "$(id)"]
PROFILE = ["cpus", "mem_gb", "gpus", "partition", "account", "qos", "time", "extra_args", "gpu_type"]


def test_junk_in_any_setting_is_refused_by_key_and_saves_nothing(clusters):
    """cluster_settings: "Every field is checked so nothing can become a command, and a change with any error saves
    nothing". Each refusal is a sentence the app can translate (a Text), never a raw Python error."""
    rng = random.Random("cluster-settings")
    subs = {"vpn": sorted(cs.VPN), "vscode": sorted(cs.VSCODE), "profile": PROFILE}
    good = {"port": 2222, "ask_node": True, "profile": {"cpus": 4}}
    refused = 0
    for case in range(CASES * 2):
        cid = rng.choice(list(clusters.sessions))
        cfg = clusters.sessions[cid].cfg
        k = rng.choice(sorted(cs.TOP))
        if (k in subs or k in cs.BY_ID) and rng.random() < 0.8:
            sub = subs.get(k) or ["new_node", "remote", "workdir", *(o.key for o in cs.BY_ID[k].options)]
            v = {rng.choice(sub): rng.choice(JUNK)}
        else:
            v = rng.choice(JUNK)
        changes = dict(rng.sample(sorted(good.items()), rng.randint(0, 3)))
        changes[k] = v
        before, saved = copy.deepcopy(cfg), clusters.saved
        try:
            cs.save(cid, changes)
        except ValueError as e:
            refused += 1
            assert isinstance(e.args[0], Text), (case, changes, e)
            assert cfg == before and clusters.saved == saved, (case, changes)
        else:
            assert clusters.saved == saved + 1
            assert not any(ch in cfg.host for ch in " $`;|&\n"), (case, changes, cfg.host)
            clusters.sessions[cid].cfg = cfg = before  # next case starts from the defaults again
    assert refused > CASES  # the control: most junk is refused
