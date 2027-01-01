"""What HPC Hub puts among a person's own files in their home folder: replaced only while it is exactly a file HPC Hub
shipped. A changed one, a link or another program stays, and the page and the log say so (test_own_trash.py: the trash
command)."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.agents import notes, permissions, shipped, skills
from hpc_hub.agents.guard_files import remote_lock
from hpc_hub.agents.lock import remote
from hpc_hub.api.methods.latex.github import install_gh
from hpc_hub.compute import job_size
from hpc_hub.multirun import install
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster
ROOT = Path(permissions.__file__).parents[2]
FILES = {"trash": permissions.FILES / "trash", "guard": permissions.FILES / "guard.py",
         "lock": permissions.FILES / "remote_lock.py", "hpchub": install.COMMAND}
NOW = {**{k: f.read_text(encoding="utf-8") for k, f in FILES.items()}, "size": job_size.LAUNCHER,
       "skill": install.skill_text()}
EACH = [(name, path) for name, paths in shipped.PATHS.items() for path in paths]
OURS = f"python3 -I ~/{permissions.GUARD}"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(shipped, "_told", set())
    for d in (".claude", ".codex", ".cursor", ".gemini/config"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def settings(home, data=None):
    f = home / permissions.SETTINGS
    if data is not None:
        f.write_text(data if isinstance(data, str) else json.dumps(data))
    return json.loads(f.read_text())


def every_way(home):
    """Save on the Permissions page, what runs before a chat, and the lock's settings."""
    ssh = LocalShell()
    permissions.save(ssh, permissions.read(ssh))
    permissions.migrate_quietly(ssh)
    notes.prepare(ssh)
    assert ssh.run(remote._install_bin(ssh)).returncode == 0


@pytest.mark.parametrize("name", NOW)
def test_the_first_sum_is_the_file_as_it_is_now(name):
    """Changed it? Put its new sum first in shipped.SUMS and keep the older ones, or the installed ones never update."""
    sums = shipped.SUMS[name]
    assert sums[0] == hashlib.sha256(NOW[name].encode()).hexdigest() and len(set(sums)) == len(sums)


@pytest.mark.parametrize("name", FILES)
def test_every_version_in_the_history_is_known(name):
    def git(*args):
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)
    at = str(FILES[name].relative_to(ROOT))
    paths = (at, at.replace("agents/", ""))
    commits = git("log", "--format=%h", "--", *paths).stdout.decode().split()
    if len(commits) < 2:
        pytest.skip("no history here (a shallow checkout or a copy)")
    texts = {r.stdout for c in commits for p in paths if (r := git("show", f"{c}:{p}")).returncode == 0}
    assert {hashlib.sha256(x).hexdigest() for x in texts} <= set(shipped.SUMS[name])
    sent = [x for x in texts if f"/{name}" != "/hpchub"]  # that one was always read as UTF-8
    assert {hashlib.sha256(x.decode("cp1252").encode()).hexdigest() for x in sent} <= set(shipped.SUMS[name])


