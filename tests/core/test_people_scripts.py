"""The scripts that change people on your server (core/people_scripts.py): fixed text with the values quoted at their
top. They run here only in sh with fake getent, useradd, usermod, gpasswd, userdel, runuser and sudo on a PATH of
their own: never a real account command, never sudo. Made-up names only. On a real server: tests/people."""

import os
import re
import shlex
import shutil
import subprocess
import sys

import pytest

from hpc_hub.core import people
from hpc_hub.core import people_scripts as p

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnlyAKeyForTheTests kpark@laptop"
BODY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnlyAKeyForTheTests"
SHELLCHECK = os.environ.get("SHELLCHECK") or shutil.which("shellcheck")
posix = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux tools, as on a server")


# -- the scripts' text ----------------------------------------------------------------------------------------------

def _values(script: str) -> dict:
    """The assignments at the top of a script, read back as sh reads them."""
    out = {}
    for part in shlex.split(script.split("; umask 022;")[0].replace("; ", " ")):
        name, _, value = part.partition("=")
        out[name] = value
    return out


def test_every_value_is_quoted_and_nothing_else_changes():
    script = p.add_script("kpark", "Kim O'Park $(id) `id`", KEY, True)
    values = _values(script)
    assert values["u"] == "kpark" and values["name"] == "Kim O'Park $(id) `id`" and values["key"] == KEY
    assert values["body"] == BODY and values["sudo"] == "1"
    assert "\n" not in script and "\\\\" not in script
    # the rest is the same text whatever the values
    other = p.add_script("ab12", "Alex Brown", "", False)
    assert script.split("; umask 022;")[1] == other.split("; umask 022;")[1]


def test_add_script_makes_the_account_with_a_key_and_no_password():
    script = p.add_script("kpark", "Kim Park", KEY, False)
    assert 'useradd -m -u "$n" -s "$shell" -c "$name" "$u"' in script
    assert 'chmod 700 "$home"' in script
    assert "runuser -u \"$u\"" in script and "authorized_keys" in script
    rest = script.split("; umask 022;")[1]
    assert not re.search(r"chpasswd|; passwd|usermod -p|useradd[^;]* -p|--password|(?<!NO)PASS", rest)


def test_sudo_group_is_picked_from_what_is_there():
    script = p.sudo_script("kpark", True)
    assert 'for x in sudo wheel admin; do if getent group "$x" >/dev/null 2>&1 && grants "$x"' in script
    assert "for s in /etc/sudoers /etc/sudoers.d/*" in script
    assert 'usermod -aG "$g" "$u"' in script
    off = p.sudo_script("kpark", False)
    assert 'gpasswd -d "$u" "$x"' in off and "usermod" not in off


def test_lock_unlock_remove_text():
    assert 'usermod --expiredate 1 "$u"' in p.lock_script("kpark", True)
    assert "usermod --expiredate '' \"$u\"" in p.lock_script("kpark", False)
    assert 'userdel "$u"' in p.remove_script("kpark", False) and _values(p.remove_script("kpark", False))["wipe"] == "0"
    assert _values(p.remove_script("kpark", True))["wipe"] == "1"
    for script in (p.lock_script("kpark", True), p.remove_script("kpark", True), p.sudo_script("kpark", True),
                   p.add_key_script("kpark", KEY)):
        # never the one running sudo
        assert 'if [ "$u" = "${SUDO_USER:-}" ] || [ "$uid" = "${SUDO_UID:-}" ]; then fail 6' in script
        assert '[ "$uid" -ge 1000 ]' in script and '[ "$uid" -le 59999 ]' in script


def test_values_are_checked_before_a_script_is_made():
    for make in (lambda: p.add_script("root", "", "", False), lambda: p.add_script("kpark", "a:b", "", False),
                 lambda: p.add_script("kpark", "", "nope", False), lambda: p.add_key_script("kpark", ""),
                 lambda: p.lock_script("$(id)", True), lambda: p.remove_script("-r", True)):
        with pytest.raises(ValueError):
            make()


