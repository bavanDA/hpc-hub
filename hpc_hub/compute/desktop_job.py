"""The Desktop: a Linux desktop (Xfce) on a compute node, as a Slurm job, shown on this computer by the app's viewer.

The job starts TurboVNC (as Open OnDemand's desktop does; TigerVNC's vncserver works too) in the foreground, so the
desktop ends with the job. VNC listens on a socket file in the desktop's private folder only (no TCP port), with a
password made for this desktop. HPC Hub's viewer (through vnc_bridge) reaches that socket file over the SSH login:
ssh from the login to the node, and there RELAY joins the stream to it (relay_command), so no port on the node is
needed at all.
Where a cluster doesn't let that through, a small gate (GATE, python3) listens on the node instead: a connection gets
through only after it sent the gate's key, 40 random letters and digits (a VNC password has 8 characters at most).
HPC Hub forwards the gate's port over SSH and vnc_bridge sends the key first. The password, the key and the display
and port they got are kept in ~/.hpc-hub/desktop/<job>/, where only you can read them (never in the job's log).

body(...) is the job's script; status_command(job) / status(job, out) read how far it got."""

import base64
import re
import shlex

from ..core.ssh import NODE_SSH
from ..core.text import t
from .sbatch import BATCH_DIR
from .slurm import STILL_ON

JOB_NAME = "hpc-hub-desktop"
DIR = f"{BATCH_DIR}/desktop"  # under $HOME: one folder per job
FIRST_PORT = 5900  # VNC: display N listens on 5900 + N
TURBOVNC = "/opt/TurboVNC/bin/vncserver"  # where TurboVNC installs itself; tried before the PATH's vncserver

XSTARTUP = """#!/bin/sh
unset SESSION_MANAGER DBUS_SESSION_BUS_ADDRESS
for s in startxfce4 mate-session; do
  command -v "$s" >/dev/null 2>&1 && exec "$s"
done
xterm &
exec sleep infinity
"""


GATE_SECONDS = 3  # the whole key must come within this: vnc_bridge sends it in its first packet
GATE_WAITING = 16  # connections still sending their key; one more closes the oldest of them

# The gate, run by the job with the node's python3 (3.6 and newer) or the system's own: argv[1] is the desktop's
# folder. It starts only with a whole key (40 letters and digits), writes the port it got to gate, then lets through
# to VNC's socket file only connections that send the key first, within GATE_SECONDS. Of the connections still
# sending their key it keeps the GATE_WAITING newest, so ones that send nothing never keep HPC Hub's own out.
# GATE_SCRIPT % (seconds, waiting) is the gate with other limits (the tests use a longer wait).
GATE_SCRIPT = r"""import collections, hmac, os, re, socket, sys, threading, time
d = sys.argv[1]
key = open(os.path.join(d, "key"), "rb").read()
if not re.match(br"[A-Za-z0-9]{40}\Z", key):
    sys.stderr.write("the desktop's key is not whole\n")
    sys.exit(1)
SECONDS, WAITING = %d, %d
lock = threading.Lock()
waiting = collections.deque()  # connections still sending their key, oldest first
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("", 0))
srv.listen(64)
with open(os.path.join(d, "gate.new"), "w") as f:
    f.write(str(srv.getsockname()[1]))
os.rename(os.path.join(d, "gate.new"), os.path.join(d, "gate"))


def pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def read_key(c):
    end = time.monotonic() + SECONDS
    got = b""
    while len(got) < len(key):
        left = end - time.monotonic()
        if left <= 0:
            return b""
        c.settimeout(left)
        part = c.recv(len(key) - len(got))
        if not part:
            return b""
        got += part
    return got


def let_go(c):  # True if c was still waiting (not closed to make room for a newer one)
    with lock:
        if c in waiting:
            waiting.remove(c)
            return True
    return False


def make_room():
    while len(waiting) >= WAITING:
        try:
            waiting.popleft().shutdown(socket.SHUT_RDWR)  # its read_key ends at once
        except OSError:
            pass


def serve(c):
    try:
        try:
            got = read_key(c)
        finally:
            mine = let_go(c)
        if not (mine and hmac.compare_digest(got, key)):
            c.close()
            return
        v = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        v.settimeout(10)
        v.connect(os.path.join(d, "vnc.sock"))
        c.settimeout(None)
        v.settimeout(None)
        threading.Thread(target=pipe, args=(v, c), daemon=True).start()
        pipe(c, v)
    except (OSError, ValueError):
        c.close()


while True:
    try:
        conn, _ = srv.accept()
    except OSError:  # out of files for a moment: those connections close, and the gate goes on
        time.sleep(0.2)
        continue
    with lock:
        make_room()
        waiting.append(conn)
    try:
        threading.Thread(target=serve, args=(conn,), daemon=True).start()
    except RuntimeError:  # no thread to be had: drop this one
        let_go(conn)
        conn.close()
"""
GATE = GATE_SCRIPT % (GATE_SECONDS, GATE_WAITING)


