import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from hpc_hub.agents import permissions
from hpc_hub.agents.permissions import FILES, Permissions
from tests.helpers import LocalShell, mac_alone, on_linux_cluster, only_tools


def test_fresh_cluster_gets_the_suggested_list():
    p = permissions.parse('{"theme": "dark"}', "")
    assert "grep" in p.allowed and "rm" not in p.allowed and p.trash and p.accept_edits
    assert p.ask == {"scancel", "force_push", "discard"}


def test_apply_keeps_other_settings_and_rules():
    p = Permissions(allowed={"grep", "conda"}, trash=True, ask={"scancel"},
                    settings={"theme": "dark", "permissions": {"allow": ["WebFetch", "Bash(ls:*)"],
                                                                "deny": ["Read(./.env)"]}})
    s = permissions.apply(p)
    assert s["theme"] == "dark"
    assert s["permissions"]["allow"] == ["WebFetch", "Bash(conda:*)", "Bash(grep:*)", "Bash(trash:*)"]
    assert s["permissions"]["deny"] == ["Read(./.env)", "Bash(rm:*)"]
    assert s["permissions"]["ask"] == ["Bash(scancel:*)"]
    assert s["permissions"]["defaultMode"] == "acceptEdits"
    assert len(s["hooks"]["PreToolUse"]) == 1


def test_roundtrip_and_turning_things_off():
    p = Permissions(allowed={"git"}, trash=False, ask=set(), accept_edits=False,
                    settings={"permissions": {"defaultMode": "acceptEdits", "deny": ["Bash(rm:*)"]}})
    s = permissions.apply(p)
    assert "Bash(rm:*)" not in s["permissions"]["deny"] and "defaultMode" not in s["permissions"]
    back = permissions.parse(json.dumps(s), json.dumps({"trash": False, "ask": []}))
    assert back.allowed == {"git"} and not back.trash and back.ask == set() and not back.accept_edits
    assert back.custom == []


def _guard(cmd, conf=None, tmp=None):
    script = FILES / "guard.py"
    if tmp is not None:
        (tmp / "guard.py").write_bytes(script.read_bytes())
        (tmp / "guard.json").write_text(json.dumps(conf))
        script = tmp / "guard.py"
    out = subprocess.run([sys.executable, str(script)], input=json.dumps({"tool_input": {"command": cmd}}),
                         capture_output=True, text=True).stdout
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "pass"


def test_guard(tmp_path):
    assert _guard("rm -rf build") == "deny"
    assert _guard("cd x && FOO=1 rm a") == "deny"
    assert _guard("find . -exec rm {} +") == "deny"
    assert _guard("git rm old.py") == "pass"
    assert _guard("grep -rn rm src") == "pass"
    assert _guard("scancel 12") == "ask"
    assert _guard("git push origin main -f") == "ask"
    assert _guard("git push origin main") == "pass"
    assert _guard("git reset --hard HEAD") == "ask"
    assert _guard("rm -rf build", {"trash": False, "ask": []}, tmp_path) == "pass"
    assert _guard("scancel 12", {"trash": True, "ask": ["force_push"]}, tmp_path) == "pass"


def test_save_command_is_valid_bash():
    cmd = permissions.save_command(permissions.parse("", ""))
    assert subprocess.run(["bash", "-n", "-c", cmd]).returncode == 0


def test_the_files_go_on_stdin_whole():
    p = permissions.parse(json.dumps({"env": {"KEY": "sk-1"}}), "")
    *lines, end = permissions.save_input(p).splitlines()
    sent = dict(zip(permissions.SENT, (base64.b64decode(x) for x in lines), strict=True))
    assert end == permissions.WHOLE and json.loads(sent["settings"]) == permissions.apply(p)
    assert sent["guard"].decode() == (FILES / "guard.py").read_text(encoding="utf-8")
    assert sent["trash"].decode() == (FILES / "trash").read_text(encoding="utf-8")
    assert json.loads(sent["conf"])["trash"] is True and sent["note"].decode() == permissions.TRASH_NOTE
    command = permissions.save_command(p)
    assert not any(x in command for x in lines) and "sk-1" not in command


