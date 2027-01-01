"""A stand-in server for the scripts that change people: sh with fake account commands first on a PATH of their own.
Used by test_people_scripts.py and test_people_safety.py. Never a real account command, never sudo."""

import shlex
import shutil
import subprocess
import sys

import pytest

from hpc_hub.core import people
from hpc_hub.core.people_shell import SUDOERS

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnlyAKeyForTheTests kpark@laptop"
posix = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux tools, as on a server")

FAKES = {
    "getent": """db=$1; shift
if [ $# -eq 0 ]; then cat "$FAKE/$db"; exit 0; fi
rc=2; for k in "$@"; do if grep -E "^($k:|[^:]*:[^:]*:$k:)" "$FAKE/$db"; then rc=0; fi; done; exit $rc""",
    "useradd": """if [ "$1" = -D ]; then echo "GROUP=100"; echo "HOME=${FAKE_BASE:-$FAKE/home}"; exit 0; fi
echo "useradd $*" >> "$FAKE/calls"
[ -f "$FAKE/useradd-fails" ] && { echo "useradd: cannot lock /etc/passwd; try again later." >&2; exit 1; }
n=""; for a; do [ "$n" = next ] && n=$a; [ "$a" = -u ] && n=next; u=$a; done
mkdir -p "$FAKE/home/$u" && echo "$u:x:$n:${FAKE_GID:-$n}::$FAKE/home/$u:/bin/bash" >> "$FAKE/passwd"
echo "$u:x:$n:" >> "$FAKE/group"; echo "$u:!:20000::::::" >> "$FAKE/shadow"
echo "$n $FAKE/home/$u" >> "$FAKE/owners"
[ -f "$FAKE/no-home" ] && { echo "useradd: cannot create directory" >&2; exit 12; }
if [ -f "$FAKE/skel-keys" ]; then mkdir -p "$FAKE/home/$u/.ssh"
cp "$FAKE/skel-keys" "$FAKE/home/$u/.ssh/authorized_keys"
fi""",
    # the owner (uid) of a path as $FAKE/owners lines "uid path" say; 0 (root) for any other
    # (a group too when asked: the same number, or the third word; %d:%i: the real one)
    "stat": """case "$*" in *%d:%i*) exec realstat "$@";; esac
for a; do f=$a; done
case "$*" in *"%u %g"*) F="$f" awk '$2 == ENVIRON["F"] {o = $1; g = $3 == "" ? $1 : $3} END {print o + 0, g + 0}' \
"$FAKE/owners"; exit;; esac
case "$*" in *"%u %A"*) F="$f" awk '$2 == ENVIRON["F"] {o = $1} END {printf "%d ", o}' "$FAKE/owners"
exec realstat -c %A -- "$f";; esac
if [ $# -gt 3 ] && [ "$3" != -- ]; then shift 2; for f; do F="$f" awk '$2 == ENVIRON["F"] {o = $1} END {print o + 0}' \
"$FAKE/owners"; done; exit; fi
[ -e "$f" ] || [ -L "$f" ] || { echo "stat: cannot stat '$f': No such file or directory" >&2; exit 1; }
F="$f" awk '$2 == ENVIRON["F"] {o = $1} END {print (o == "" ? 0 : o)}' "$FAKE/owners\"""",
    "usermod": """echo "usermod $*" >> "$FAKE/calls"
[ -f "$FAKE/usermod-fails" ] && { echo "usermod: cannot lock /etc/passwd" >&2; exit 1; }
[ "$1" = --expiredate ] && sed -i "s/^\\($3:\\([^:]*:\\)\\{6\\}\\)[^:]*:/\\1$2:/" "$FAKE/shadow"
exit 0""",
    # files of others in a home, as $FAKE/others lists them
    "find": """[ -f "$FAKE/find-fails" ] && exit 1
[ -f "$FAKE/others" ] && tr '\\n' '\\0' < "$FAKE/others"; exit 0""",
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
         "rmdir", "sleep", "cp", "readlink", "date", "flock")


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
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found, tool
        (tools / tool).symlink_to(found)
    (fake / "passwd").write_text(f"root:x:0:0:root:/root:/bin/bash\njdoe:x:1000:1000:Jane Doe:{fake}/home/jdoe:"
                                 f"/bin/bash\nab12:x:1001:1001:Alex Brown:{fake}/home/ab12:/bin/bash\n"
                                 "daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
                                 "build:x:998:998::/var/build:/bin/sh\n")
    (fake / "group").write_text("sudo:x:27:jdoe\nwheel:x:10:\nab12:x:1001:\n")
    (fake / "shadow").write_text("jdoe:$y$made$up:20000::::::\nab12:$y$made$up:20000::::::\n")
    (fake / "proc" / "1").mkdir()
    for d in (fake, fake / "home"):
        d.chmod(0o755)  # whatever the umask of who runs the tests
    (fake / "home" / "ab12").mkdir()
    (fake / "owners").write_text(f"1001 {fake}/home/ab12\n")
    (fake / "sudoers.d").mkdir()
    (fake / "mounts").write_text("22 1 0:20 / / rw - ext4 /dev/sda1 rw\n")
    (fake / "sudoers").write_text("Defaults env_reset\n# Members of the admin group may gain root privileges\n"
                                  "%sudo\tALL=(ALL:ALL) ALL\n%wheel ALL=(ALL) ALL\n@includedir /etc/sudoers.d\n")
    state = tmp_path / "state"

    def command(script, wrap=False):
        script = (script.replace(people.STATE_DIR, str(state)).replace('PATH="$PATH:/usr/sbin:/sbin"', 'PATH="$PATH"')
                  .replace(SUDOERS, str(fake / "sudoers")).replace("/proc/[0-9]*", f"{fake}/proc/[0-9]*")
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


def _passwd(server, *lines):
    with (server.fake / "passwd").open("a") as f:
        f.write("".join(line + "\n" for line in lines))
    with (server.fake / "shadow").open("a") as f:
        f.write("".join(line.split(":")[0] + ":$y$made$up:20000::::::\n" for line in lines))


def _running(server, uid):
    """A program of uid's, as /proc and stat show it."""
    (server.fake / "proc" / "4242").mkdir()
    with (server.fake / "owners").open("a") as f:
        f.write(f"{uid} {server.fake}/proc/4242\n")
