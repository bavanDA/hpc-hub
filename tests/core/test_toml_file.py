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
    path = tmp_path / "projects.toml"
    for name in (".projects.toml.4242.140001.tmp", "projects.tmp", ".app.toml.4242.140001.tmp"):
        (tmp_path / name).write_text("half")
    write_atomic(path, "n = 1\n")
    assert sorted(p.name for p in tmp_path.glob("*.tmp")) == [".app.toml.4242.140001.tmp"]  # another file's: kept
    assert path.read_text() == "n = 1\n"
