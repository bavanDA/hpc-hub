import json
import os
import subprocess
import time

import pytest

from hpc_hub.agents.lock import remote as lock


class LocalSsh:
    """Runs the 'cluster' commands here, in a fake home."""

    def run(self, command, timeout=60):
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout)
    on_login = run

    def argv(self, command):
        return ["bash", "-c", command]
    node_argv = argv


def test_install_configure_uninstall(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ssh = LocalSsh()
    assert lock.status(ssh) == {}
    secret = lock.new_secret()
    lock.install(ssh, secret)
    assert (tmp_path / ".config" / "remote-lock" / "secret").read_text().strip() == secret
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert "remote-lock" in json.dumps(settings["hooks"]["UserPromptSubmit"])
    lock.configure(ssh, 0, 4, False, True)
    st = lock.status(ssh)
    assert st["set_up"] and st["config"] == {"minutes": 0, "tries": 4, "logout": False, "scancel": True,
                                             "remote_only": True}
    lock.reset(ssh)
    lock.uninstall(ssh)
    assert not lock.status(ssh)["set_up"]


def test_code_ok():
    secret = lock.new_secret()
    now = lock.rl.code_at(secret, int(time.time() // 30))
    assert lock.code_ok(secret, now[:3] + " " + now[3:]) and not lock.code_ok(secret, "abc")


# a config.json or state.json that can't be read is kept as a copy before it is written over (2026-12-07: it was read
# as the default and written over later, so the settings or the count of wrong codes were lost)

def test_a_state_that_cant_be_read_is_kept_before_it_is_written_over(tmp_path):
    store = lock.rl.Store(str(tmp_path))
    store.write("secret", lock.new_secret() + "\n")
    (tmp_path / "state.json").write_text('{"fails": 2, "open": {"main": 17')
    (tmp_path / "config.json").write_text('{"minutes": 5, "tri')
    out = lock.rl.check(store, "main", "000000 hi", now=1764700000)
    assert not out["allow"]
    assert (tmp_path / "state.json.bad").read_text() == '{"fails": 2, "open": {"main": 17'
    assert (tmp_path / "config.json.bad").read_text() == '{"minutes": 5, "tri'
    assert json.loads((tmp_path / "state.json").read_text())["fails"] == 1
    log = (tmp_path / "log").read_text()
    assert f"unreadable state.json kept at {tmp_path / 'state.json.bad'}" in log
    assert f"unreadable config.json kept at {tmp_path / 'config.json.bad'}" in log
    for _ in range(3):  # a file that stays unreadable is copied once
        store.config()
    assert sorted(p.name for p in tmp_path.glob("config.json*")) == ["config.json", "config.json.bad"]


def test_a_config_that_cant_be_copied_is_left_as_it_is_and_the_lock_stays_shut(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store = lock.rl.Store(lock.rl.store_dir())
    store.write("secret", lock.new_secret() + "\n")
    config = tmp_path / ".config" / "remote-lock" / "config.json"
    config.write_text('{"minutes": 5, "tri')

    def full(path):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(lock.rl, "keep_bad_copy", full)
    with pytest.raises(lock.rl.Unreadable):
        lock.rl.check(store, "main", "000000 hi")
    with pytest.raises(SystemExit, match="config.json can't be read or copied, so it is left as it is: .*No space"):
        lock.rl.main(["set", "minutes=10"])
    assert config.read_text() == '{"minutes": 5, "tri'


@pytest.mark.skipif(not os.path.exists("/proc/self/stat"), reason="the lock reads /proc (Linux clusters)")
@pytest.mark.parametrize("same", [True, False])
def test_only_the_claude_that_was_locked_is_ended(monkeypatch, same):
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    claude = subprocess.Popen(["sleep", "120"])
    real, ran = subprocess.Popen, []
    monkeypatch.setattr(lock.rl.subprocess, "Popen", lambda argv, **k: ran.append(argv))
    try:
        lock.rl.lock_down({}, claude.pid, ["claude"])
        monkeypatch.setattr(lock.rl.subprocess, "Popen", real)
        [(sh, c, line)] = ran
        assert line.startswith("was=$(")
        # not the same: the number had another start when the lock came, as after it was used again
        subprocess.run([sh, c, line if same else line.replace("was=$(", "was=1$(", 1)], timeout=20)
        if same:
            assert claude.wait(30) != 0
        else:
            time.sleep(0.3)
            assert claude.poll() is None
    finally:
        claude.kill()
        claude.wait()
