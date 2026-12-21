import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from hpc_hub.core.toml_file import merge, table, toml_value, write_atomic


@dataclass
class Inner:
    name: str = "a"


@dataclass
class Outer:
    on: bool = False
    minutes: int = 0
    label: str = ""
    inner: Inner = field(default_factory=Inner)


def test_merge_keeps_types_and_skips_wrong_ones():
    o = Outer()
    merge(o, {"on": 1, "minutes": "ten", "label": "x", "inner": {"name": "b"}, "unknown": 5})
    assert o == Outer(on=True, minutes=0, label="x", inner=Inner("b"))


def test_merge_turns_old_hours_into_minutes():
    o = Outer()
    merge(o, {"hours": 2})
    assert o.minutes == 120
    merge(o, {"hours": 2, "minutes": 5})
    assert o.minutes == 5


def test_toml_value():
    assert [toml_value(v) for v in (True, False, 3, 'say "hi"', "é")] == ["true", "false", "3", '"say \\"hi\\""', '"é"']


def test_table_nests_dicts_and_reads_back():
    out: list[str] = []
    table(out, "clusters.abc123", {"host": "h", "port": 22, "vpn": {"on": True}})
    assert tomllib.loads("\n".join(out)) == {"clusters": {"abc123": {"host": "h", "port": 22, "vpn": {"on": True}}}}


def test_write_atomic_makes_the_folder(tmp_path):
    path = tmp_path / "a" / "b.toml"
    write_atomic(path, "x = 1\n")
    assert path.read_text() == "x = 1\n"
    assert not list(path.parent.glob("*.tmp"))


def test_a_save_waits_while_another_hpc_hub_process_saves_in_the_same_folder(tmp_path):
    """Two HPC Hub processes (the app and the hpchub command, or two windows) saving at once take turns, as Windows
    refuses to replace a file another replace has open: the second waits for the first instead of failing."""
    import subprocess
    import sys
    import time

    from hpc_hub.core.toml_file import saving
    root = Path(__file__).resolve().parents[2]
    path = tmp_path / "app.toml"
    code = (f"import sys; sys.path.insert(0, {str(root)!r}); from pathlib import Path; "
            f"from hpc_hub.core.toml_file import write_atomic; write_atomic(Path({str(path)!r}), 'n = 2\\n')")
    with saving(path):
        other = subprocess.Popen([sys.executable, "-c", code])
        time.sleep(3)
        assert other.poll() is None and not path.exists()  # waiting its turn
    assert other.wait(timeout=60) == 0 and path.read_text() == "n = 2\n"


def test_a_save_that_fails_leaves_no_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "app.toml"

    def refuse(self, target):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(PermissionError):
        write_atomic(path, "n = 1\n")
    assert not list(tmp_path.glob("*.tmp")) and not path.exists()


def test_temporary_files_a_stopped_save_left_are_cleared_by_the_next_save_of_that_file(tmp_path):
    """Only old ones: a recent one may be a save still going on (an older HPC Hub during an update, or another
    computer sharing the folder), which doesn't take the same turns."""
    import os
    import time
    path = tmp_path / "projects.toml"
    old = time.time() - 20 * 60
    for name in (".projects.toml.4242.140001.tmp", "projects.tmp", ".app.toml.4242.140001.tmp"):
        (tmp_path / name).write_text("half")
        os.utime(tmp_path / name, (old, old))
    (tmp_path / ".projects.toml.4343.140002.tmp").write_text("being written")  # just now
    write_atomic(path, "n = 1\n")
    assert sorted(p.name for p in tmp_path.glob("*.tmp")) == [".app.toml.4242.140001.tmp",  # another file's: kept
                                                              ".projects.toml.4343.140002.tmp"]  # recent: kept
    assert path.read_text() == "n = 1\n"


