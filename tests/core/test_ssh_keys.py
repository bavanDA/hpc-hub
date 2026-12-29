"""The phone's SSH key: made on the desktop, saved on the phone, added once to the cluster."""

import os
import shutil
import stat
import subprocess
import sys
import time

import pytest

from hpc_hub.core import ssh_keys


def test_saved_key_matches_its_public_line(monkeypatch, tmp_path):
    monkeypatch.setattr(ssh_keys.Path, "home", lambda: tmp_path)
    seed = ssh_keys.new()
    line = ssh_keys.public_line(seed)
    assert line.startswith("ssh-ed25519 ") and line.endswith(" " + ssh_keys.COMMENT)
    ssh_keys.save(seed)
    key = ssh_keys.key_path()
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert key.read_text().startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert key.with_name("id_ed25519.pub").read_text().strip() == line
    ssh_keys.save(ssh_keys.new())  # a new code replaces it
    assert key.with_name("id_ed25519.pub").read_text().strip() != line


def test_authorize_replaces_the_last_phone_key(tmp_path):
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAmine jdoe@laptop\nssh-ed25519 AAAAold hpc-hub-phone")  # no last newline

    def run(line):
        subprocess.run(["sh", "-c", ssh_keys.authorize_command(line)], env={"HOME": str(tmp_path)}, check=True)

    run("ssh-ed25519 AAAAnew hpc-hub-phone")
    assert keys.read_text() == ("ssh-ed25519 AAAAmine jdoe@laptop\n"
                                f"{ssh_keys.OPTIONS} ssh-ed25519 AAAAnew hpc-hub-phone\n")
    run("ssh-ed25519 AAAAnew hpc-hub-phone")
    assert keys.read_text().count("hpc-hub-phone") == 1
    assert not (tmp_path / ".ssh" / "authorized_keys.hpchub").exists()


def test_the_phone_key_gets_only_what_the_phone_uses(tmp_path):
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAmine jdoe@laptop\nrestrict,pty ssh-ed25519 AAAAold hpc-hub-phone\n")
    line = ssh_keys.public_line(ssh_keys.new())
    subprocess.run(["sh", "-c", ssh_keys.authorize_command(line)], env={"HOME": str(tmp_path)}, check=True)
    lines = keys.read_text().splitlines()
    assert lines == ["ssh-ed25519 AAAAmine jdoe@laptop", f"{ssh_keys.OPTIONS} {line}"]
    assert ssh_keys.OPTIONS == "restrict,pty,port-forwarding"  # terminals, commands, VS Code's and links' forwards
    if shutil.which("ssh-keygen"):  # OpenSSH reads the line, options and all
        only = tmp_path / "phone"
        only.write_text(lines[1] + "\n")
        out = subprocess.run(["ssh-keygen", "-lf", str(only)], capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout.rstrip().endswith("hpc-hub-phone (ED25519)"), out


def test_a_phone_key_added_without_its_limits_gets_them_and_nothing_else_changes(tmp_path):
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAmine jdoe@laptop\nssh-ed25519 AAAA/old+key= hpc-hub-phone\n"
                    "ssh-rsa AAAAother jdoe@desk")
    keys.chmod(0o600)

    def run():
        subprocess.run(["sh", "-c", ssh_keys.restrict_command()], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                       check=True)
    run()
    assert keys.read_text().splitlines() == ["ssh-ed25519 AAAAmine jdoe@laptop",
                                             f"{ssh_keys.OPTIONS} ssh-ed25519 AAAA/old+key= hpc-hub-phone",
                                             "ssh-rsa AAAAother jdoe@desk"]
    if os.name != "nt":  # the file keeps its own mode (Windows: no such modes)
        assert stat.S_IMODE(keys.stat().st_mode) == 0o600
    before = keys.read_text()
    run()  # already limited: the same file
    assert keys.read_text() == before and not (tmp_path / ".ssh" / "authorized_keys.hpchub").exists()