# The way in that needs no gate: run on the cluster's login, ssh takes it to the node, where this relay joins its
# input and output to VNC's socket file, which only you can open (python3 3.6 and newer). argv[1]: the socket file.
RELAY = r"""import os, socket, sys, threading
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sys.argv[1])


def up():
    try:
        while True:
            data = os.read(0, 65536)
            if not data:
                break
            s.sendall(data)
        s.shutdown(socket.SHUT_WR)
    except OSError:
        s.close()


threading.Thread(target=up, daemon=True).start()
try:
    while True:
        data = s.recv(65536)
        if not data:
            break
        view = memoryview(data)
        while view:
            view = view[os.write(1, view):]
except OSError:
    pass
os._exit(0)
"""
# A node that dies under an open viewer: without this the login's ssh to it waits as long as TCP does (for good when
# the node only hangs) and holds one of the login's sessions, also after HPC Hub closed the stream
NODE_ALIVE = "-o ServerAliveInterval=15 -o ServerAliveCountMax=4"
NODE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")


def relay_command(node: str, job_id: str) -> str:
    """The command, run on the login, whose input and output are the desktop's VNC (RELAY on node). -I: ssh starts it
    in your home, and a threading.py there (or on a PYTHONPATH) must not stand in for Python's own. One line, run by
    sh: a csh login shell can't take a quoted text of several lines."""
    if not NODE_NAME.fullmatch(node or "") or not (job_id or "").isdigit():
        raise ValueError(t("backend.jobs.badIdWords"))
    relay = f"import base64; exec(base64.b64decode('{base64.b64encode(RELAY.encode()).decode()}'))"
    script = ('py=$(command -v python3 || echo /usr/libexec/platform-python); '
              f'exec "$py" -I -c "{relay}" "$HOME/{DIR}/{int(job_id)}/vnc.sock"')
    return f"exec {NODE_SSH} {NODE_ALIVE} -- {shlex.quote(node)} {shlex.quote(f'exec sh -c {shlex.quote(script)}')}"


def body(width: int = 1600, height: int = 900) -> str:
    """The job: a one-time password, the desktop's start script, then TurboVNC in the foreground."""
    width, height = max(640, min(int(width), 7680)), max(480, min(int(height), 4320))
    return f"""set -u
umask 077
d="$HOME/{DIR}/$SLURM_JOB_ID"
if [ "$(printf %s "$d/vnc.sock" | wc -c)" -gt 107 ]; then  # all a Unix socket's path has room for
  echo "@@error The path of your home folder is too long for the desktop: $HOME"
  exit 1
fi
mkdir -p "$d"
chmod 700 "$d"  # also when it was there already, or the home folder hands down its own rights
vnc=""
for c in {TURBOVNC} "$(command -v vncserver 2>/dev/null)"; do
  [ -n "$c" ] && [ -x "$c" ] && {{ vnc=$c; break; }}
done
if [ -z "$vnc" ]; then
  echo "@@error This cluster's compute nodes have no VNC server (TurboVNC or TigerVNC)."
  exit 1
fi
py=""
for c in python3 /usr/libexec/platform-python; do
  command -v "$c" >/dev/null 2>&1 && {{ py=$(command -v "$c"); break; }}
done
if [ -z "$py" ]; then
  echo "@@error This cluster's compute nodes have no python3, which the desktop's gate needs."
  exit 1
fi
pw=$(tr -dc 'A-Za-z0-9' </dev/urandom 2>/dev/null | head -c 8)
printf '%s\\n' "$pw" > "$d/password"
printf '%s\\n' "$pw" | "$(dirname "$vnc")/vncpasswd" -f > "$d/passwd"
tr -dc 'A-Za-z0-9' </dev/urandom 2>/dev/null | head -c 40 > "$d/key"
if [ "$(wc -c < "$d/key" | tr -d ' ')" != 40 ]; then
  echo "@@error The desktop's key could not be written in full (is your home folder full?)."
  exit 1
fi
xvnc="$(dirname "$vnc")/Xvnc"
if ! "$xvnc" -help 2>&1 | grep -q -- -rfbunixpath; then
  echo "@@error This cluster's VNC server is too old: it can't listen on a socket file, which the desktop needs."
  exit 1
fi
cat > "$d/gate.py" <<'GATE'
{GATE}GATE
"$py" -I "$d/gate.py" "$d" >/dev/null &
gate=$!
trap 'kill "$gate" 2>/dev/null' EXIT
i=0
until [ -s "$d/gate" ]; do
  i=$((i + 1))
  if [ "$i" -gt 300 ] || ! kill -0 "$gate" 2>/dev/null; then
    echo "@@error The desktop's gate did not start."
    exit 1
  fi
  sleep 0.1
done
cat > "$d/xstartup" <<'XSTARTUP'
{XSTARTUP}XSTARTUP
chmod 700 "$d/xstartup"
echo "@@starting $vnc"
# its own display, on a socket file in this private folder only (no TCP port): the gate is the way in; the viewer
# speaks the plain VNC password, so only that; -fg: it ends with the job
"$vnc" -fg -localhost -rfbunixpath "$d/vnc.sock" -rfbunixmode 0600 -geometry {width}x{height} -depth 24 \\
  -rfbauth "$d/passwd" -xstartup "$d/xstartup" \\
  -securitytypes VNC 2>&1 | while IFS= read -r line; do
    echo "$line"
    case $line in
      *"started on display"*) echo "${{line##*:}}" | tr -dc 0-9 > "$d/display"; echo "@@ready $(hostname -s)";;
    esac
  done
"""