def _run_alone(code: str, seconds: float = 60):
    """code in a Python of its own (a save that never ends can't hold up the other tests): its exit code and output,
    or None when it was still running after seconds."""
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[2]
    head = f"import sys, time; sys.path.insert(0, {str(root)!r}); from pathlib import Path\n"
    try:
        res = subprocess.run([sys.executable, "-c", head + code], capture_output=True, text=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        return None
    return res.returncode, res.stdout + res.stderr


def test_a_save_inside_another_save_in_the_same_thread_goes_on(tmp_path):
    a, b = str(tmp_path / "a.toml"), str(tmp_path / "b.toml")
    got = _run_alone("from hpc_hub.core.toml_file import saving, write_atomic\n"
                     f"with saving(Path({a!r})):\n"
                     f"    write_atomic(Path({b!r}), 'n = 1')\n"
                     f"print(Path({b!r}).read_text())", seconds=30)
    assert got is not None and got[0] == 0 and got[1].strip() == "n = 1", got


def test_a_save_that_waits_too_long_for_another_process_says_so(tmp_path):
    import subprocess
    import sys
    import time
    root = Path(__file__).resolve().parents[2]
    ready = tmp_path / "ready"
    holder = subprocess.Popen([sys.executable, "-c",
                               f"import sys, time; sys.path.insert(0, {str(root)!r}); from pathlib import Path; "
                               f"from hpc_hub.core.toml_file import saving\n"
                               f"with saving(Path({str(tmp_path / 'x.toml')!r})):\n"
                               f"    Path({str(ready)!r}).write_text('1'); time.sleep(60)"])
    try:
        for _ in range(1200):
            if ready.exists():
                break
            time.sleep(0.05)
        assert ready.exists()
        got = _run_alone("from hpc_hub.core import toml_file\n"
                         "toml_file.LOCK_WAIT = 1\n"
                         "try:\n"
                         f"    toml_file.write_atomic(Path({str(tmp_path / 'app.toml')!r}), 'n = 1')\n"
                         "except TimeoutError as e:\n"
                         "    print('timeout:', e)\n", seconds=40)
        assert got is not None and got[0] == 0 and got[1].startswith("timeout:") and "another HPC Hub" in got[1], got
    finally:
        holder.kill()
        holder.wait()


def test_saves_go_on_when_the_runtime_folder_cant_be_used(tmp_path, monkeypatch):
    import os
    import stat

    from hpc_hub.core import toml_file

    def taken():
        raise RuntimeError("/tmp/hpc-hub-1000 is not your folder")
    from hpc_hub.core import paths
    monkeypatch.setattr(paths, "runtime_dir", taken)
    write_atomic(tmp_path / "app.toml", "n = 1\n")
    assert (tmp_path / "app.toml").read_text() == "n = 1\n"
    lock = tmp_path / toml_file.LOCK_BESIDE
    assert lock.exists()
    if os.name != "nt":  # Windows keeps no such modes: the folder is yours (AppData)
        assert stat.S_IMODE(lock.stat().st_mode) == 0o600


posix_only = pytest.mark.skipif(__import__("os").name == "nt", reason="links and owners as POSIX has them")


@posix_only
def test_the_lock_file_is_never_followed_through_a_link(tmp_path):
    from hpc_hub.core import toml_file
    target = tmp_path / "elsewhere"
    (tmp_path / toml_file.LOCK_BESIDE).symlink_to(target)
    with pytest.raises(PermissionError):
        write_atomic(tmp_path / "app.toml", "n = 1\n")
    assert not target.exists() and not (tmp_path / "app.toml").exists()


@posix_only
def test_a_lock_file_someone_else_owns_is_refused(tmp_path, monkeypatch):
    import os

    from hpc_hub.core import toml_file
    (tmp_path / toml_file.LOCK_BESIDE).write_text("")
    me = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: me + 1)
    with pytest.raises(PermissionError):
        write_atomic(tmp_path / "app.toml", "n = 1\n")
    assert not (tmp_path / "app.toml").exists()


def test_a_lock_that_is_not_a_file_is_refused(tmp_path):
    from hpc_hub.core import toml_file
    (tmp_path / toml_file.LOCK_BESIDE).mkdir()
    with pytest.raises(PermissionError):
        write_atomic(tmp_path / "app.toml", "n = 1\n")
    assert not (tmp_path / "app.toml").exists()


def _holding(tmp_path, path):
    """Another process holding path's save, until it is killed."""
    import subprocess
    import sys
    import time
    root = Path(__file__).resolve().parents[2]
    ready = tmp_path / f"ready-{path.name}"
    holder = subprocess.Popen([sys.executable, "-c",
                               f"import sys, time; sys.path.insert(0, {str(root)!r}); from pathlib import Path; "
                               f"from hpc_hub.core.toml_file import saving\n"
                               f"with saving(Path({str(path)!r})):\n"
                               f"    Path({str(ready)!r}).write_text('1'); time.sleep(60)"])
    for _ in range(1200):
        if ready.exists():
            return holder
        time.sleep(0.05)
    holder.kill()
    raise AssertionError("the holder never got its turn")


WAIT_ONE = ("from hpc_hub.core import toml_file\n"
            "toml_file.LOCK_WAIT = 1\n")


def test_a_process_without_the_runtime_folder_takes_turns_with_one_that_has_it(tmp_path):
    path = tmp_path / "app.toml"
    holder = _holding(tmp_path, path)
    try:
        got = _run_alone(WAIT_ONE +
                         "def taken():\n"
                         "    raise RuntimeError('not your folder')\n"
                         "import hpc_hub.core.paths\n"
                         "hpc_hub.core.paths.runtime_dir = taken\n"
                         "try:\n"
                         f"    toml_file.write_atomic(Path({str(path)!r}), 'n = 1')\n"
                         "except TimeoutError:\n"
                         "    print('waited')\n", seconds=40)
        assert got is not None and got[1].strip() == "waited", got
    finally:
        holder.kill()
        holder.wait()


def test_a_save_inside_a_save_of_another_folder_takes_that_folders_turn(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    holder = _holding(tmp_path, tmp_path / "b" / "held.toml")
    try:
        got = _run_alone(WAIT_ONE +
                         f"with toml_file.saving(Path({str(tmp_path / 'a' / 'a.toml')!r})):\n"
                         "    try:\n"
                         f"        toml_file.write_atomic(Path({str(tmp_path / 'b' / 'b.toml')!r}), 'n = 1')\n"
                         "    except TimeoutError:\n"
                         "        print('waited')\n", seconds=40)
        assert got is not None and got[1].strip() == "waited", got
    finally:
        holder.kill()
        holder.wait()