@pytest.mark.skipif(not SHELLCHECK, reason="no shellcheck here")
def test_shellcheck_finds_nothing_in_any_script(tmp_path):
    scripts = {"add": p.add_script("kpark", "Kim O'Park", KEY, True), "addkey": p.add_key_script("kpark", KEY),
               "sudoon": p.sudo_script("kpark", True), "sudooff": p.sudo_script("kpark", False),
               "lock": p.lock_script("kpark", True), "unlock": p.lock_script("kpark", False),
               "remove": p.remove_script("kpark", True), "list": people._LIST, "putkey": p._PUT_KEY}
    for name, script in scripts.items():
        f = tmp_path / f"{name}.sh"
        f.write_text(script + "\n")
        # SC2016: put= is the as-the-person script, single-quoted on purpose (checked by itself as putkey)
        skip = ["-e", "SC2016"] if "put=" in script else []
        res = subprocess.run([SHELLCHECK, "-s", "sh", *skip, str(f)], capture_output=True, text=True)
        assert res.returncode == 0, f"{name}:\n{res.stdout}"


# -- the scripts, run against fake commands -------------------------------------------------------------------------

FAKES = {
    "getent": """db=$1; shift
if [ $# -eq 0 ]; then cat "$FAKE/$db"; exit 0; fi
rc=2; for k in "$@"; do if grep -E "^($k:|[^:]*:[^:]*:$k:)" "$FAKE/$db"; then rc=0; fi; done; exit $rc""",
    "useradd": """if [ "$1" = -D ]; then echo "GROUP=100"; echo "HOME=${FAKE_BASE:-$FAKE/home}"; exit 0; fi
echo "useradd $*" >> "$FAKE/calls"
[ -f "$FAKE/useradd-fails" ] && { echo "useradd: cannot lock /etc/passwd; try again later." >&2; exit 1; }
for a; do u=$a; done
mkdir -p "$FAKE/home/$u" && echo "$u:x:1009:1009::$FAKE/home/$u:/bin/bash" >> "$FAKE/passwd"
echo "1009 $FAKE/home/$u" >> "$FAKE/owners"
if [ -f "$FAKE/skel-keys" ]; then mkdir -p "$FAKE/home/$u/.ssh"
cp "$FAKE/skel-keys" "$FAKE/home/$u/.ssh/authorized_keys"
fi""",
    # the owner (uid) of a path as $FAKE/owners lines "uid path" say; 0 (root) for any other
    # (-L -c %d:%i: the real one)
    "stat": """if [ "$1" = -L ]; then exec realstat "$@"; fi
for a; do f=$a; done
[ -e "$f" ] || [ -L "$f" ] || { echo "stat: cannot stat '$f': No such file or directory" >&2; exit 1; }
F="$f" awk '$2 == ENVIRON["F"] {o = $1} END {print (o == "" ? 0 : o)}' "$FAKE/owners\"""",
    "usermod": 'echo "usermod $*" >> "$FAKE/calls"',
    "gpasswd": 'echo "gpasswd $*" >> "$FAKE/calls"; echo "Removing user $2 from group $3"',
    "userdel": """echo "userdel $*" >> "$FAKE/calls"
for a; do u=$a; done
[ -f "$FAKE/part-stays" ] && { sed -i "/^$u:/d" "$FAKE/passwd"; echo "userdel: error removing directory" >&2; exit 12; }
[ -f "$FAKE/signed-in" ] && { echo "userdel: user kpark is currently used by process 4242" >&2; exit 8; }
exit 0""",
    "runuser": """echo "runuser $1 $2 $3 $4 $5" >> "$FAKE/calls"
shift 3; exec "$@\"""",
    # sudo -l -U: what $FAKE/may-run says that person may run
    "sudo": """if [ "$2" = -l ]; then cat "$FAKE/may-run" 2>/dev/null; exit 0; fi
echo "sudo $1" >> "$FAKE/calls"
[ "$1" = -n ] && shift
SUDO_USER=jdoe; export SUDO_USER; exec "$@\"""",
}
TOOLS = ("sh", "bash", "awk", "sed", "cut", "tr", "grep", "head", "tail", "cat", "mkdir", "chmod", "mv", "touch", "rm",
         "rmdir", "sleep", "cp", "readlink")
FLOCK = shutil.which("flock")