def _saved(home, given):
    """The save with given on its stdin; (its exit code, every file in the home folder but the lock)."""
    p = permissions.parse((home / permissions.SETTINGS).read_text(), "")
    code = subprocess.run(["bash", "-c", permissions.save_command(p)], input=given(p).encode(), capture_output=True,
                          env={**os.environ, "HOME": str(home)}).returncode
    return code, {str(f.relative_to(home)): f.read_bytes() for f in home.rglob("*")
                  if f.is_file() and f.name != Path(permissions.LOCK).name}


@pytest.mark.parametrize("keep", [0, 0.01, 0.2, 0.5, 0.99, -1, -9])
def test_a_save_that_was_cut_off_changes_nothing(tmp_path, keep):
    """keep: how much of it arrives (a share, or all but the last few characters)."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / permissions.SETTINGS).write_text('{"theme": "dark"}')

    def given(p):
        text = permissions.save_input(p)
        return text[:keep if keep < 0 else int(len(text) * keep)]
    code, files = _saved(tmp_path, given)
    assert code == 1 and files == {permissions.SETTINGS: b'{"theme": "dark"}'}


def test_a_save_stops_at_the_first_file_it_cant_write(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / permissions.SETTINGS).write_text("not JSON")
    (tmp_path / f"{permissions.SETTINGS}.new").mkdir()  # nothing can be written there
    code, files = _saved(tmp_path, permissions.save_input)
    assert code != 0 and files.pop(f"{permissions.SETTINGS}.bak") == b"not JSON"
    assert files.pop(next(f for f in files if ".unread-" in f)) == b"not JSON"
    assert files == {permissions.SETTINGS: b"not JSON"}


@pytest.mark.parametrize("there", [True, False, "a link"])
def test_a_save_on_a_mac(tmp_path, monkeypatch, there):
    """Its own tools: no flock (a lock folder instead, gone after the save), and other options."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    at = home / permissions.SETTINGS
    if there:
        kept = tmp_path / "dotfiles.json" if there == "a link" else at
        kept.write_text('{"theme": "dark"}')
        if there == "a link":
            at.symlink_to(kept)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", mac_alone(tmp_path / "mac"))
    ssh = LocalShell()
    permissions.save(ssh, permissions.read(ssh))
    assert json.loads(at.read_text()).get("theme") == ("dark" if there else None)
    assert at.is_symlink() == (there == "a link")
    assert (home / permissions.TRASH).read_bytes() == (FILES / "trash").read_bytes()
    assert (home / permissions.GUARD).read_bytes() == (FILES / "guard.py").read_bytes()
    assert (home / permissions.CLAUDE_MD).read_text() == "\n" + permissions.TRASH_NOTE
    assert not (home / f"{permissions.LOCK}.d").exists()
    (home / permissions.TRASH).write_text("# mine\n")
    assert permissions.renew(ssh, permissions.read(ssh)) == [("trash", permissions.TRASH)]


