"""The Desktop: a Linux desktop (Xfce) on a compute node, as a Slurm job, shown on this computer by the app's viewer.

The job starts TurboVNC (as Open OnDemand's desktop does; TigerVNC's vncserver works too) in the foreground, so the
desktop ends with the job. VNC listens on the node itself only (-localhost), with a password made for this desktop.
In front of it a small gate (GATE, python3) listens on the node for HPC Hub: a connection gets through only after it
sent the gate's key, 40 random letters and digits. Other users of the cluster could reach a VNC port open on the node
and try 8-character passwords (VNC's own limit) until one worked (threat model C04). The password, the key and the
display and port they got are kept in ~/.hpc-hub/desktop/<job>/, where only you can read them (never in the job's
log); HPC Hub forwards the gate's port over SSH and the viewer connects through vnc_bridge, which sends the key.

body(...) is the job's script; status_command(job) / status(job, out) read how far it got."""

import re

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


# The gate, run by the job with the node's python3 (3.6 and newer) or the system's own: argv[1] is the desktop's
# folder. It writes the port it got to gate, then lets through only connections that send the key first.
GATE = r'''import hmac, os, socket, sys, threading
d = sys.argv[1]
key = open(os.path.join(d, "key"), "rb").read().strip()
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("", 0))
srv.listen(8)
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


def serve(c):
    try:
        c.settimeout(10)
        got = b""
        while len(got) < len(key):
            part = c.recv(len(key) - len(got))
            if not part:
                break
            got += part
        if not hmac.compare_digest(got, key):
            c.close()
            return
        display = int(open(os.path.join(d, "display")).read().strip())
        v = socket.create_connection(("127.0.0.1", 5900 + display), timeout=10)
        c.settimeout(None)
        v.settimeout(None)
        threading.Thread(target=pipe, args=(v, c), daemon=True).start()
        pipe(c, v)
    except (OSError, ValueError):
        c.close()


while True:
    conn, _ = srv.accept()
    threading.Thread(target=serve, args=(conn,), daemon=True).start()
'''


def body(width: int = 1600, height: int = 900) -> str:
    """The job: a one-time password, the desktop's start script, then TurboVNC in the foreground."""
    width, height = max(640, min(int(width), 7680)), max(480, min(int(height), 4320))
    return f"""set -u
umask 077
d="$HOME/{DIR}/$SLURM_JOB_ID"
mkdir -p "$d"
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
pw=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 8)
printf '%s\\n' "$pw" > "$d/password"
printf '%s\\n' "$pw" | "$(dirname "$vnc")/vncpasswd" -f > "$d/passwd"
tr -dc 'A-Za-z0-9' </dev/urandom | head -c 40 > "$d/key"
cat > "$d/gate.py" <<'GATE'
{GATE}GATE
"$py" "$d/gate.py" "$d" >/dev/null &
gate=$!
trap 'kill "$gate" 2>/dev/null' EXIT
cat > "$d/xstartup" <<'XSTARTUP'
{XSTARTUP}XSTARTUP
chmod 700 "$d/xstartup"
echo "@@starting $vnc"
# its own display, on the node itself only: the gate is the way in; the viewer speaks the plain VNC password, so
# only that; -fg: it ends with the job
"$vnc" -fg -localhost -geometry {width}x{height} -depth 24 -rfbauth "$d/passwd" -xstartup "$d/xstartup" \\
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