@pytest.fixture
def server(tmp_path):
    """A stand-in server: fakes first on a PATH that has only them and the plain tools the scripts use."""
    fake, bin_, tools = tmp_path / "fake", tmp_path / "bin", tmp_path / "tools"
    for d in (fake / "home", fake / "proc", bin_, tools):
        d.mkdir(parents=True)
    for name, body in FAKES.items():
        (bin_ / name).write_text("#!/bin/sh\n" + body + "\n")
        (bin_ / name).chmod(0o755)
    (tools / "realstat").symlink_to(shutil.which("stat"))
    for tool in TOOLS + (("flock",) if FLOCK else ()):
        found = shutil.which(tool)
        assert found, tool
        (tools / tool).symlink_to(found)
    (fake / "passwd").write_text(f"root:x:0:0:root:/root:/bin/bash\njdoe:x:1000:1000:Jane Doe:{fake}/home/jdoe:"
                                 f"/bin/bash\nab12:x:1001:1001:Alex Brown:{fake}/home/ab12:/bin/bash\n"
                                 "daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\nbuild:x:998:998::/var/build:/bin/sh\n")
    (fake / "group").write_text("sudo:x:27:jdoe\nwheel:x:10:\nab12:x:1001:\n")
    (fake / "home" / "ab12").mkdir()
    (fake / "owners").write_text(f"1001 {fake}/home/ab12\n")
    (fake / "sudoers.d").mkdir()
    (fake / "mounts").write_text("22 1 0:20 / / rw - ext4 /dev/sda1 rw\n")
    (fake / "sudoers").write_text("Defaults env_reset\n# Members of the admin group may gain root privileges\n"
                                  "%sudo\tALL=(ALL:ALL) ALL\n%wheel ALL=(ALL) ALL\n@includedir /etc/sudoers.d\n")
    state = tmp_path / "state"

    def command(script, wrap=False):
        script = (script.replace(people.STATE_DIR, str(state)).replace('PATH="$PATH:/usr/sbin:/sbin"', 'PATH="$PATH"')
                  .replace(p.SUDOERS, str(fake / "sudoers")).replace("/proc/[0-9]*", f"{fake}/proc/[0-9]*")
                  .replace("/proc/self/mountinfo", str(fake / "mounts")))
        return f"sudo -n sh -c {shlex.quote(script)}" if wrap else script

    def env():
        return {"PATH": f"{bin_}:{tools}", "FAKE": str(fake), "SUDO_USER": "jdoe", "LC_ALL": "C", **run.env}

    def run(script, wrap=False):
        res = subprocess.run([str(tools / "sh"), "-c", command(script, wrap)], env=env(), capture_output=True,
                             text=True, timeout=60)
        calls = (fake / "calls").read_text().splitlines() if (fake / "calls").exists() else []
        (fake / "calls").unlink(missing_ok=True)
        return res, calls

    def start(script):
        """The script started, not waited for (several at once)."""
        return subprocess.Popen([str(tools / "sh"), "-c", command(script)], env=env(), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    run.fake, run.state, run.tools, run.start, run.env = fake, state / "people.tsv", tools, start, {}
    return run


@posix
def test_add_makes_the_account_puts_the_key_as_them_and_keeps_a_line(server):
    res, calls = server(p.add_script("kpark", "Kim O'Park", KEY, False), wrap=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.strip().splitlines()[-1] == "kpark added."
    assert calls == ["sudo -n", "useradd -m -u 1002 -s /bin/bash -c Kim O'Park kpark", "runuser -u kpark -- sh -c"]
    home = server.fake / "home" / "kpark"
    assert oct(home.stat().st_mode & 0o777) == "0o700"
    keys = home / ".ssh" / "authorized_keys"
    assert keys.read_text() == KEY + "\n" and oct(keys.stat().st_mode & 0o777) == "0o600"
    assert oct((home / ".ssh").stat().st_mode & 0o777) == "0o700"
    assert server.state.read_text() == "kpark\t1\t0\n"
    assert oct(server.state.stat().st_mode & 0o777) == "0o644"


@posix
def test_add_with_sudo_uses_the_group_that_is_there(server):
    res, calls = server(p.add_script("kpark", "", "", True))
    assert res.returncode == 0 and calls == ["useradd -m -u 1002 -s /bin/bash -c  kpark", "usermod -aG sudo kpark"]
    assert server.state.read_text() == "kpark\t0\t0\n"  # waiting for their key
    (server.fake / "group").write_text("wheel:x:10:\nadmin:x:120:\n")
    res, calls = server(p.add_script("sl33", "", "", True))
    assert calls[-1] == "usermod -aG wheel sl33"
    (server.fake / "group").write_text("users:x:100:\n")
    res, calls = server(p.add_script("lee", "", "", True))
    assert res.returncode == p.NO_GROUP and calls == []  # no account made without the sudo asked for


@posix
def test_add_refuses_an_account_that_is_there(server):
    res, calls = server(p.add_script("ab12", "", "", False))
    assert res.returncode == p.EXISTS and calls == [] and "already" in res.stdout


@posix
def test_a_failed_command_says_so_and_its_own_words_stay(server):
    (server.fake / "useradd-fails").touch()
    res, _ = server(p.add_script("kpark", "", "", False))
    assert res.returncode == 1 and "cannot lock" in res.stderr and "kpark" in res.stdout
    assert not server.state.exists()


@posix
def test_add_key_appends_once(server):
    keys = server.fake / "home" / "ab12" / ".ssh" / "authorized_keys"
    res, calls = server(p.add_key_script("ab12", KEY))
    assert res.returncode == 0 and calls == ["runuser -u ab12 -- sh -c"] and keys.read_text() == KEY + "\n"
    res, _ = server(p.add_key_script("ab12", BODY + " other@laptop"))  # the same key with another comment
    assert res.returncode == p.ALREADY and keys.read_text() == KEY + "\n"
    assert server.state.read_text() == "ab12\t1\t0\n"


@posix
def test_never_yourself_or_a_system_account_or_one_not_there(server):
    for script, code in ((p.lock_script("jdoe", True), p.YOURSELF), (p.remove_script("build", False), p.SYSTEM),
                         (p.sudo_script("ghost", True), p.NO_ACCOUNT)):
        res, calls = server(script)
        assert res.returncode == code and calls == [], res.stdout + res.stderr


@posix
def test_lock_and_unlock_keep_the_key_state(server):
    res, calls = server(p.lock_script("ab12", True))
    assert res.returncode == 0 and calls == ["usermod --expiredate 1 ab12"]
    assert server.state.read_text() == "ab12\t-\t1\n"  # not made by HPC Hub: its key not known
    res, calls = server(p.lock_script("ab12", False))
    assert calls == ["usermod --expiredate  ab12"] and server.state.read_text() == ""
    server.state.write_text("kpark\t1\t0\nab12\t0\t0\n")
    server(p.lock_script("ab12", True))
    assert server.state.read_text() == "kpark\t1\t0\nab12\t0\t1\n"


@posix
def test_sudo_off_leaves_each_sudo_group(server):
    (server.fake / "group").write_text("sudo:x:27:jdoe,ab12\nwheel:x:10:ab12\nadmin:x:120:\nab12x:x:9:ab12x\n")
    res, calls = server(p.sudo_script("ab12", False))
    assert res.returncode == 0 and calls == ["gpasswd -d ab12 sudo", "gpasswd -d ab12 wheel"]
    res, calls = server(p.sudo_script("ab12", True))
    assert calls == ["usermod -aG sudo ab12"]


@posix
def test_remove_with_and_without_home_and_while_signed_in(server):
    server.state.parent.mkdir()
    server.state.write_text("ab12\t1\t0\nkpark\t0\t0\n")
    res, calls = server(p.remove_script("ab12", False))
    assert res.returncode == 0 and calls == ["userdel ab12"] and server.state.read_text() == "kpark\t0\t0\n"
    res, calls = server(p.remove_script("ab12", True))
    assert calls == ["userdel -r ab12"]
    (server.fake / "signed-in").touch()
    res, _ = server(p.remove_script("ab12", True))
    assert res.returncode == 1 and "currently used by process" in res.stderr


@posix
def test_the_listing_script_runs_without_root(server, tmp_path):
    bin_ = tmp_path / "bin"
    (bin_ / "id").write_text('#!/bin/sh\ncase "$1" in -un) echo jdoe ;; -nG) echo "jdoe sudo" ;; esac\n')
    (bin_ / "lastlog").write_text('#!/bin/sh\necho "lastlog $*" >> "$FAKE/calls"\n'
                                  'echo "Username         Port     From             Latest"\n'
                                  'echo "jdoe             pts/0    10.0.0.5         Mon Dec  7 10:01:22 -0500 2026"\n'
                                  'echo "ab12                                       **Never logged in**"\n')
    for f in ("id", "lastlog"):
        (bin_ / f).chmod(0o755)
    res, calls = server(people._LIST)
    assert calls == ["lastlog -u 1000-59999"] and "sudo" not in calls
    got = people.parse_list(res.stdout)
    assert got["you"] == "jdoe" and got["admin"] and got["group"] == "sudo"
    assert [(x["user"], x["sudo"], x["last"]) for x in got["people"]] == [
        ("jdoe", True, "Mon Dec 7 10:01:22 -0500 2026"), ("ab12", False, "Never logged in")]
    # without lastlog: last, one person at a time
    (bin_ / "lastlog").unlink()
    (bin_ / "last").write_text('#!/bin/sh\necho "last $*" >> "$FAKE/calls"\n'
                               '[ "$5" = jdoe ] && echo "jdoe     pts/0  10.0.0.5  Sat Dec 12 09:00:01 2026   still"\n'
                               'echo; echo "wtmp begins Tue Dec  1 00:00:01 2026"\n')
    (bin_ / "last").chmod(0o755)
    res, calls = server(people._LIST)
    assert calls == ["last -F -n 1 -- jdoe", "last -F -n 1 -- ab12"]
    assert [x["last"] for x in people.parse_list(res.stdout)["people"]] == ["Sat Dec 12 09:00:01 2026", ""]


def test_the_listing_runs_in_sh_whatever_the_login_shell():
    assert people.LIST.startswith("sh -c '") and "\n" not in people.LIST
    assert "sudo -n" not in people.LIST and "sudo sh" not in people.LIST


def test_the_fakes_stand_in_for_every_account_command():
    """The scripts call no account command the fake server lacks (else a real one could run in a test)."""
    every = " ".join([p.add_script("kpark", "", KEY, True), p.add_key_script("kpark", KEY),
                      p.sudo_script("kpark", True), p.sudo_script("kpark", False), p.lock_script("kpark", True),
                      p.remove_script("kpark", True)])
    for command in ("useradd", "usermod", "gpasswd", "userdel", "runuser", "getent"):
        assert command in every and command in FAKES


# -- review: what root must never do --------------------------------------------------------------------------------

def _passwd(server, *lines):
    with (server.fake / "passwd").open("a") as f:
        f.write("".join(line + "\n" for line in lines))


@posix
@pytest.mark.parametrize("case", ["not theirs", "a link", "not there", "one level", "root", "dot dot", "shared",
                                  "another inside"])
def test_remove_never_deletes_a_home_that_isnt_theirs_alone(server, case):
    fake, home = server.fake, server.fake / "home" / "kpark"
    entry = f"kpark:x:1003:1003:Kim Park:{home}:/bin/bash"
    home.mkdir()
    owners = f"1003 {home}\n"
    if case == "not theirs":  # /srv/app, say: a folder root or someone else owns
        owners = ""
    elif case == "a link":
        home.rmdir()
        (fake / "srv-app").mkdir()
        home.symlink_to(fake / "srv-app")
        owners = f"1003 {home}\n1003 {fake / 'srv-app'}\n"
    elif case == "not there":
        home.rmdir()
    elif case == "one level":
        entry = "kpark:x:1003:1003:Kim Park:/srv:/bin/bash"
    elif case == "root":
        entry = "kpark:x:1003:1003:Kim Park:/:/bin/bash"
    elif case == "dot dot":
        entry = f"kpark:x:1003:1003:Kim Park:{home}/../ab12:/bin/bash"
        owners = f"1003 {home}/../ab12\n"
    elif case == "shared":  # another account has the same home
        _passwd(server, f"lee:x:1004:1004::{home}:/bin/bash")
    elif case == "another inside":  # another account's home is a folder inside theirs
        _passwd(server, f"app:x:1005:1005::{home}/app:/bin/bash")
    _passwd(server, entry)
    (fake / "owners").write_text(f"1001 {fake}/home/ab12\n" + owners)
    res, calls = server(p.remove_script("kpark", True))
    assert res.returncode == p.HOME_SHARED and calls == [], res.stdout + res.stderr
    assert "wasn't removed" in res.stdout and "kpark" in res.stdout
    assert (fake / "home" / "ab12").is_dir()
    # without their home folder it goes as asked: nothing is deleted
    res, calls = server(p.remove_script("kpark", False))
    assert res.returncode == 0 and calls == ["userdel kpark"]


@posix
def test_remove_deletes_a_home_that_is_theirs_alone(server):
    home = server.fake / "home" / "kpark"
    home.mkdir()
    _passwd(server, f"kpark:x:1003:1003:Kim Park:{home}:/bin/bash", f"kpark2:x:1004:1004::{home}2:/bin/bash")
    with (server.fake / "owners").open("a") as f:
        f.write(f"1003 {home}\n")
    res, calls = server(p.remove_script("kpark", True))
    assert res.returncode == 0 and calls == ["userdel -r kpark"], res.stdout + res.stderr


@posix
def test_add_never_takes_a_home_folder_that_is_there(server):
    (server.fake / "home" / "kpark").mkdir()  # a folder of that name, from an account removed long ago
    before = (server.fake / "passwd").read_text()
    res, calls = server(p.add_script("kpark", "Kim Park", KEY, True))
    assert res.returncode == p.HOME_THERE and calls == [], res.stdout + res.stderr
    assert "A folder named kpark" in res.stdout
    assert (server.fake / "passwd").read_text() == before and not server.state.exists()
    # useradd's own HOME base, not /home
    server.env["FAKE_BASE"] = str(server.fake / "people")
    (server.fake / "people" / "sl33").mkdir(parents=True)
    res, calls = server(p.add_script("sl33", "", "", False))
    assert res.returncode == p.HOME_THERE and calls == []
    (server.fake / "people" / "sl33").rmdir()
    res, calls = server(p.add_script("sl33", "", "", False))
    assert res.returncode == 0 and calls == ["useradd -m -u 1002 -s /bin/bash -c  sl33"]


@posix
def test_add_with_their_key_there_already_is_done(server):
    (server.fake / "skel-keys").write_text(KEY + "\n")  # the new home came with the key in it
    res, calls = server(p.add_script("kpark", "Kim Park", KEY, False))
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.strip().splitlines()[-1] == "kpark added."
    assert (server.fake / "home" / "kpark" / ".ssh" / "authorized_keys").read_text() == KEY + "\n"
    assert server.state.read_text() == "kpark\t1\t0\n"


@posix
def test_sudo_off_refuses_sudo_from_their_main_group(server):
    _passwd(server, "n0042:x:1007:27:Node user:/home/n0042:/bin/bash")  # main group 27: sudo
    res, calls = server(p.sudo_script("n0042", False))
    assert res.returncode == p.MAIN_GROUP and calls == [], res.stdout + res.stderr
    assert "main group" in res.stdout and "can't change" in res.stdout
    assert people.parse_list("@me jdoe\n@u n0042:x:1007:27::/home/n0042:/bin/bash\n@g sudo:x:27:jdoe\n")[
        "people"][0]["sudo"]  # the list counts it the same


@posix
def test_sudo_on_uses_a_group_the_sudoers_files_grant(server):
    sudoers, extra = server.fake / "sudoers", server.fake / "sudoers.d"
    (server.fake / "group").write_text("sudo:x:27:jdoe\nwheel:x:10:\nadmin:x:120:\n")
    sudoers.write_text("# %sudo ALL=(ALL:ALL) ALL\n%wheel ALL=(ALL) ALL\n")  # sudo's line is commented out
    res, calls = server(p.sudo_script("ab12", True))
    assert res.returncode == 0 and calls == ["usermod -aG wheel ab12"], res.stdout + res.stderr
    sudoers.write_text("#%wheel ALL=(ALL) ALL\n")
    (extra / "admin.bak").write_text("%admin ALL=(ALL) ALL\n")  # sudo skips a name with a dot in it
    res, calls = server(p.sudo_script("ab12", True))
    assert res.returncode == p.NO_GROUP and calls == []
    (extra / "90-admin").write_text("  %admin ALL=(ALL) ALL\n")
    res, calls = server(p.sudo_script("ab12", True))
    assert res.returncode == 0 and calls == ["usermod -aG admin ab12"]
    # Add with sudo too: no account made without a group that gives it
    (extra / "90-admin").unlink()
    res, calls = server(p.add_script("kpark", "", "", True))
    assert res.returncode == p.NO_GROUP and calls == []


def _many(server, n=16):
    users = [f"u{i:02}" for i in range(n)]
    _passwd(server, *(f"{u}:x:{1100 + i}:{1100 + i}::/home/{u}:/bin/bash" for i, u in enumerate(users)))
    runs = [server.start(p.lock_script(u, True)) for u in users]
    for r in runs:
        out, err = r.communicate(timeout=120)
        assert r.returncode == 0, out + err
    return users


@posix
@pytest.mark.skipif(not FLOCK, reason="no flock here")
def test_people_tsv_loses_no_line_when_runs_overlap_flock(server):
    users = _many(server)
    assert sorted(server.state.read_text().splitlines()) == [f"{u}\t-\t1" for u in users]
    assert [x.name for x in server.state.parent.iterdir() if ".new" in x.name] == []


@posix
def test_people_tsv_loses_no_line_when_runs_overlap_lock_folder(server):
    (server.tools / "flock").unlink(missing_ok=True)  # a server without flock: the lock folder
    users = _many(server)
    assert sorted(server.state.read_text().splitlines()) == [f"{u}\t-\t1" for u in users]
    assert not (server.state.parent / "people.lock.d").exists()


# -- done, with something to know -----------------------------------------------------------------------------------

def _running(server, uid):
    """A program of uid's, as /proc and stat show it."""
    (server.fake / "proc" / "4242").mkdir()
    with (server.fake / "owners").open("a") as f:
        f.write(f"{uid} {server.fake}/proc/4242\n")


@posix
def test_lock_and_sudo_off_say_when_a_sign_in_is_still_open(server):
    (server.fake / "group").write_text("sudo:x:27:jdoe,ab12\n")
    _running(server, 1001)
    res, calls = server(p.lock_script("ab12", True))
    assert res.returncode == p.STILL_OPEN and calls == ["usermod --expiredate 1 ab12"], res.stdout + res.stderr
    assert "goes on until it ends" in res.stdout and server.state.read_text() == "ab12\t-\t1\n"
    res, calls = server(p.sudo_script("ab12", False))
    assert res.returncode == p.STILL_OPEN and calls == ["gpasswd -d ab12 sudo"]
    assert "keeps it until it ends" in res.stdout


@posix
def test_remove_while_a_program_of_theirs_runs_changes_nothing(server):
    _running(server, 1001)
    for home in (False, True):
        res, calls = server(p.remove_script("ab12", home))
        assert res.returncode == p.BUSY and calls == [] and "nothing was removed" in res.stdout


@posix
def test_sudo_off_says_when_sudoers_still_lets_them(server):
    (server.fake / "group").write_text("sudo:x:27:jdoe,ab12\n")
    (server.fake / "may-run").write_text("User ab12 may run the following commands on lab:\n    (ALL) ALL\n")
    res, calls = server(p.sudo_script("ab12", False))
    assert res.returncode == p.STILL_SUDO and calls == ["gpasswd -d ab12 sudo"] and "sudoers" in res.stdout


@posix
@pytest.mark.parametrize("password,rule,code", [
    ("!", "(ALL) ALL", p.NO_PASSWORD), ("!!", "(ALL) ALL", p.NO_PASSWORD), ("*", "(ALL) ALL", p.NO_PASSWORD),
    ("$y$j9T$made$up", "(ALL) ALL", 0), ("!", "(ALL) NOPASSWD: ALL", 0)])
def test_sudo_says_when_it_asks_for_a_password_they_dont_have(server, password, rule, code):
    (server.fake / "shadow").write_text(f"ab12:{password}:20000::::::\n")
    (server.fake / "may-run").write_text(f"User ab12 may run the following commands on lab:\n    {rule}\n")
    res, calls = server(p.sudo_script("ab12", True))
    assert res.returncode == code and calls == ["usermod -aG sudo ab12"], res.stdout + res.stderr
    assert ("sudo passwd ab12" in res.stdout) is bool(code)


@posix
def test_the_day_they_were_locked_is_kept_until_unlock_or_remove(server):
    mark = server.state.parent / "locked" / "ab12"
    server(p.lock_script("ab12", True))
    assert mark.exists()
    server(p.lock_script("ab12", False))
    assert not mark.exists()
    server(p.lock_script("ab12", True))
    server(p.remove_script("ab12", False))
    assert not mark.exists()


@posix
def test_a_home_that_goes_only_in_part_still_leaves_the_list(server):
    server(p.lock_script("ab12", True))
    (server.fake / "part-stays").touch()
    res, _ = server(p.remove_script("ab12", True))
    assert res.returncode == p.HOME_PART and "a part of their home folder" in res.stdout
    assert server.state.read_text() == ""


@posix
def test_a_key_that_is_commented_out_is_added(server):
    keys = server.fake / "home" / "ab12" / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("# " + KEY)
    res, _ = server(p.add_key_script("ab12", KEY))
    assert res.returncode == 0 and keys.read_text() == f"# {KEY}\n{KEY}\n"


@posix
def test_an_account_whose_key_failed_waits_for_it(server):
    runuser = server.fake.parent / "bin" / "runuser"
    runuser.write_text("#!/bin/sh\necho 'disk quota exceeded' >&2; exit 1\n")
    res, _ = server(p.add_script("kpark", "Kim Park", KEY, False))
    assert res.returncode == 1 and server.state.read_text() == "kpark\t0\t0\n"


@posix
def test_a_new_account_gets_a_number_nobody_has_or_had(server):
    def number(user):
        res, calls = server(p.add_script(user, "", "", False))
        assert res.returncode == 0, res.stdout + res.stderr
        return int(re.search(r"-u (\d+)", calls[0])[1])
    server(p.remove_script("ab12", False))  # the fake userdel leaves the line: 1001 is had and marked
    (server.fake / "passwd").write_text("jdoe:x:1000:1000::/home/jdoe:/bin/bash\n")
    assert (server.state.parent / "gone" / "1001").exists()
    (server.fake / "home" / "old").mkdir()  # the home of one removed without HPC Hub
    with (server.fake / "owners").open("a") as f:
        f.write(f"1002 {server.fake}/home/old\n")
    assert number("kpark") == 1003
    _passwd(server, "top:x:59999:59999::/home/top:/bin/bash")  # none left above: the first free from the start
    assert number("lee") == 1003  # the fake useradd gave kpark 1009, so 1003 is still free


@posix
def test_remove_marks_the_number_before_the_account_goes(server):
    server.state.parent.mkdir()
    (server.state.parent / "gone").write_text("in the way")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == 1 and calls == []


@posix
@pytest.mark.parametrize("case", ["a link on the way", "inside, by a link", "a disk inside"])
def test_remove_sees_through_another_path_and_a_mounted_disk(server, case):
    fake, home = server.fake, server.fake / "home" / "ab12"
    (fake / "people").symlink_to(fake / "home")
    (home / "app").mkdir()
    if case == "a link on the way":
        _passwd(server, f"lee:x:1004:1004::{fake}/people/ab12:/bin/bash")
    elif case == "inside, by a link":
        _passwd(server, f"app:x:1005:1005::{fake}/people/ab12/app:/bin/bash")
    else:
        with (fake / "mounts").open("a") as f:
            f.write(f"23 22 0:21 / {home}/app rw - ext4 /dev/sdb1 rw\n")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == p.HOME_SHARED and calls == [], res.stdout + res.stderr


@posix
def test_a_key_file_that_is_a_pipe_is_refused_at_once(server):
    keys = server.fake / "home" / "ab12" / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    os.mkfifo(keys)
    res, _ = server(p.add_key_script("ab12", KEY))
    assert res.returncode == 1 and "is not a file" in res.stderr


@posix
def test_another_account_with_the_admins_own_number_is_the_admin_too(server):
    _passwd(server, "admin2:x:1000:1000::/home/jdoe:/bin/bash")
    server.env["SUDO_UID"] = "1000"
    for script in (p.remove_script("admin2", False), p.lock_script("admin2", True), p.sudo_script("admin2", False)):
        res, calls = server(script)
        assert res.returncode == 6 and calls == [], res.stdout + res.stderr


@posix
def test_remove_never_deletes_a_home_whose_parent_folder_is_theirs(server):
    with (server.fake / "owners").open("a") as f:
        f.write(f"1001 {server.fake}/home\n")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == p.HOME_SHARED and calls == [], res.stdout + res.stderr