def test_a_change_made_meanwhile_is_kept_on_a_mac(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", mac_alone(tmp_path / "mac"))
    (tmp_path / ".claude").mkdir()
    at, ssh = tmp_path / permissions.SETTINGS, LocalShell()
    at.write_text("{}")
    p = permissions.read(ssh)
    at.write_text('{"theme": "dark"}')
    with pytest.raises(OSError, match="changed meanwhile"):
        permissions.save(ssh, p, expect=p.read_as)
    assert at.read_text() == '{"theme": "dark"}'


# What a save needs besides something to make a sum with
FEW = ("base64", "bash", "cat", "chmod", "cp", "cut", "date", "dirname", "grep", "mkdir", "mktemp", "mv", "readlink",
       "rm", "rmdir", "sh", "sleep")


@pytest.mark.parametrize("tool", ["sha256sum", "shasum", "python3", "openssl"])
def test_with_any_tool_a_change_made_meanwhile_is_kept(tmp_path, monkeypatch, tool):
    if tool != "shasum" and not shutil.which(tool):  # shasum has a stand-in
        pytest.skip(f"no {tool} here")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", only_tools(tmp_path / "few", *FEW, tool))
    (tmp_path / ".claude").mkdir()
    at, ssh = tmp_path / permissions.SETTINGS, LocalShell()
    none = permissions.read(ssh)
    assert none.read_as == ""
    at.write_text("{}")
    p = permissions.read(ssh)
    assert p.read_as == hashlib.sha256(b"{}").hexdigest()
    at.write_text('{"theme": "dark"}')
    for old in (none, p):
        with pytest.raises(OSError, match=r"settings\.json changed meanwhile"):
            permissions.save(ssh, old, expect=old.read_as)
    assert at.read_text() == '{"theme": "dark"}'
    p = permissions.read(ssh)
    permissions.save(ssh, p, expect=p.read_as)
    assert json.loads(at.read_text())["theme"] == "dark" and (tmp_path / permissions.TRASH).exists()


def test_with_no_tool_nothing_is_written_over(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", only_tools(tmp_path / "few", *FEW))
    (tmp_path / ".claude").mkdir()
    at, ssh = tmp_path / permissions.SETTINGS, LocalShell()
    none = permissions.read(ssh)
    at.write_text('{"theme": "dark"}')
    now = permissions.read(ssh)
    assert (none.read_as, now.read_as) == ("", "?")
    for p in (none, now):
        with pytest.raises(OSError, match="can't tell whether settings.json changed"):
            permissions.save(ssh, p, expect=p.read_as)
    assert at.read_text() == '{"theme": "dark"}' and not (tmp_path / permissions.TRASH).exists()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads every file")
def test_settings_that_cant_be_read_are_not_written_over(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude").mkdir()
    at, ssh = tmp_path / permissions.SETTINGS, LocalShell()
    at.write_text('{"theme": "dark"}')
    at.chmod(0)
    p = permissions.read(ssh)
    assert p.read_as == "?"
    with pytest.raises(OSError, match="can't tell whether settings.json changed"):
        permissions.save(ssh, p, expect=p.read_as)
    at.chmod(0o600)
    assert at.read_text() == '{"theme": "dark"}'


def test_trash_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", str(FILES / "trash")]).returncode == 0


@on_linux_cluster
def test_a_key_is_set_only_while_no_one_else_saves(tmp_path):
    """The remote-control switch and the Permissions page write one settings.json: each waits for the other."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"model": "opus"}')
    lock = tmp_path / permissions.LOCK
    flock = shutil.which("flock")
    env = {**os.environ, "HOME": str(tmp_path)}
    if flock:
        held = subprocess.Popen(["flock", str(lock), "sh", "-c", "echo held; read x"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        assert held.stdout.readline() == "held\n"
    else:
        Path(f"{lock}.d").mkdir()
    p = subprocess.Popen(["bash", "-c", permissions.set_key_command("remoteControlAtStartup", True)], env=env)
    with pytest.raises(subprocess.TimeoutExpired):
        p.wait(timeout=2)
    assert "remote" not in (tmp_path / ".claude" / "settings.json").read_text()
    if flock:
        held.communicate("\n", timeout=20)
    else:
        Path(f"{lock}.d").rmdir()
    assert p.wait(timeout=30) == 0
    assert json.loads((tmp_path / ".claude" / "settings.json").read_text()) == {
        "model": "opus", "remoteControlAtStartup": True}


def test_set_key_keeps_other_settings(tmp_path):
    home = tmp_path
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text('{"theme": "dark"}')
    cmd = permissions.set_key_command("remoteControlAtStartup", True)
    assert subprocess.run(["bash", "-c", cmd], env={"HOME": str(home), "PATH": "/usr/bin:/bin"}).returncode == 0
    assert json.loads((home / ".claude" / "settings.json").read_text()) == {"theme": "dark",
                                                                          "remoteControlAtStartup": True}


def unowned_top(tmp_path) -> Path:
    """A folder to write to that isn't yours, nor are its parents: near tmp_path, else /tmp. Where there is none (a
    node whose /tmp is yours), the trash would pick a folder above the test's own, so the test is skipped there."""
    def yours(p):
        return p.stat().st_uid == os.getuid()
    tops = [p for p in reversed(tmp_path.resolve().parents) if os.access(p, os.W_OK)]
    base = next((p for p in [*tops, Path("/tmp").resolve()] if not yours(p) and not any(map(yours, p.parents))), None)
    if base is None:
        pytest.skip("no folder to write to here whose parents aren't yours (this /tmp is yours)")
    return base


@pytest.fixture
def own_top(tmp_path):
    """A folder of the test's own whose parent isn't yours, so the trash puts its .trash in it (its highest folder
    of yours on that disk) and the test cleans up only in it: tmp_path's own parents are yours (pytest-of-<you>)."""
    top = Path(tempfile.mkdtemp(prefix="hpchub-trash-", dir=unowned_top(tmp_path)))
    yield top
    shutil.rmtree(top, ignore_errors=True)


def test_the_trash_tests_skip_where_every_folder_to_write_to_is_yours(tmp_path, monkeypatch):
    """On a node whose /tmp is your own (as on some compute nodes) there is no folder whose parents aren't yours, so
    the trash tests are skipped there, not failed."""
    monkeypatch.setattr(os, "getuid", lambda: 0)  # everything from / down is "yours"
    with pytest.raises(pytest.skip.Exception):
        unowned_top(tmp_path)


def test_trash_keeps_files_on_their_own_disk(own_top):
    tmp_path = own_top
    home, work = tmp_path / "home", tmp_path / "work" / "proj"
    home.mkdir()
    work.mkdir(parents=True)
    (work / "a.txt").write_text("hi")
    env = {"HOME": str(home), "USER": "me", "PATH": "/usr/bin:/bin"}

    def run(*args):
        return subprocess.run(["bash", str(FILES / "trash"), *args], env=env, capture_output=True, text=True)
    assert run(str(work / "a.txt")).returncode == 0 and not (work / "a.txt").exists()
    assert "a.txt" in run("--list").stdout
    assert all(Path(b).is_relative_to(tmp_path) for b in (home / ".trash" / ".bins").read_text().split())


def test_settings_go_on_stdin_not_the_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = permissions.parse(json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-secret"}}), "")
    assert "sk-secret" not in permissions.save_command(p)  # ps on the login node shows command lines
    permissions.save(LocalShell(), p)
    saved = json.loads((tmp_path / permissions.SETTINGS).read_text())
    assert saved["env"]["ANTHROPIC_API_KEY"] == "sk-secret" and "Bash(trash:*)" in saved["permissions"]["allow"]


def test_settings_written_private(tmp_path, monkeypatch):
    import os
    import stat
    import subprocess as sp

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude").mkdir()
    (tmp_path / permissions.SETTINGS).write_text("{}")
    os.chmod(tmp_path / permissions.SETTINGS, 0o644)
    permissions.save(LocalShell(), permissions.parse("{}", ""))
    assert stat.S_IMODE(os.stat(tmp_path / permissions.SETTINGS).st_mode) == 0o600
    sp.run(["bash", "-c", permissions.set_key_command("remoteControlAtStartup", True)], check=True)
    assert stat.S_IMODE(os.stat(tmp_path / permissions.SETTINGS).st_mode) == 0o600


def test_remote_off_turns_off_resumed_chats_too(tmp_path, monkeypatch):
    import subprocess as sp

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude").mkdir()
    (tmp_path / permissions.SETTINGS).write_text('{"theme": "dark"}')

    class Shell(LocalShell):
        def run(self, command, timeout=60, fast=None):
            return sp.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout)
        on_login = run
    permissions.set_remote(Shell(), "remoteControlAtStartup", False)
    s = json.loads((tmp_path / permissions.SETTINGS).read_text())
    assert s == {"theme": "dark", "remoteControlAtStartup": False, "disableRemoteControl": True}
    permissions.set_remote(Shell(), "remoteControlAtStartup", True)
    s = json.loads((tmp_path / permissions.SETTINGS).read_text())
    assert s["remoteControlAtStartup"] is True and s["disableRemoteControl"] is False


def test_trash_keeps_files_private(own_top):
    """every .trash is 0700, made so and made so again when an older trash made it 0755."""
    tmp_path = own_top
    home, private = tmp_path / "home", tmp_path / "work" / "secret"
    home.mkdir()
    private.mkdir(parents=True)
    private.chmod(0o700)
    (private / "key.txt").write_text("hi")
    (private / "notes.txt").write_text("hi")
    env = {"HOME": str(home), "USER": "jdoe", "PATH": "/usr/bin:/bin"}

    def run(*args):
        return subprocess.run(["bash", "-c", 'umask 022; exec bash "$@"', "_", str(FILES / "trash"), *args], env=env,
                              capture_output=True, text=True)
    assert run(str(private / "key.txt")).returncode == 0
    bins = (home / ".trash" / ".bins").read_text().split()
    for b in {str(home / ".trash"), *bins}:
        assert (Path(b).stat().st_mode & 0o777) == 0o700, b
    Path(bins[0]).chmod(0o755)  # as an older trash left it
    assert run(str(private / "notes.txt")).returncode == 0
    assert (Path(bins[0]).stat().st_mode & 0o777) == 0o700
    assert all(Path(b).is_relative_to(tmp_path) for b in bins)
