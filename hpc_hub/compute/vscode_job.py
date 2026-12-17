"""How far the VS Code job got, read from Slurm and its log in one call: in the queue, starting, waiting for the
GitHub sign-in (with the code to type), tunnel ready, the VS Code server installing on the node, or ended (and why).

status_command(job) is the shell line to run on the cluster; status(job, its output) reads it."""

import re

from ..core.text import t
from ..terminals import links
from .job_log import log_path
from .sbatch import BATCH_DIR
from .slurm import normalize_start

JOB_NAME = "hpc-hub-vscode"
CLI_DIR = "$HOME/vscode_cli"
# The VS Code command line, the first time: Microsoft's own build (a single program) into ~/vscode_cli, when the
# cluster has no `code` of its own (2026-12-01 report from a Mac: Wulver's job ran $HOME/vscode_cli/code, which only
# the owner had put there by hand, so it failed for everyone else). Runs after the cluster's setup (Yale's module).
CLI_INSTALL = f"""if ! command -v code >/dev/null 2>&1 && [ ! -x "{CLI_DIR}/code" ]; then
  echo "Installing the VS Code command line in ~/vscode_cli (only this once)"
  case "$(uname -m)" in aarch64|arm64) arch=arm64 ;; *) arch=x64 ;; esac
  url="https://code.visualstudio.com/sha/download?build=stable&os=cli-alpine-$arch"
  mkdir -p "{CLI_DIR}" && {{ curl -fsSL "$url" 2>/dev/null || wget -qO- "$url"; }} | tar -xz -C "{CLI_DIR}" 2>/dev/null
  # whatever tar made of a failed download (macOS's takes empty input quietly), the program is there or it isn't
  [ -x "{CLI_DIR}/code" ] || echo "Could not download the VS Code command line: this node may have no internet"
fi
export PATH="{CLI_DIR}:$PATH"
"""


def job_body(cd: str, setup: str, command: str) -> str:
    """The VS Code job's script: into the folder, the cluster's setup, VS Code's command line if missing, the tunnel."""
    return "\n".join(x for x in (cd, setup, CLI_INSTALL, command) if x.strip())
LOG_BYTES = 30_000  # the end of the log is enough: the links and the latest lines
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Queue reasons that never clear by themselves: the job would wait forever. Limits on all your jobs together
# (PerUser, Grp...) do clear when your other jobs end, so they are not here.
NEVER = re.compile(r"not permitted|not allowed|NotAllowed|Invalid(QOS|Qos|Account)|PerJob|PartitionTimeLimit|"
                   r"PartitionNodeLimit|PartitionConfig|BadConstraints|DependencyNeverSatisfied")
# Lines that mean the command did not start (a wrong path, a missing module), worth showing while it still runs
TROUBLE = re.compile(r"command not found|No such file or directory|Permission denied|^\s*error\b|\berror:|"
                     r"Traceback|panicked|Unable to|Could not", re.I)
# why the job ended, by Slurm's state: its words are backend.vscode.why.*
WHY_ENDED = {"TIMEOUT": "timeRanOut", "CANCELLED": "cancelled", "FAILED": "failed", "OUT_OF_MEMORY": "outOfMemory",
             "NODE_FAIL": "nodeFailed", "PREEMPTED": "preempted", "COMPLETED": "stopped"}


def status_command(job_id: str) -> str:
    j = int(job_id)
    fallback = f"$HOME/{BATCH_DIR}/{JOB_NAME}-{j}.out"
    return (f"q=$(squeue -h -j {j} -o '%T|%N|%r|%S' 2>/dev/null | head -1); echo \"@@state $q\"; "
            f"d=; [ -z \"$q\" ] && d=$(sacct -n -X -P -j {j} -o State,ExitCode 2>/dev/null | head -1); "
            f"echo \"@@done $d\"; echo \"@@tz $(date +%z 2>/dev/null)\"; f=$({log_path(job_id)}); "
            f"[ -n \"$f\" ] || f=\"{fallback}\"; "
            f"echo @@log; [ -f \"$f\" ] && tail -c {LOG_BYTES} \"$f\"; echo; echo @@end")


def _field(out: str, tag: str) -> str:
    m = re.search(rf"^@@{tag} ?(.*)$", out, re.M)
    return m.group(1).strip() if m else ""


# sacct's states for a job that hasn't finished: with squeue saying nothing, it was squeue that failed
STILL_ON = ("PENDING", "RUNNING", "CONFIGURING", "COMPLETING", "REQUEUED", "SUSPENDED", "RESIZING")
UNREADABLE = "backend.vscode.stateUnread"


def status(job_id: str, out: str) -> dict:
    """Raises RuntimeError when the answer is cut off or contradicts itself (a dropped connection, squeue failing):
    that is not a job that ended, and the caller asks again."""
    if not re.search(r"^@@end$", out, re.M):
        raise RuntimeError(t(UNREADABLE))
    queue = _field(out, "state").split("|")
    done = _field(out, "done").split("|")
    if not queue[0] and done[0].split(" ")[0] in STILL_ON:
        raise RuntimeError(t(UNREADABLE))
    log = out.split("@@log\n", 1)[1] if "@@log\n" in out else ""
    log = ANSI.sub("", re.split(r"^@@end$", log, maxsplit=1, flags=re.M)[0])
    lines = [x.rstrip() for x in log.splitlines() if x.strip() and x.strip() != "*"]
    state, node, reason, start = (queue + ["", "", "", ""])[:4]
    found = links.find_links(log)
    tunnel = next((x for x in reversed(found) if x.kind == links.TUNNEL), None)
    device = next((x for x in reversed(found) if x.kind == links.DEVICE_LOGIN), None)
    downloading = log.rfind("Downloading Visual Studio Code server")
    started = log.rfind("Server started")
    trouble = [x for x in lines if TROUBLE.search(x) and "*** JOB" not in x]  # Slurm's own end line: said already
    got = {
        "job": job_id, "state": state or done[0].split(" ")[0],
        "node": node if node and not node.startswith("(") else "",
        "reason": "" if reason in ("", "None") else reason,
        "start": normalize_start(start, _field(out, "tz")),
        "tunnel": links.tunnel_name(tunnel.url) if tunnel else "", "url": tunnel.url if tunnel else "",
        "home": "/" + "/".join(tunnel.url.split("/")[5:]) if tunnel else "",
        "device": {"url": device.url, "code": device.code} if device and not tunnel else None,
        "installing": downloading > started, "server": started >= 0,
        "web": next((x.url for x in found if x.kind == links.LOCAL_WEB), ""),
        "problem": "", "tail": lines[-12:], "stuck": False,
    }
    if not state:
        got["phase"] = "ended"
        why = t(f"backend.vscode.why.{WHY_ENDED.get(got['state'].split(' ')[0], 'gone')}")
        got["problem"] = (t("backend.vscode.endedSaid", why=why, said=trouble[-1].strip()) if trouble
                          else t("backend.vscode.ended", why=why))
    elif state in ("PENDING", "REQUEUED", "SUSPENDED"):
        got["phase"] = "queued"
        if NEVER.search(reason):
            got["stuck"] = True
            got["problem"] = t("backend.vscode.cantStart", reason=reason)
    elif tunnel:
        got["phase"] = "ready"
    elif device:
        got["phase"] = "login"
    else:
        got["phase"] = "starting"
        if trouble:
            got["problem"] = trouble[-1].strip()
    return got