def test_limiting_the_phone_key_leaves_a_file_without_one_alone(tmp_path):
    subprocess.run(["sh", "-c", ssh_keys.restrict_command()], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                   check=True)
    assert not (tmp_path / ".ssh").exists()


# -- authorized_keys is never left half written ------------------------------------------------------------------------

NEW = "ssh-ed25519 AAAAnew hpc-hub-phone"
MINE = "".join(f"ssh-ed25519 AAAA{n:060d} jdoe@laptop{n}\n" for n in range(60))  # over 4 KB


def _keys(home, text: str):
    keys = home / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_bytes(text.encode())
    return keys


def _run(home, command: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", "-c", command], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True, **kw)


def _both():
    return pytest.mark.parametrize("command", [ssh_keys.restrict_command(), ssh_keys.authorize_command(NEW)],
                                   ids=["restrict", "authorize"])


def _rounds(home, command: str) -> tuple[subprocess.CompletedProcess, int]:
    """How often it slept while it waited for a lock, a tenth of a second each: a busy computer adds none."""
    res = _with(home, command, _shims(home, sleep="echo >> \"$N\"; exec $REAL/sleep \"$@\""))
    slept = home / "sleep.n"
    return res, len(slept.read_text()) if slept.exists() else 0


def _said(text: str) -> str:
    """text as this system's sed writes it: Git's on Windows ends every line it reads with LF."""
    return text.replace("\r\n", "\n") if os.name == "nt" else text


def _nothing_left(keys) -> bool:
    return [p.name for p in keys.parent.iterdir()] == [keys.name]


@pytest.mark.parametrize("line", ["ssh-ed25519 AAAAold hpc-hub-phone\r\n", "ssh-ed25519 AAAAold hpc-hub-phone\r",
                                  "ssh-ed25519 AAAAold hpc-hub-phone \t\n", "  ssh-ed25519\tAAAAold  hpc-hub-phone\n"])
def test_a_phone_key_line_with_a_carriage_return_or_spaces_gets_its_limits(tmp_path, line):
    """A file edited on Windows ends its lines with CRLF. sshd takes such a line's key all the same."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAmine jdoe@laptop\r\n" + line)
    assert _run(tmp_path, ssh_keys.restrict_command()).returncode == 0
    got = keys.read_bytes().decode()
    assert got.startswith(_said("ssh-ed25519 AAAAmine jdoe@laptop\r\n") + ssh_keys.OPTIONS + " "), got
    assert got.rstrip("\n").endswith(_said(line).rstrip("\n")) and got.count(ssh_keys.OPTIONS) == 1
    assert _run(tmp_path, ssh_keys.restrict_command()).returncode == 0
    assert keys.read_bytes().decode() == got  # limited once


def test_a_new_phone_key_replaces_one_with_a_carriage_return(tmp_path):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAmine jdoe@laptop\r\nssh-ed25519 AAAAold hpc-hub-phone\r\n")
    assert _run(tmp_path, ssh_keys.authorize_command(NEW)).returncode == 0
    assert keys.read_bytes().decode() == _said("ssh-ed25519 AAAAmine jdoe@laptop\r\n") + f"{ssh_keys.OPTIONS} {NEW}\n"


def test_a_comment_that_isnt_utf8_loses_no_key(tmp_path):
    keys = _keys(tmp_path, "")
    keys.write_bytes(b"ssh-ed25519 AAAAmine jos\xe9@laptop\nssh-ed25519 AAAAold hpc-hub-phone\n")
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    subprocess.run(["sh", "-c", ssh_keys.authorize_command(NEW)], env=env, check=True)
    assert keys.read_bytes() == b"ssh-ed25519 AAAAmine jos\xe9@laptop\n" + f"{ssh_keys.OPTIONS} {NEW}\n".encode()


@pytest.mark.skipif(os.name == "nt", reason="a limit on file sizes stands in for a full home folder")
@_both()
def test_a_home_with_no_room_keeps_every_key(tmp_path, command):
    """A write that stops partway, as over quota: the file stays as it was, nothing is left beside it, and it fails."""
    import resource
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    before = keys.read_bytes()
    res = _run(tmp_path, command, restore_signals=False,  # SIGXFSZ stays ignored: the write fails instead
               preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024)))
    assert keys.read_bytes() == before
    assert res.returncode != 0 and "full" in res.stderr, res
    assert _nothing_left(keys)


@pytest.mark.skipif(os.name == "nt", reason="no such modes or inodes")
@_both()
def test_the_file_is_replaced_whole_and_keeps_its_mode(tmp_path, command):
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    keys.chmod(0o640)
    before = keys.stat()
    assert _run(tmp_path, command).returncode == 0
    after = keys.stat()
    assert after.st_ino != before.st_ino  # another file, renamed over it: a reader sees the old one or the new one
    assert stat.S_IMODE(after.st_mode) == stat.S_IMODE(before.st_mode)
    assert keys.read_text().startswith(MINE) and _nothing_left(keys)


@pytest.mark.skipif(os.name == "nt", reason="links")
@_both()
def test_links_stay_links(tmp_path, command):
    text = MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n"
    (tmp_path / ".ssh").mkdir()
    (tmp_path / "dotfiles").mkdir()
    real = tmp_path / "dotfiles" / "keys"
    real.write_text(text)
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.symlink_to("../dotfiles/keys")
    assert _run(tmp_path, command).returncode == 0
    assert keys.is_symlink() and os.readlink(keys) == "../dotfiles/keys"
    assert real.read_text().startswith(MINE) and ssh_keys.OPTIONS in real.read_text()
    assert _nothing_left(keys) and _nothing_left(real)

    twin = tmp_path / "twin"  # a second name for the same file (a hard link)
    real.write_text(text)
    os.link(real, twin)
    assert _run(tmp_path, command).returncode == 0
    assert twin.samefile(real) and ssh_keys.OPTIONS in twin.read_text() and _nothing_left(real)


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "getuid") or os.getuid() == 0, reason="modes")
@_both()
def test_a_read_only_file_is_left_alone(tmp_path, command):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    keys.chmod(0o400)
    assert _run(tmp_path, command).returncode != 0
    assert keys.read_text() == "ssh-ed25519 AAAAold hpc-hub-phone\n" and _nothing_left(keys)



def _shims(tmp_path, **scripts: str) -> str:
    """A PATH where these programs are scripts of the test ($REAL: the real one's folder). Its wc puts spaces before
    the number, as the one of macOS and the BSDs does."""
    scripts.setdefault("wc", "$REAL/wc \"$@\" | sed 's/^/      /'")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in scripts.items():
        real = os.path.dirname(shutil.which(name, path="/usr/bin:/bin") or "/usr/bin/x")
        (bin_ / name).write_text(f"#!/bin/sh\nREAL={real}\nK={tmp_path}/.ssh/authorized_keys\n"
                                 f"N={tmp_path}/{name}.n\n{body}\n")
        (bin_ / name).chmod(0o755)
    return f"{bin_}:/usr/bin:/bin"


def _with(home, command: str, path: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/sh", "-c", command], env={"HOME": str(home), "PATH": path}, capture_output=True,
                          text=True, timeout=60)


PARTLY = "head -c 100 \"$from\" > \"$K\"; exit 1"  # room for 100 bytes only
# both ways to write a file in place; the write that $STOP lets through goes to the real program
CAT = "from=$1; case $1 in *.hpchub.*) " + PARTLY + ";; esac; exec $REAL/cat \"$@\""
DD = ("from=; to=; for a; do case $a in if=*) from=${a#if=};; of=*) to=${a#of=};; esac; done; "
      "case $to in *.hpchub.*) exec $REAL/dd \"$@\";; esac; echo >> \"$N\"; "
      "if [ $(wc -l < \"$N\") -le %d ]; then " + PARTLY + "; fi; exec $REAL/dd \"$@\"")
posix = pytest.mark.skipif(os.name == "nt", reason="scripts stand in for the cluster's programs")


@posix
@_both()
def test_a_file_with_two_names_that_cant_be_written_whole_is_put_back(tmp_path, command):
    """Renaming would part a hard link's names, so that file is written in place: when that stops partway, the file
    gets its own lines back (blank ones may follow them)."""
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    before = keys.read_bytes()
    os.link(keys, tmp_path / "twin")
    res = _with(tmp_path, command, _shims(tmp_path, cat=CAT, dd=DD % 1))
    assert keys.read_bytes().rstrip(b"\n") + b"\n" == before and keys.samefile(tmp_path / "twin")
    assert res.returncode != 0 and "as they were" in res.stderr and _nothing_left(keys), res


ADDED = "ssh-ed25519 AAAAadded x@y\n"


@posix
@_both()
@pytest.mark.parametrize("when", ["before", "after", "partly"])
def test_a_key_added_while_a_file_with_two_names_is_written_is_kept(tmp_path, command, when):
    """partly: the write stops halfway too, so the old lines are put back. The added key stays, and it isn't said that
    the file is as it was."""
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    os.link(keys, tmp_path / "twin")
    add = f"echo {ADDED.strip()} >> \"$K\""
    write = {"before": f"{add}; exec $REAL/dd \"$@\"", "after": f"$REAL/dd \"$@\"; {add}; exit 0",
             "partly": f"$REAL/dd \"$@\" bs=100 count=1; {add}; exit 1"}[when]
    dd = ("from=; to=; for a; do case $a in if=*) from=${a#if=};; of=*) to=${a#of=};; esac; done; "
          "case $from:$to in *.hpchub.*:*.hpchub.*|/dev/null:*) exec $REAL/dd \"$@\";; *.hpchub.*:*) ;; "
          "*) exec $REAL/dd \"$@\";; esac; "
          f"echo >> \"$N\"; [ $(wc -l < \"$N\") -gt 1 ] || {{ {write}; }}; exec $REAL/dd \"$@\"")
    res = _with(tmp_path, command, _shims(tmp_path, dd=dd))
    got = keys.read_text()
    assert got.startswith(MINE) and got.count(ADDED) == 1 and keys.samefile(tmp_path / "twin"), (got[-300:], res)
    assert _nothing_left(keys) and (res.returncode == 0) == (when != "partly") == (ssh_keys.OPTIONS in got), res
    assert "left as it was" not in res.stderr


@posix
def test_a_file_with_two_names_gets_no_more_blank_lines_each_time(tmp_path):
    keys = _keys(tmp_path, MINE)
    os.link(keys, tmp_path / "twin")
    for n in range(4):
        assert _run(tmp_path, ssh_keys.authorize_command(f"ssh-ed25519 AAAAnew{n} hpc-hub-phone")).returncode == 0
    lines = keys.read_text().splitlines()
    assert [line for line in lines if line] == [*MINE.splitlines(),
                                                f"{ssh_keys.OPTIONS} ssh-ed25519 AAAAnew3 hpc-hub-phone"]
    assert lines.count("") <= 1


@posix
@_both()
def test_a_file_that_cant_be_put_back_either_names_the_copy_that_is_whole(tmp_path, command):
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    os.link(keys, tmp_path / "twin")
    res = _with(tmp_path, command, _shims(tmp_path, cat=CAT, dd=DD % 99))
    copy, = [p for p in keys.parent.iterdir() if p != keys]
    assert copy.read_text().startswith(MINE) and ssh_keys.OPTIONS in copy.read_text()
    assert res.returncode != 0 and res.stderr.startswith(str(copy)), res  # first, so no cut takes it off


@posix
@_both()
@pytest.mark.parametrize("times", [1, 99])
def test_a_key_added_meanwhile_is_kept(tmp_path, command, times):
    """ssh-copy-id adds a key while the new file is being made: it starts over with that key too,
    and gives up, changing nothing, when that goes on."""
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    add = (f"echo >> \"$N\"; [ $(wc -l < \"$N\") -gt {times} ] || "
           "echo ssh-ed25519 AAAAadded$(($(wc -l < \"$N\"))) x@y >> \"$K\"; exec $REAL/cp \"$@\"")
    res = _with(tmp_path, command, _shims(tmp_path, cp=add))
    got = keys.read_text()
    assert got.startswith(MINE) and "AAAAadded1 x@y\n" in got and _nothing_left(keys)
    assert (res.returncode == 0) == (times == 1) == (ssh_keys.OPTIONS in got), res


@posix
@pytest.mark.parametrize("times", [1, 99])
def test_a_phone_key_another_computer_wrote_over_is_added_again_or_said(tmp_path, times):
    """Another computer's sign-in can put its own version of the file there right after ours: the key is looked for
    before it is said to be there."""
    keys = _keys(tmp_path, MINE)
    over = (f"$REAL/mv \"$@\"; echo >> \"$N\"; [ $(wc -l < \"$N\") -gt {times} ] || "
            f"$REAL/cp {tmp_path}/theirs \"$K\"")
    (tmp_path / "theirs").write_text(MINE)
    res = _with(tmp_path, ssh_keys.authorize_command(NEW), _shims(tmp_path, mv=over))
    assert keys.read_text().startswith(MINE)
    assert (res.returncode == 0) == (times == 1) == (NEW in keys.read_text()), res


@posix
@_both()
def test_one_command_waits_for_another(tmp_path, command):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    lock = keys.with_name("authorized_keys.hpchub.lock")  # another one of ours is at it
    lock.mkdir()
    with subprocess.Popen(["sh", "-c", command], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}) as p:
        time.sleep(1)
        assert p.poll() is None and ssh_keys.OPTIONS not in keys.read_text()
        lock.rmdir()
        assert p.wait(60) == 0
    assert ssh_keys.OPTIONS in keys.read_text() and _nothing_left(keys)


def _lock_of(keys, holder: str):
    lock = keys.with_name("authorized_keys.hpchub.lock")
    (lock / holder).mkdir(parents=True)
    return lock


@posix
def test_the_lock_of_a_command_still_at_work_is_never_taken(tmp_path):
    """A slow one (a home folder that hangs): the other one waits, then says so."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    before = keys.read_bytes()
    lock = _lock_of(keys, f"{os.uname().nodename}.{os.getpid()}")
    res = _run(tmp_path, ssh_keys.restrict_command(), timeout=60)
    assert res.returncode != 0 and "another" in res.stderr.lower(), res
    assert keys.read_bytes() == before and [p.name for p in lock.iterdir()] == [f"{os.uname().nodename}.{os.getpid()}"]


@posix
def test_the_lock_of_a_command_that_was_killed_is_taken_at_once(tmp_path):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    with subprocess.Popen(["sh", "-c", ":"]) as gone:
        gone.wait()
    _lock_of(keys, f"{os.uname().nodename}.{gone.pid}")
    res, rounds = _rounds(tmp_path, ssh_keys.restrict_command())
    assert res.returncode == 0 and rounds == 0, (res, rounds)  # it would wait 100, or 10 s
    assert ssh_keys.OPTIONS in keys.read_text() and _nothing_left(keys)


def _old(path, minutes: float = 3) -> None:
    then = time.time() - minutes * 60
    os.utime(path, (then, then))


@posix
@_both()
@pytest.mark.parametrize("left", ["our process number", "empty", "elsewhere", "two of them"])
def test_a_lock_older_than_a_minute_is_taken_soon(tmp_path, command, left):
    """A command takes a moment. A number that a program of yours has by now doesn't keep the lock for ever."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    lock = keys.with_name("authorized_keys.hpchub.lock")
    lock.mkdir()
    for name in {"our process number": [f"{os.uname().nodename}.{os.getpid()}"], "elsewhere": ["elsewhere.12"],
                 "two of them": ["elsewhere.12", "else where.x"]}.get(left, []):
        (lock / name).mkdir()
    _old(lock)
    res, rounds = _rounds(tmp_path, command)
    assert res.returncode == 0 and rounds <= 10, (res, rounds)  # it would wait 100, or 10 s
    assert ssh_keys.OPTIONS in keys.read_text() and _nothing_left(keys)


@posix
@_both()
@pytest.mark.parametrize("kind", ["file", "dangling link", "link to a folder", "full folder"])
def test_what_isnt_a_lock_of_ours_holds_nothing_up_and_stays(tmp_path, command, kind):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    lock = keys.with_name("authorized_keys.hpchub.lock")
    (tmp_path / "folder").mkdir()
    if kind == "file":
        lock.write_text("mine")
    elif kind == "full folder":
        lock.mkdir()
        (lock / "notes").write_text("mine")
        _old(lock)
    else:
        lock.symlink_to(tmp_path / ("nowhere" if kind == "dangling link" else "folder"))
    res, rounds = _rounds(tmp_path, command)
    assert res.returncode == 0 and rounds <= 10, (res, rounds)  # it would wait 100, or 10 s
    assert ssh_keys.OPTIONS in keys.read_text()
    assert sorted(p.name for p in keys.parent.iterdir()) == [keys.name, lock.name]
    assert kind != "full folder" or (lock / "notes").read_text() == "mine"
    assert not list((tmp_path / "folder").iterdir())


@posix
def test_a_command_whose_lock_was_taken_leaves_the_new_ones(tmp_path):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    lock = keys.with_name("authorized_keys.hpchub.lock")
    other = f"{os.uname().nodename}.{os.getpid()}"  # still at work
    before = keys.read_bytes()
    taken = f"[ -e \"$N\" ] || {{ : > \"$N\"; rmdir {lock}/* {lock}; mkdir -p {lock}/{other}; }}; exec $REAL/cp \"$@\""
    res = _with(tmp_path, ssh_keys.authorize_command(NEW), _shims(tmp_path, cp=taken))
    assert res.returncode != 0 and "another" in res.stderr.lower(), res
    assert keys.read_bytes() == before and [p.name for p in lock.iterdir()] == [other]


@posix
@_both()
@pytest.mark.parametrize("twin", [False, True], ids=["renamed", "in place"])
def test_a_command_whose_lock_was_taken_never_undoes_what_the_other_one_wrote(tmp_path, command, twin):
    """It stood still for over a minute, at any of its looks at the file: the other command took its lock, wrote a
    file of the same length with another key in it, and was done. Then it goes on."""
    old, added = "ssh-ed25519 AAAAold hpc-hub-phone\n", MINE.replace("jdoe@laptop7\n", "jdoe@added_7\n")
    looks = 0
    for at in range(1, 40):
        home = tmp_path / str(at)
        home.mkdir()
        keys = _keys(home, MINE + old)
        if twin:
            os.link(keys, home / "twin")
        lock = keys.with_name("authorized_keys.hpchub.lock")
        (home / "other").write_text(added + old)
        cksum = ("said=$($REAL/cksum); echo >> \"$N\"\n"
                 f"if [ $(wc -l < \"$N\") -eq {at} ]; then rmdir {lock}/* {lock}; cat {home}/other > \"$K\"; fi\n"
                 "echo \"$said\"")
        res = _with(home, command, _shims(home, cksum=cksum))
        looks = len((home / "cksum.n").read_text())
        if looks < at:
            break
        text = keys.read_text()
        assert res.returncode == 0 and "jdoe@added_7\n" in text and ssh_keys.OPTIONS in text, (at, res)
        assert _nothing_left(keys) and (not twin or keys.samefile(home / "twin")), at
    assert 4 <= looks < 39


# the file server's clock runs another way than this computer's: what it says of a file just written is off by $OFF
CLOCK = ("said=$($REAL/stat \"$@\") || exit; case $said in *[!0-9]*) ;; *) for a; do case $a in "
         "*.hpchub.lock) ;; *.hpchub.*) said=$((said + OFF)) ;; esac; done ;; esac; echo \"$said\"")


@posix
@pytest.mark.parametrize("off,minutes", [(-300, 5), (300, -2)], ids=["behind", "ahead"])
def test_a_locks_age_is_told_by_the_file_servers_clock_alone(tmp_path, off, minutes):
    """Behind: a lock made just now looks five minutes old here, and is still at work. Ahead: one of three minutes
    ago looks as if made in two minutes, and is left over."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    lock = _lock_of(keys, f"{os.uname().nodename}.{os.getpid()}")
    _old(lock, minutes)
    began = time.monotonic()
    res = _with(tmp_path, ssh_keys.restrict_command(), _shims(tmp_path, stat=CLOCK.replace("OFF", str(off))))
    if off < 0:
        assert res.returncode != 0 and "another" in res.stderr.lower() and lock.is_dir(), res
        assert ssh_keys.OPTIONS not in keys.read_text()
    else:
        assert res.returncode == 0 and time.monotonic() - began < 6 and ssh_keys.OPTIONS in keys.read_text(), res


@posix
@_both()
def test_old_copies_that_hold_nothing_more_are_cleaned_up(tmp_path, command):
    """A command killed outright leaves its copy. The next one removes it, only when every line of it is in the file,
    and only an old plain file of ours with exactly such a name."""
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAold hpc-hub-phone\n")
    old = time.time() - 3 * 86400
    stay, go = {}, ["authorized_keys.hpchub.aB3dE6", "authorized_keys.hpchub.empty1"]
    texts = {go[0]: MINE, go[1]: "", "authorized_keys.hpchub.more11": MINE + "ssh-ed25519 AAAAonlyhere x@y\n",
             "authorized_keys.hpchub.cut111": MINE[:-20], "authorized_keys.hpchub.new111": MINE,
             "authorized_keys.hpchub.backup1": MINE, "authorized_keys.hpchub.a-b_c1": MINE,
             "authorized_keys.bak": MINE, "other.hpchub.aB3dE6": MINE}
    for name, text in texts.items():
        (keys.parent / name).write_text(text)
        if "new111" not in name:
            os.utime(keys.parent / name, (old, old))
    (keys.parent / "authorized_keys.hpchub.link11").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "elsewhere").write_text(MINE)
    (keys.parent / "authorized_keys.hpchub.folder").mkdir()
    stay = {*texts, "authorized_keys.hpchub.link11", "authorized_keys.hpchub.folder", keys.name} - set(go)
    assert _run(tmp_path, command).returncode == 0
    assert {p.name for p in keys.parent.iterdir()} == stay
    # with nothing to limit it cleans up as well
    (keys.parent / go[0]).write_text(MINE)
    os.utime(keys.parent / go[0], (old, old))
    assert _run(tmp_path, ssh_keys.restrict_command()).returncode == 0
    assert {p.name for p in keys.parent.iterdir()} == stay


@pytest.mark.by_the_clock
@posix
def test_a_lock_left_behind_holds_nothing_up_for_long(tmp_path):
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    keys.with_name("authorized_keys.hpchub.lock").mkdir()  # its command was killed
    began = time.monotonic()
    assert _run(tmp_path, ssh_keys.restrict_command()).returncode == 0
    assert time.monotonic() - began < 20  # what a sign-in gives it
    assert ssh_keys.OPTIONS in keys.read_text() and _nothing_left(keys)


@pytest.mark.by_the_clock
@posix
def test_a_lock_left_behind_holds_nothing_up_on_a_slow_computer(tmp_path):
    """Each round takes longer there: 21 s in all on GitHub's Macs (2026-12-22)."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    keys.with_name("authorized_keys.hpchub.lock").mkdir()
    path = _shims(tmp_path, sleep="exec $REAL/sleep 0.4")
    began = time.monotonic()
    assert _with(tmp_path, ssh_keys.restrict_command(), path).returncode == 0
    assert 8 < time.monotonic() - began < 20
    assert ssh_keys.OPTIONS in keys.read_text() and _nothing_left(keys)


@posix
@pytest.mark.parametrize("missing", ["cksum", "tail", "rmdir"])
def test_a_cluster_without_a_program_it_needs_is_left_alone(tmp_path, missing):
    keys = _keys(tmp_path, MINE + "ssh-ed25519 AAAAlast jdoe@desk")
    before = keys.read_bytes()
    bin_ = tmp_path / "few"
    bin_.mkdir()
    for folder in ("/bin", "/usr/bin"):
        for name in os.listdir(folder):
            if name != missing and not (bin_ / name).is_symlink():
                (bin_ / name).symlink_to(f"{folder}/{name}")
    res = _with(tmp_path, ssh_keys.authorize_command(NEW), str(bin_))
    assert res.returncode != 0 and missing in res.stderr, res
    assert keys.read_bytes() == before and _nothing_left(keys)


@pytest.mark.skipif(sys.platform != "linux", reason="GNU dd")
def test_only_the_new_file_is_brought_to_the_disk(tmp_path):
    """An old coreutils' sync takes no file: it writes out every disk of a busy login node."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    res = _with(tmp_path, ssh_keys.restrict_command(), _shims(tmp_path, sync='echo "$*" >> "$N"'))
    assert res.returncode == 0 and ssh_keys.OPTIONS in keys.read_text()
    assert not (tmp_path / "sync.n").exists()


@posix
def test_the_new_file_takes_the_old_ones_label(tmp_path):
    """SELinux: a file outside ~/.ssh that a link leads to was labelled by hand, or sshd couldn't read it."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    res = _with(tmp_path, ssh_keys.restrict_command(), _shims(tmp_path, chcon='echo "$1" >> "$N"; exit 1'))
    assert res.returncode == 0 and ssh_keys.OPTIONS in keys.read_text()
    assert (tmp_path / "chcon.n").read_text().split() == [f"--reference={os.path.realpath(keys)}"]


@posix
def test_a_lock_that_became_something_else_holds_nothing_up(tmp_path):
    """The lock was taken, and what is there now is no lock: the command goes on without one."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    lock = keys.with_name("authorized_keys.hpchub.lock")
    taken = f"[ -e \"$N\" ] || {{ : > \"$N\"; rmdir {lock}/* {lock}; : > {lock}; }}; exec $REAL/cp \"$@\""
    res = _with(tmp_path, ssh_keys.restrict_command(), _shims(tmp_path, cp=taken))
    assert res.returncode == 0 and ssh_keys.OPTIONS in keys.read_text() and lock.is_file(), res


@posix
def test_two_waits_for_the_lock_end_before_the_sign_in_gives_up(tmp_path):
    """The clock runs by the rounds here, ten a second. The lock is free after 9 s, and is lost again to a command on
    another computer: 20 s is all the sign-in waits, so the second wait ends early and changes nothing."""
    keys = _keys(tmp_path, "ssh-ed25519 AAAAold hpc-hub-phone\n")
    before = keys.read_bytes()
    lock = _lock_of(keys, "elsewhere.1")
    slept = tmp_path / "sleep.n"
    res = _with(tmp_path, ssh_keys.restrict_command(), _shims(
        tmp_path, sleep=f"echo >> \"$N\"; [ $(wc -l < \"$N\") -ne 90 ] || rmdir {lock}/* {lock}",
        date=f"[ -e {slept} ] || : > {slept}; echo $((1000 + $(wc -l < {slept}) / 10))",
        cp=f"[ -e \"$N\" ] || {{ : > \"$N\"; rmdir {lock}/* {lock}; mkdir -p {lock}/elsewhere.2; }}; "
           "exec $REAL/cp \"$@\""))
    assert res.returncode != 0 and "another" in res.stderr.lower(), res
    assert 90 < len(slept.read_text()) <= 160
    assert keys.read_bytes() == before and [p.name for p in lock.iterdir()] == ["elsewhere.2"]