def test_what_goes_to_a_cluster_is_read_as_utf8():
    """On Windows a file read without naming the encoding is cp1252."""
    code = ("from hpc_hub.agents import permissions; from hpc_hub.agents.lock import remote\n"
            "from hpc_hub.backup import scan; from hpc_hub.compute import job_size\n"
            "from hpc_hub.multirun import install\n"
            "job_size.install_line(); install.install_line(); install.skill_text(); scan.remote_source('context')\n"
            "remote._install_bin(None); permissions.save_input(permissions.Permissions())")
    res = subprocess.run([sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-c", code],
                         cwd=ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("python", [True, False])
def test_a_cluster_without_sha256sum(home, tmp_path, monkeypatch, python):
    bin_ = tmp_path / "few"
    bin_.mkdir()
    for x in ("bash", "sh", "cut", "mkdir", "dirname", "mktemp", "base64", "mv", "rm", "chmod", *["python3"] * python):
        (bin_ / x).symlink_to(shutil.which(x))
    f = home / install.BIN
    f.parent.mkdir(parents=True)
    f.write_text(NOW["hpchub"])
    monkeypatch.setenv("PATH", str(bin_))
    assert shipped.theirs(LocalShell()) == ([] if python else [("unknown", install.BIN)])


@pytest.mark.parametrize("python, says", [
    (True, "Your own or changed"), (False, "no sha256sum, shasum, python3 or openssl")])
def test_setting_up_the_lock_says_what_is_known_of_the_file(home, tmp_path, monkeypatch, python, says):
    bin_ = tmp_path / "few"
    bin_.mkdir()
    for x in ("bash", "sh", "cut", "mkdir", "dirname", "mktemp", "base64", "mv", "rm", "chmod", *["python3"] * python):
        (bin_ / x).symlink_to(shutil.which(x))
    f = home / remote.BIN
    f.parent.mkdir(parents=True)
    f.write_text("#!/bin/sh\n")
    monkeypatch.setenv("PATH", str(bin_))
    with pytest.raises(OSError, match=says):
        remote.install(LocalShell(), remote.new_secret())
    assert f.read_text() == "#!/bin/sh\n"


@pytest.mark.parametrize("name, path", EACH)
def test_a_changed_one_stays_and_an_older_one_of_ours_is_replaced(home, monkeypatch, name, path):
    f = home / path
    every_way(home)
    assert f.read_text() == NOW[name]
    for text in (NOW[name] + "# mine\n", "another program\n", ""):
        f.write_text(text)
        every_way(home)
        assert f.read_text() == text
    assert (name, path) in permissions.renew(LocalShell(), permissions.read(LocalShell()))
    monkeypatch.setitem(shipped.SUMS, name, (*shipped.SUMS[name], hashlib.sha256(b"older\n").hexdigest()))
    f.write_text("older\n")
    every_way(home)
    assert f.read_text() == NOW[name] and not list(f.parent.glob("*.new*"))


def test_a_change_saved_while_the_new_one_is_written_stays(home, tmp_path):
    f, bin_ = home / install.BIN, tmp_path / "stubs"
    f.parent.mkdir(parents=True)
    bin_.mkdir()
    (bin_ / "base64").write_text(f'#!/bin/bash\necho mine > "{f}"; exec /usr/bin/base64 "$@"\n')
    (bin_ / "base64").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}"}
    assert subprocess.run(["bash", "-c", install.command_line()], env=env).returncode == 0
    assert f.read_text() == "mine\n" and os.listdir(f.parent) == ["hpchub"]


def test_many_at_once_never_leave_half_a_file(home):
    started = [subprocess.Popen(["bash", "-c", install.install_line()]) for _ in range(12)]
    assert [p.wait(timeout=60) for p in started] == [0] * 12
    assert (home / install.BIN).read_text() == NOW["hpchub"] and os.access(home / install.BIN, os.X_OK)
    assert os.listdir(home / ".local/bin") == ["hpchub"]


@pytest.mark.parametrize("name, path", EACH)
def test_a_link_stays_a_link(home, monkeypatch, name, path):
    monkeypatch.setitem(shipped.SUMS, name, (*shipped.SUMS[name], hashlib.sha256(b"older\n").hexdigest()))
    dot = home / "dot"
    dot.write_text("older\n")
    (home / path).parent.mkdir(parents=True, exist_ok=True)
    (home / path).symlink_to(dot)
    every_way(home)
    assert os.readlink(home / path) == str(dot) and dot.read_text() == "older\n"


def test_the_narrowing_of_the_old_list_keeps_a_changed_guard(home):
    old = [f"Bash({c}:*)" for c in permissions.PAST_DEFAULTS[0]]
    settings(home, {"permissions": {"allow": old}, "hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": OURS}]}]}})
    guard = home / permissions.GUARD
    guard.parent.mkdir()
    guard.write_text("# mine\n")
    assert permissions.migrate(LocalShell()) is True and guard.read_text() == "# mine\n"


def test_a_new_lock_never_starts_on_a_program_of_yours(home):
    f = home / remote.BIN
    f.parent.mkdir(parents=True)
    f.write_text("#!/bin/sh\ntouch ~/ran\n")
    f.chmod(0o755)
    with pytest.raises(OSError, match="another name"):
        remote.install(LocalShell(), remote.new_secret())
    assert not (home / "ran").exists() and not (home / permissions.SETTINGS).exists()


def test_your_hooks_and_what_we_dont_know_in_our_entries_stay(home):
    mine = {"type": "command", "command": "python3 ~/tools/my_guard.py"}
    settings(home, {"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [mine, {"type": "command", "command": OURS.replace(" -I", ""), "timeout": 9}]}]}})
    (home / permissions.GUARD_CONF).parent.mkdir(exist_ok=True)
    (home / permissions.GUARD_CONF).write_text('{"trash": true, "ask": [], "mine": 1}')
    every_way(home)
    assert settings(home)["hooks"]["PreToolUse"] == [
        {"matcher": "Bash", "hooks": [mine, {"type": "command", "command": OURS, "timeout": 9}]}]
    assert json.loads((home / permissions.GUARD_CONF).read_text())["mine"] == 1


def test_our_hook_under_another_matcher_doesnt_count(home):
    settings(home, {"hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": OURS}]}]}})
    every_way(home)
    assert [e["matcher"] for e in settings(home)["hooks"]["PreToolUse"]] == ["Edit", "Bash"]


def test_the_lock_leaves_another_hook_in_its_entry():
    mine = {"type": "command", "command": "my-hook"}
    s = {"hooks": {"UserPromptSubmit": [{"hooks": [mine, {"type": "command", "command": "remote-lock hook"}]}]}}
    s = remote_lock.add_hook(s, "remote-lock hook", "/x")
    assert s["hooks"]["UserPromptSubmit"][0] == {"hooks": [mine]} and len(s["hooks"]["UserPromptSubmit"]) == 2
    assert remote_lock.remove_hook(s, "/x") == {"hooks": {"UserPromptSubmit": [{"hooks": [mine]}]}}


