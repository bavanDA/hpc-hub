import json
import stat
import time

import pytest

from hpc_hub.agents.lock import remote as lock
from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import permissions as m
from hpc_hub.core.config import ClusterConfig
from tests.helpers import LocalShell


class Shell(LocalShell):
    username = "jdoe"


class Session:
    def __init__(self):
        self.cfg, self.ssh = ClusterConfig("wulver", "Wulver"), Shell()


class FakeHub:
    def __init__(self):
        self.session = Session()

    def connected(self, cluster):
        if cluster != "wulver":
            raise RuntimeError("Connect to Yale first")
        return self.session


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(hub_mod, "_hub", FakeHub())
    m._setups.clear()
    return tmp_path


def test_fresh_cluster_shows_the_suggested_list(home):
    got = m.get("wulver")
    assert got["name"] == "Wulver" and "grep" in got["allowed"] and got["trash"] and got["accept_edits"]
    assert got["groups"][0]["title"] == "Read and search" and got["asks"][0]["key"] == "scancel"
    assert got["lock"] == {"set_up": False, "locked": False, "config": {}, "open": 0, "log": []}
    assert "settings" not in got  # it can hold API keys
    with pytest.raises(RuntimeError, match="Connect"):
        m.get("yale")


def test_save_keeps_other_settings_and_mode_600(home):
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"env": {"API_KEY": "abc123"}}))
    got = m.save("wulver", ["git", "conda", "rm", " "], trash=True, ask=["scancel", "bogus"], accept_edits=False)
    assert got["allowed"] == ["conda", "git"] and got["custom"] == ["conda"] and got["ask"] == ["scancel"]
    assert not got["accept_edits"]
    path = home / ".claude" / "settings.json"
    s = json.loads(path.read_text())
    assert s["env"] == {"API_KEY": "abc123"} and "Bash(rm:*)" in s["permissions"]["deny"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert (home / ".claude" / "hooks" / "guard.py").exists() and (home / ".local" / "bin" / "trash").exists()


def test_lock_setup_configure_and_off(home):
    start = m.lock_start("wulver")
    secret = m._setups[start["id"]][1]
    assert start["key"].replace(" ", "") == secret
    with pytest.raises(ValueError, match="doesn't match"):
        m.lock_finish(start["id"], "000000x")
    m.lock_finish(start["id"], lock.rl.code_at(secret, int(time.time() // 30)))
    assert start["id"] not in m._setups
    got = m.save("wulver", ["git"], lock_config={"minutes": 999, "tries": 4, "logout": False, "scancel": True})
    assert got["lock"]["set_up"] and got["lock"]["config"]["minutes"] == 240 and got["lock"]["config"]["tries"] == 4
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    assert "remote-lock" in json.dumps(settings["hooks"])  # saving kept the lock's hook
    m.lock_reset("wulver")
    m.lock_off("wulver")
    assert not m.get("wulver")["lock"]["set_up"]


OLD = {"permissions": {"allow": [f"Bash({c}:*)" for c in sorted(m.permissions.OLD_DEFAULT)]},
       "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                               "command": "python3 ~/.claude/hooks/guard.py"}]}]}}


def test_the_page_opens_when_narrowing_the_old_list_cant_be_saved(home, monkeypatch):
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps(OLD))

    def full(ssh, p, expect=None):
        raise OSError("Disk quota exceeded")
    monkeypatch.setattr(m.permissions, "save", full)
    got = m.get("wulver")
    assert "bash" not in got["allowed"] and "grep" in got["allowed"]  # shown narrowed: Save writes it


def test_narrowing_never_overwrites_a_change_made_meanwhile(home):
    """Saved only when settings.json is still what was read, and one save at a time."""
    (home / ".claude").mkdir()
    path = home / ".claude" / "settings.json"
    path.write_text(json.dumps(OLD))
    ssh = Shell()
    p = m.permissions.read(ssh)
    assert p.migrated
    path.write_text(json.dumps({**OLD, "theme": "dark"}))  # Claude, or another HPC Hub, wrote it meanwhile
    with pytest.raises(OSError):
        m.permissions.save(ssh, p, expect=p.read_as)
    assert json.loads(path.read_text())["theme"] == "dark"
    assert m.permissions.migrate(ssh) is True  # read again: narrowed, the change kept
    s = json.loads(path.read_text())
    assert s["theme"] == "dark" and "Bash(bash:*)" not in s["permissions"]["allow"]


def test_the_page_is_told_of_a_trash_command_that_is_your_own(home):
    assert m.save("wulver", ["git"])["own_files"] == []
    trash = home / ".local" / "bin" / "trash"
    trash.write_text(trash.read_text().replace("KEEP_DAYS=7", "KEEP_DAYS=60"))
    for said in (m.get("wulver"), m.save("wulver", ["git"])):
        assert [f["file"] for f in said["own_files"]] == ["~/.local/bin/trash"]
        assert "another name" in said["own_files"][0]["note"]
    assert "KEEP_DAYS=60" in trash.read_text()
    trash.rename(trash.with_name("my-trash"))  # what the page tells you to do for HPC Hub's own
    assert m.get("wulver")["own_files"] == [] and "KEEP_DAYS=7\n" in trash.read_text()
    assert m.save("wulver", ["git"], trash=False)["own_files"] == []