def status_command(job_id: str) -> str:
    """Slurm's state and, once it has one, the display; never the password."""
    j = int(job_id)
    return (f"q=$(squeue -h -j {j} -o '%T|%N|%r' 2>/dev/null | head -1); echo \"@@state $q\"; "
            f"d=; [ -z \"$q\" ] && d=$(sacct -n -X -P -j {j} -o State 2>/dev/null | head -1); echo \"@@done $d\"; "
            f"echo \"@@display $(cat \"$HOME/{DIR}/{j}/display\" 2>/dev/null)\"; "
            f"echo \"@@gate $(cat \"$HOME/{DIR}/{j}/gate\" 2>/dev/null)\"; "
            f"echo \"@@error $(grep -h '^@@error' \"$HOME/{BATCH_DIR}/{JOB_NAME}-{j}.out\" 2>/dev/null | tail -1 | "
            "cut -c9-)\"; echo @@end")


def password_command(job_id: str) -> str:
    return f"cat \"$HOME/{DIR}/{int(job_id)}/password\""


def key_command(job_id: str) -> str:
    """The gate's key, which vnc_bridge sends first."""
    return f"cat \"$HOME/{DIR}/{int(job_id)}/key\""


def cleanup_command(job_id: str) -> str:
    return f"rm -rf -- \"$HOME/{DIR}/{int(job_id)}\""


def _field(out: str, tag: str) -> str:
    m = re.search(rf"^@@{tag} ?(.*)$", out, re.M)
    return m.group(1).strip() if m else ""


def status(job_id: str, out: str) -> dict:
    """{job, phase: queued|starting|ready|ended, node, port, reason, problem}. port: the gate's, to forward; 0 for a
    desktop of an older HPC Hub, which has none (its VNC port was open to the cluster). RuntimeError on a cut-off
    answer."""
    if not re.search(r"^@@end$", out, re.M):
        raise RuntimeError(t("backend.desktop.stateUnread"))
    state, node, reason = (_field(out, "state").split("|") + ["", "", ""])[:3]
    if not state and _field(out, "done").split(" ")[0] in STILL_ON:  # squeue failed (Slurm busy): not ended
        raise RuntimeError(t("backend.desktop.stateUnread"))
    display, error = _field(out, "display"), _field(out, "error")
    got = {"job": job_id, "node": node if node and not node.startswith("(") else "",
           "reason": "" if reason in ("", "None") else reason, "port": 0, "problem": error}
    if not state:
        got["phase"] = "ended"
        got["problem"] = error or t("backend.desktop.ended",
                                     why=_field(out, "done") or t("backend.desktop.jobGone"))
    elif state in ("PENDING", "REQUEUED", "SUSPENDED", "CONFIGURING"):
        got["phase"] = "queued"
    elif display.isdigit():
        gate = _field(out, "gate")
        got["phase"], got["port"] = "ready", int(gate) if gate.isdigit() else 0
    else:
        got["phase"] = "starting"
    return got