def test_a_linked_settings_file_stays_a_link(home):
    dot = home / "dot.json"
    dot.write_text('{"theme": "dark"}')
    (home / permissions.SETTINGS).symlink_to(dot)
    every_way(home)
    assert LocalShell().run(permissions.set_key_command("remoteControlAtStartup", True)).returncode == 0
    remote_lock.edit_settings(lambda s: remote_lock.add_hook(s, "remote-lock hook", "/x"))
    s = json.loads(dot.read_text())
    assert (home / permissions.SETTINGS).is_symlink() and s["theme"] == "dark" and s["remoteControlAtStartup"] is True
    assert "remote-lock" in json.dumps(s) and "guard.py" in json.dumps(s)


@pytest.mark.parametrize("text", ['{"model": "opus",}', "[1]"])
def test_settings_that_cant_be_read_are_never_lost(home, text):
    f = home / permissions.SETTINGS
    f.write_text(text)
    res = LocalShell().run(permissions.set_key_command("remoteControlAtStartup", True))
    assert res.returncode != 0 and "Fix it first" in res.stderr and f.read_text() == text
    for _ in range(2):  # the second save writes over settings.json.bak
        permissions.save(LocalShell(), permissions.read(LocalShell()))
    assert [x.read_text() for x in f.parent.glob("settings.json.unread-*")] == [text]


def test_a_note_you_took_out_of_claude_md_stays_out(home):
    every_way(home)
    note = home / permissions.CLAUDE_MD
    assert "Use `trash" in note.read_text()
    note.write_text("# mine\n")
    every_way(home)
    assert note.read_text() == "# mine\n"


def test_job_size_notes_you_changed_stay(home):
    gemini, claude = home / ".gemini/GEMINI.md", home / permissions.CLAUDE_MD
    changed = f"{notes.BEGIN}\n{notes.JOB_SIZE}- Mine: never more than 8G.\n{notes.END}\n"
    for f in (gemini, claude):
        f.write_text(changed)
    notes.prepare(LocalShell())
    assert gemini.read_text() == changed and claude.read_text() == changed
    assert hashlib.sha256(notes.JOB_SIZE.encode()).hexdigest() == notes.PAST  # changed it? keep the older one known


@pytest.mark.parametrize("way", ["on the cluster", "from here"])
def test_a_skill_installed_again_keeps_the_one_you_changed(home, tmp_path, way):
    src = tmp_path / "catalog" / "pdf"
    src.mkdir(parents=True)
    (src / "SKILL.md").write_text("new")
    there = home / ".claude/skills/pdf"
    there.mkdir(parents=True)
    (there / "SKILL.md").write_text("mine")
    sk = skills.Skill(str(src), "pdf")
    if way == "from here":
        skills.install_local(LocalShell(), [sk], ["claude"])
    else:
        assert LocalShell().run(skills.install_command([sk], ["claude"])).returncode == 0
    assert (there / "SKILL.md").read_text() == "new"
    assert [f.read_text() for f in (home / ".hpc-hub/old-skills").rglob("SKILL.md")] == ["mine"]


def test_a_skill_is_installed_again_while_the_clock_ticks(home, tmp_path, monkeypatch):
    for d in (tmp_path / "pdf", home / ".claude/skills/pdf", tmp_path / "stubs"):
        d.mkdir(parents=True)
    (tmp_path / "stubs" / "date").write_text(f'#!/bin/bash\necho x >> {tmp_path}/n; wc -l < {tmp_path}/n\n')
    (tmp_path / "stubs" / "date").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}/stubs:{os.environ['PATH']}")
    res = LocalShell().run(skills.install_command([skills.Skill(str(tmp_path / "pdf"), "pdf")], ["claude"]))
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("link", [True, False])
def test_a_gh_that_is_a_link_or_script_of_yours_stays(home, link):
    gh = home / ".local/bin/gh"
    gh.parent.mkdir(parents=True)
    script = home / "my-gh" if link else gh
    script.write_text("#!/bin/sh\n")
    if link:
        gh.symlink_to(script)
    res = subprocess.run(["bash", "-c", f"curl() {{ false; }}; {install_gh()}"], capture_output=True, text=True)
    assert res.returncode != 0 and "stays as it is" in res.stdout and script.read_text() == "#!/bin/sh\n"


WRITES_NO = 'while [ $# -gt 0 ]; do [ "$1" = -o ] && echo no > "$2"; shift; done; true'


@pytest.mark.parametrize("curl,why", [("return 7", "net"), ("return 6", "net"), ("return 28", "net"),
                                      ("return 18", "net"), ("return 23", "save"),
                                      ("return 22", "download"), (WRITES_NO, "sum")])
def test_a_gh_that_cant_be_installed_says_why_and_the_old_one_stays(home, curl, why):
    gh = home / ".local/bin/gh"
    gh.parent.mkdir(parents=True)
    gh.write_bytes(b"\x7fELF old")
    res = subprocess.run(["bash", "-c", f"set -o pipefail; curl() {{ {curl}; }}; {install_gh()} || echo \"why=$why\""],
                         capture_output=True, text=True)
    assert res.stdout.splitlines()[-1] == f"why={why}" and gh.read_bytes() == b"\x7fELF old"
