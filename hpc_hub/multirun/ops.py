"""Set up, send, watch and stop a run on several clusters, over each cluster's SSH connection.

sessions: cluster id -> an object with .ssh (SshMaster: ssh.run(command, timeout) -> CompletedProcess) and .cfg
(ClusterConfig). A run is run.json's content (run_files.normalized); each cluster's "folder" is where the project
is (or goes) there. Nothing here asks you anything: the caller asks before setup, submit and stop."""

import json
import posixpath
import re
import shlex
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..agents.ask_all import shell_path
from ..compute import limits as slurm_limits
from ..core import applog
from ..core.config import AgentSettings
from ..core.text import message, t
from ..files import remote_fs
from . import run_files
from .mailbox import PRIVATE_HOME
from .plan import label

GH_PATH = 'export PATH="$HOME/.local/bin:$PATH"'  # where HPC Hub's Tools put gh (agents/research.py)
IGNORE = ("results/", "*.out", "slurm-*.out")  # results stay out of git
BIG_MB = 50  # files this big stay out of a new repo (GitHub turns down 100 MB): the data copy carries them
TIMEOUT = 300
Say = Callable[[str], None]
# git needs a name for a commit; a cluster where you never told git yours gets HPC Hub's on these commits
IDENTITY = ("who=''; git config user.email >/dev/null 2>&1 || "
            "who='-c user.name=HPC-Hub -c user.email=hpc-hub@localhost'")


def _kv(text: str) -> dict[str, list[str]]:
    """key=value lines (a key may come more than once)."""
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and re.match(r"^[a-z_]+$", k):
            out.setdefault(k, []).append(v)
    return out


def _one(kv: dict, key: str) -> str:
    return (kv.get(key) or [""])[-1]


def _run(s: Any, cmd: str, timeout: float = TIMEOUT) -> subprocess.CompletedProcess:
    return s.ssh.run(cmd, timeout=timeout)


def _feed(s: Any, script: str, files: dict[str, str], timeout: float = TIMEOUT) -> subprocess.CompletedProcess:
    """_run for a script that takes files from its stdin (run_files.RECEIVE_SH): the command itself is one argument on
    the cluster, at most 128 KiB."""
    data = run_files.packed(files)
    res = remote_fs.fed(s.ssh, script, [str(len(data))], data, timeout)
    return subprocess.CompletedProcess(res.args, res.returncode, res.stdout.decode("utf-8", "replace"),
                                       res.stderr.decode("utf-8", "replace"))


def _why(e: BaseException) -> str:
    """message(e), but a time limit's own words show the whole command."""
    if isinstance(e, subprocess.TimeoutExpired):
        return t("backend.multirun.noAnswer", seconds=round(e.timeout))
    return message(e)


def _cluster(run: dict, cid: str) -> dict:
    return next(c for c in run["clusters"] if c["id"] == cid)


def _name(s: Any, c: dict) -> str:
    cfg = getattr(s, "cfg", None)
    return getattr(cfg, "name", "") or label(c)


def _tail(text: str, n: int = 300) -> str:
    return " ".join(text.split())[-n:]


def repo_name(run: dict, folder: str) -> str:
    """The GitHub repo's name: the project's, else the folder's, in the characters GitHub takes."""
    raw = str(run.get("project") or posixpath.basename(folder.rstrip("/")) or "project")
    return re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-.")[:90] or "project"


def same_repo(a: str, b: str) -> bool:
    """Whether two remote URLs name one GitHub repo (https, ssh or scp-like; with or without .git)."""
    def key(u: str) -> str:
        u = re.sub(r"^(https?://|ssh://|git://)", "", u.strip().lower())
        u = re.sub(r"^[^@/]+@", "", u).replace(":", "/")
        return re.sub(r"(\.git)?/*$", "", u)
    return bool(a.strip()) and key(a) == key(b)


# ---------------------------------------------------------------- setup

def source_script(run: dict, folder: str) -> str:
    """On the cluster the project is on: a git repo with a .gitignore for results, on GitHub (private, made with gh
    when it has no remote yet), and the run's files (_feed's) pushed to their own branch (run_files.BRANCH)."""
    rid = run["id"]
    f = shell_path(folder)
    ignore = " ".join(shlex.quote(x) for x in IGNORE)
    sync = f"{run_files.base(rid)}/sync"
    reports = f"{run_files.folder(rid)}/reports"
    return "\n".join([
        GH_PATH,
        "fail() { echo \"error=$1\"; [ -n \"${2:-}\" ] && echo \"detail=$(printf '%s' \"$2\" | tr '\\n' ' ')\"; "
        "exit 0; }",
        run_files.RECEIVE_SH,
        'receive_files "$1" || exit 1',  # what it says on stderr is shown (setup)
        f"cd {f} 2>/dev/null || fail no-folder",
        IDENTITY,
        # a folder inside another repo (a home kept in git) gets a repo of its own
        '[ "$(git rev-parse --show-toplevel 2>/dev/null)" = "$(pwd -P)" ] || git init -q || fail git-init',
        "new=no; git rev-parse -q --verify HEAD >/dev/null || new=yes",
        # each rule on a line of its own, also after a file without a final newline
        "endline() { if [ -s \"$1\" ] && [ -n \"$(tail -c 1 \"$1\")\" ]; then echo >> \"$1\"; fi; }",
        f"for l in {ignore}; do grep -qxF \"$l\" .gitignore 2>/dev/null || "
        "{ endline .gitignore; echo \"$l\" >> .gitignore; echo \"ignored=$l\"; }; done",
        'if [ "$new" = yes ]; then',
        # big files stay out of git (kept out in .git/info/exclude, not in your .gitignore): the data copy has them
        "  mkdir -p .git/info",
        f"  find . -path ./.git -prune -o -type f -size +{BIG_MB}M -print | sed 's|^\\./||' | while IFS= read -r b; do",
        # the name as a pattern that matches only itself: [ ] * ? \\ are glob characters there, and a trailing space
        # is dropped unless escaped
        "    e=$(printf '%s' \"$b\" | sed 's/[][*?\\\\]/\\\\&/g; s/ $/\\\\ /')",
        '    endline .git/info/exclude; echo "/$e" >> .git/info/exclude; echo "big=$b"; done',
        '  git add -A && git $who commit -q -m "Project files" || fail commit "$(git status --short | head -n 5)"',
        "elif ! git diff --quiet -- .gitignore 2>/dev/null || ! git ls-files --error-unmatch .gitignore "
        ">/dev/null 2>&1; then",
        '  git add .gitignore && git $who commit -q -m "Ignore results and job output" -- .gitignore || fail commit',
        "fi",
        'echo "dirty=$(git status --porcelain | wc -l)"',
        'echo "branch=$(git rev-parse --abbrev-ref HEAD)"',
        "if url=$(git remote get-url origin 2>/dev/null); then",
        '  out=$(git push -q -u origin HEAD 2>&1) || fail push "$out"',
        "else",
        "  command -v gh >/dev/null 2>&1 || fail gh-missing",
        '  user=$(gh api user --jq .login 2>/dev/null) && [ -n "$user" ] || fail gh-signed-out',
        f'  out=$(gh repo create "$user"/{shlex.quote(repo_name(run, folder))} --private --source . '
        '--remote origin --push 2>&1) || fail repo "$out"',
        "  url=$(git remote get-url origin) || fail repo",
        "fi",
        'echo "url=$url"',
        "command -v gh >/dev/null 2>&1 && gh auth setup-git >/dev/null 2>&1",  # jobs push with gh's sign-in
        # the end of a failed job's output goes on GitHub only when GitHub itself says nobody else can read it there
        '[ "$(gh repo view "$url" --json isPrivate --jq .isPrivate 2>/dev/null)" = true ] && private=yes || private=no',
        'echo "private=$private"',
        # the run's own branch, in this cluster's sync clone
        PRIVATE_HOME + " || fail sync",  # the sync clone may be the first thing in ~/.hpc-hub: yours only
        f"S={sync}",
        'if [ ! -d "$S/.git" ]; then',
        f"  if git ls-remote -q --exit-code --heads origin {run_files.BRANCH} >/dev/null 2>&1; then",
        f'    out=$(git clone -q --single-branch -b {run_files.BRANCH} "$url" "$S" 2>&1) || fail sync "$out"',
        "  else",
        f'    mkdir -p "$S" && git -C "$S" init -q && git -C "$S" remote add origin "$url" && '
        f'git -C "$S" checkout -q -b {run_files.BRANCH} || fail sync',
        "  fi",
        "else",
        '  out=$(git -C "$S" pull -q --rebase 2>&1) || fail sync "$out"',
        "fi",
        'out=$(put_files "$S" 2>&1) || fail sync "$out"',
        f'if [ "$private" = yes ]; then mkdir -p "$S/{reports}" && '
        f"printf '%s\\n' {shlex.quote(str(t('backend.multirun.reportsReadme')))} > \"$S/{reports}/README.md\"; fi",
        f'git -C "$S" add -A -- {run_files.folder(rid)} && {{ git -C "$S" diff --cached --quiet || '
        # no hook of yours: they are for your work, not the run's own files
        f'git -C "$S" $who -c core.hooksPath=/dev/null -c commit.gpgsign=false commit -q --no-verify '
        f'-m "Run {rid}"; }} || fail sync',
        f'out=$(git -C "$S" -c core.hooksPath=/dev/null push -q --no-verify -u origin {run_files.BRANCH} '
        '2>&1) || fail push "$out"',
        "echo ok=yes",
    ]) + "\n"


def clone_script(folder: str, url: str) -> str:
    """On another cluster: the project cloned into folder, or brought up to date when it is already there."""
    f = shell_path(folder)
    return "\n".join([
        GH_PATH,
        "fail() { echo \"error=$1\"; [ -n \"${2:-}\" ] && echo \"detail=$(printf '%s' \"$2\" | tr '\\n' ' ')\"; "
        "exit 0; }",
        "command -v gh >/dev/null 2>&1 && gh auth setup-git >/dev/null 2>&1",  # gh's sign-in for https clones
        f"F={f}",
        f"URL={shlex.quote(url)}",
        'if [ -d "$F/.git" ]; then',
        '  have=$(git -C "$F" remote get-url origin 2>/dev/null)',
        '  echo "have=$have"',
        '  out=$(git -C "$F" pull -q --ff-only 2>&1) || echo "pull=$(printf \'%s\' "$out" | tr \'\\n\' \' \')"',
        'elif [ -e "$F" ] && [ -n "$(ls -A "$F" 2>/dev/null)" ]; then',
        "  fail not-empty",
        "else",
        '  mkdir -p "$(dirname "$F")" && out=$(git clone -q "$URL" "$F" 2>&1) || fail clone "$out"',
        "fi",
        'echo "folder=$(cd "$F" && pwd -P)"',
        "echo ok=yes",
    ]) + "\n"


ERRORS = {"no-folder": "noFolder", "git-init": "gitFailed", "commit": "gitFailed", "push": "pushFailed",
          "gh-missing": "ghMissing", "gh-signed-out": "ghSignedOut", "repo": "repoFailed", "sync": "syncFailed",
          "not-empty": "notEmpty", "clone": "cloneFailed", "no-project": "noProject", "no-run": "noRun",
          "other-repo": "otherRepo"}


def _error(kv: dict, cluster: str, folder: str, **extra) -> str:
    code = _one(kv, "error")
    return t(f"backend.multirun.error.{ERRORS.get(code, 'gitFailed')}", cluster=cluster, folder=folder,
             error=_one(kv, "detail") or code, **extra)


def data_step(run: dict, source: str, data: str, copy_chats: bool) -> dict | None:
    """What still has to be copied that git doesn't carry (big files, data, results kept out of git), for the
    caller to start with the projects' copy (api/methods/projects_copy.py projects.copy: to, into, how, skip,
    chats). It copies the folder into <into>/<the source folder's name>: "same_name" says whether that is the
    cluster's folder. None when data is "none". A cluster with Jobs here off gets no copy: no job runs there."""
    if data not in ("globus", "laptop"):
        return None
    src = _cluster(run, source)["folder"].rstrip("/")
    name = posixpath.basename(src)
    others = [c for c in run["clusters"] if c["id"] != source and c.get("jobs") is not False]
    return {"how": data, "from": source, "to": [c["id"] for c in others], "name": name,
            "into": {c["id"]: posixpath.dirname(c["folder"].rstrip("/")) or "~" for c in others},
            "same_name": {c["id"]: posixpath.basename(c["folder"].rstrip("/")) == name for c in others},
            "skip": [".git"], "chats": bool(copy_chats)}


def setup(sessions: dict[str, Any], run: dict, source: str, data: str, copy_chats: bool, say: Say) -> dict:
    """The project on GitHub (private) with the run's files, and cloned into its folder on every other cluster.
    Returns {"ok", "repo": url, "private": whether failed jobs' output goes in its reports/, "branch",
    "big_files", "uncommitted", "ignored", "clusters": {id: {"ok", "text",
    "folder"}}, "data": data_step(...)}. Stops at the first problem on the source; another cluster's problem
    is only that cluster's."""
    run = run_files.normalized(run)
    plan = run_files.plan_of(run)
    out: dict = {"ok": False, "repo": "", "private": False, "branch": "", "big_files": [], "uncommitted": 0,
                 "ignored": [], "clusters": {}, "data": None}
    src_c = _cluster(run, source)
    s = sessions.get(source)
    name = _name(s, src_c)
    if s is None:
        out["clusters"][source] = {"ok": False, "text": t("backend.multirun.notConnected", cluster=name)}
        return out
    say(t("backend.multirun.setup.repo", cluster=name))
    try:
        res = _feed(s, source_script(run, src_c["folder"]), run_files.repo_files(run, plan))
    except (OSError, subprocess.SubprocessError) as e:
        out["clusters"][source] = {"ok": False, "text": t("backend.multirun.unreachable", cluster=name,
                                                          error=_why(e))}
        return out
    kv = _kv(res.stdout)
    out.update(big_files=kv.get("big", []), ignored=kv.get("ignored", []), branch=_one(kv, "branch"),
               repo=_one(kv, "url"), private=_one(kv, "private") == "yes")
    out["uncommitted"] = int(_one(kv, "dirty").strip() or 0) if _one(kv, "dirty").strip().isdigit() else 0
    if _one(kv, "ok") != "yes":
        if not _one(kv, "error"):
            kv = {"error": ["sync"], "detail": [_tail(res.stderr or res.stdout) or f"exit {res.returncode}"]}
        out["clusters"][source] = {"ok": False, "text": _error(kv, name, src_c["folder"])}
        return out
    out["clusters"][source] = {"ok": True, "folder": src_c["folder"],
                               "text": t("backend.multirun.setup.ready", cluster=name, folder=src_c["folder"])}
    for c in run["clusters"]:
        if c["id"] == source:
            continue
        out["clusters"][c["id"]] = _clone_one(sessions.get(c["id"]), c, out["repo"], say)
    out["data"] = data_step(run, source, data, copy_chats)
    out["ok"] = all(r["ok"] for r in out["clusters"].values())
    return out


def _clone_one(s: Any, c: dict, url: str, say: Say) -> dict:
    name = _name(s, c)
    if s is None:
        return {"ok": False, "text": t("backend.multirun.notConnected", cluster=name)}
    say(t("backend.multirun.setup.clone", cluster=name))
    try:
        res = _run(s, clone_script(c["folder"], url))
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "text": t("backend.multirun.unreachable", cluster=name, error=_why(e))}
    kv = _kv(res.stdout)
    if _one(kv, "ok") != "yes":
        if not _one(kv, "error"):
            kv = {"error": ["clone"], "detail": [_tail(res.stderr or res.stdout) or f"exit {res.returncode}"]}
        return {"ok": False, "text": _error(kv, name, c["folder"])}
    have = _one(kv, "have")
    if have and not same_repo(have, url):
        return {"ok": False, "text": t("backend.multirun.error.otherRepo", cluster=name, folder=c["folder"],
                                       url=have)}
    if pulled := _one(kv, "pull"):  # its own commits or changes: it stays as it is, the jobs run what is there
        return {"ok": True, "folder": c["folder"],
                "text": t("backend.multirun.setup.notUpdated", cluster=name, error=pulled.strip())}
    return {"ok": True, "folder": c["folder"],
            "text": t("backend.multirun.setup.ready", cluster=name, folder=c["folder"])}


# ---------------------------------------------------------------- submit

SCRONTAB_OFF = ("disabled", "not enabled", "not supported", "command not found", "invalid")


def prepare_script(run: dict, cid: str) -> str:
    """The project up to date, the run's sync clone, and whether scrontab may be used here."""
    rid = run["id"]
    f = shell_path(_cluster(run, cid)["folder"])
    return "\n".join([
        GH_PATH,
        "fail() { echo \"error=$1\"; [ -n \"${2:-}\" ] && echo \"detail=$(printf '%s' \"$2\" | tr '\\n' ' ')\"; "
        "exit 0; }",
        f"F={f}", f"B={run_files.base(rid)}", 'S="$B/sync"',
        'echo "home=$HOME"',
        '[ -d "$F/.git" ] || fail no-project',
        'url=$(git -C "$F" remote get-url origin 2>/dev/null) || fail no-project',
        'out=$(git -C "$F" pull -q --ff-only 2>&1) || echo "pull=$(printf \'%s\' "$out" | tr \'\\n\' \' \')"',
        PRIVATE_HOME + ' && mkdir -p "$B/logs"',
        f'R="$S/{run_files.folder(rid)}"',
        # through the run's own scripts when they are there: other scripts of the run may be at work in the clone (then
        # they bring it up to date), and one that was cut off may have left lines to commit
        'if [ -f "$R/bin/common.sh" ]; then',
        f"  out=$( (RUN={rid}; CL={shlex.quote(cid)}; BASE=$B; HPCHUB_LOCK_WAIT=20",
        '    . "$R/bin/common.sh"; trap unlock EXIT; trap "exit 1" HUP INT TERM',
        '    if lock; then pull || g pull -q --rebase; fi) 2>&1) || fail sync "$out"',
        'elif [ -d "$S/.git" ]; then out=$(git -C "$S" pull -q --rebase 2>&1) || fail sync "$out"',
        # it takes its place whole: another window may submit the same run now, or this one be cut off
        'else n="$B/.sync-$$"',
        '  find "$B" -maxdepth 1 -type d -name ".sync-*" -mmin +1440 -exec rm -rf {} + 2>/dev/null',
        f'  out=$(git clone -q --single-branch -b {run_files.BRANCH} "$url" "$n" 2>&1) || fail sync "$out"',
        '  out=$(mv -T "$n" "$S" 2>&1) || { rm -rf "$n"; [ -d "$S/.git" ] || fail sync "$out"; }; fi',
        f'[ -f "$S/{run_files.folder(rid)}/run.json" ] || fail no-run',
        # scrontab -l: 0 with entries, an error naming no crontab when there are none, or it is off here
        'if command -v scrontab >/dev/null 2>&1; then s=$(scrontab -l 2>&1 </dev/null); rc=$?; '
        'echo "scrontab_rc=$rc"; echo "scrontab_says=$(printf \'%s\' "$s" | head -n 3 | tr \'\\n\' \' \')"; '
        "else echo scrontab_rc=127; fi",
        "echo ok=yes",
    ]) + "\n"


def scrontab_usable(rc: str, says: str) -> bool:
    """scrontab -l answered with your entries, or with "no crontab for you": usable. Off, missing: not."""
    text = says.lower()
    if rc == "127" or any(w in text for w in SCRONTAB_OFF):
        return False
    return rc == "0" or "no crontab" in text


def _settings(s: Any, agent: str) -> AgentSettings:
    cfg = getattr(s, "cfg", None)
    found = getattr(cfg, agent, None) if cfg is not None else None
    return found if isinstance(found, AgentSettings) else AgentSettings(command=agent)


def _longest_minutes(cid: str, profile) -> int | None:
    """The longest a job may run there, from the limits HPC Hub read before (None: not known)."""
    try:
        lim = slurm_limits.cached(cid)
    except (OSError, ValueError) as e:
        applog.note(f"multirun: no limits for {cid}: {e}")
        return None
    return lim.longest(profile.partition, profile.qos)[0] if lim else None


def _whole_nodes(cid: str, partition: str) -> bool:
    try:
        lim = slurm_limits.cached(cid)
    except (OSError, ValueError):  # quiet: _longest_minutes says so in the log
        return False
    rules = lim.rules.get(partition or lim.default_partition, {}) if lim else {}
    return rules.get("OverSubscribe", "").startswith("EXCLUSIVE")


def install_scrontab_command(run_id: str, entry: str) -> str:
    """Your scrontab with this run's lines put in (replacing older ones of the run); everything else stays."""
    b = run_files.base(run_id)
    marks = f"/^# {run_files.JOB_PREFIX}{run_id} begin$/,/^# {run_files.JOB_PREFIX}{run_id} end$/d"
    return (f"{{ scrontab -l 2>/dev/null </dev/null | sed {shlex.quote(marks)}; printf %s {shlex.quote(entry)}; }} "
            f"> {b}/scrontab.new && scrontab {b}/scrontab.new </dev/null && rm -f {b}/scrontab.new && "
            f"echo scrontab > {b}/watcher && echo watcher=scrontab")


def watch_job_command(run_id: str) -> str:
    """The watcher as a job, unless this run's is in the queue already (the run was submitted before)."""
    b, name = run_files.base(run_id), run_files.watcher_name(run_id)
    return (f"cd {b} && q=$(squeue -h -u \"${{USER:-$(id -un)}}\" -o '%i|%j|%T' </dev/null) && "
            f"id=$(printf '%s\\n' \"$q\" | awk -F'|' -v n={name} '$2 == n {{print $1; exit}}') && "
            '{ [ -n "$id" ] || id=$(sbatch --parsable watch-job.sh </dev/null); } && id=${id%%;*} && '
            'echo "job:$id" > watcher && echo "watcher=job:$id"')


SUBMIT_TIME = 540.0  # seconds for a whole submit: hpchub waits 600 (hpchub WAIT) for its answer
SEND_TIME = 200  # seconds of sbatch on one cluster; what is left goes in the next rounds of bin/tidy.sh
SEND_LEAST = 20  # also when the time for the whole submit is nearly over
END_TIME = 60  # seconds kept for what follows the last sbatch: the push to GitHub, the watcher, the answer
SENT = "@@sent"  # the send command came to its end
# a number of the home folder's own, made the first time: clusters that share a home folder share the run's files too
HOME_ID = (PRIVATE_HOME + ' && cd "$HOME/.hpc-hub" && { [ -s home-id ] || { n=$(mktemp home-id-XXXXXX) && '
           "od -An -N16 -tx1 /dev/urandom | tr -d ' \\n' > \"$n\" && { ln \"$n\" home-id 2>/dev/null; "
           'rm -f "$n"; }; }; }; echo "home_id=$(cat home-id)"')


def submit(sessions: dict[str, Any], run: dict, say: Say, until: float = 0.0) -> dict:
    """sbatch every job on every cluster of the run, in its order and with its nice, then start the watcher on the
    agent's cluster. The clusters go side by side, within one time limit for all of them (until, in time.monotonic's
    seconds). Returns {cluster id: {"jobs": {job: slurm id}, "later": [jobs that didn't go yet, for a full queue or for
    the time: they go in bin/tidy.sh's rounds], "watcher": "scrontab" | "job:<id>" | "" (the agent is elsewhere),
    "error": ""}}. Again for the same run: it goes on from there, and no job goes twice."""
    run = run_files.normalized(run)
    plan = run_files.plan_of(run)
    until = until or time.monotonic() + SUBMIT_TIME
    # Jobs here off: no job goes there, but it gets the sync clone, and the watcher where the agent is
    entries = [e for e in plan["clusters"] if e["eligible"] or e.get("jobs") is False]
    if not entries:
        return {}

    def home(entry: dict) -> str:
        s = sessions.get(entry["id"])
        try:
            return _one(_kv(_run(s, HOME_ID, _left(until, 60)).stdout), "home_id") if s else ""
        except (OSError, subprocess.SubprocessError):  # quiet: it doesn't answer, and _submit_one says so
            return ""

    with ThreadPoolExecutor(len(entries), thread_name_prefix="multirun-submit") as pool:
        groups: dict[str, list[dict]] = {}
        for entry, found in zip(entries, pool.map(home, entries), strict=True):
            groups.setdefault(found or f"cluster {entry['id']}", []).append(entry)

        def send(group: list[dict]) -> dict:  # one home folder: one after another, as each writes the same files
            return {e["id"]: _submit_one(sessions.get(e["id"]), run, plan, e, say, until) for e in group}
        done = {cid: r for part in pool.map(send, groups.values()) for cid, r in part.items()}
    return {e["id"]: done[e["id"]] for e in entries}


def _left(until: float, most: float = TIMEOUT) -> float:
    """The time limit of one command of a submit: what is left of the whole, but never so little that it can't run."""
    return min(most, max(30.0, until - time.monotonic()))


def _submit_one(s: Any, run: dict, plan: dict, entry: dict, say: Say, until: float) -> dict:
    cid, rid = entry["id"], run["id"]
    c = _cluster(run, cid)
    name = _name(s, c)
    watched = bool(c.get("agent"))
    res_out: dict = {"jobs": {}, "later": [], "watcher": "", "error": ""}
    if s is None:
        res_out["error"] = t("backend.multirun.notConnected", cluster=name)
        return res_out
    say(t("backend.multirun.submit.cluster", cluster=name))
    try:
        kv = _kv(_run(s, prepare_script(run, cid), _left(until)).stdout)
        if _one(kv, "ok") != "yes":
            res_out["error"] = _error(kv, name, c["folder"], run=rid)
            return res_out
        home = _one(kv, "home")
        scron = scrontab_usable(_one(kv, "scrontab_rc"), _one(kv, "scrontab_says"))
        profile = run_files.cluster_profile(run, cid, s.cfg.profile)
        files = run_files.cluster_files(run, plan, cid, profile, _settings(s, c.get("agent") or "claude"),
                                        "none" if not watched else "scrontab" if scron else "job")
        small = run_files.watch_profile(run, cid, s.cfg.profile, _whole_nodes(cid, profile.partition))
        if watched and not scron:
            files["watch-job.sh"] = run_files.watch_job_script(rid, cid, small, _longest_minutes(cid, small), home)
        put = _feed(s, f'{run_files.RECEIVE_SH}receive_files "$1" && put_files {run_files.base(rid)}', files,
                    _left(until))
        if put.returncode != 0:
            res_out["error"] = t("backend.multirun.error.writeFailed", cluster=name,
                                 error=_tail(put.stderr) or f"exit {put.returncode}")
            return res_out
        watcher = "" if not watched else install_scrontab_command(
            rid, run_files.scrontab_entry(rid, cid, small, home)) if scron else watch_job_command(rid)
        _send(s, rid, cid, name, entry["order"], watcher, res_out, say, until)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        res_out["error"] = t("backend.multirun.unreachable", cluster=name, error=_why(e))
    return res_out


def send_command(run_id: str, cid: str, seconds: int) -> str:
    """bin/send.sh for all of the cluster's jobs, no sbatch after these seconds. The scripts of a run that an older HPC
    Hub set up want the names, and send again what is in the queue: those are left out here."""
    b, d = run_files.sync_bin(run_id), run_files.base(run_id)
    order = f"{d}/sync/{run_files.folder(run_id)}/order/{shlex.quote(cid)}"
    return "\n".join([
        "trap : PIPE",  # nobody reads the answer any more: what comes next is still done
        f"export HPCHUB_SEND_UNTIL=$(( $(date +%s) + {int(seconds)} ))",
        f"if grep -q HPCHUB_SEND_UNTIL {b}/send.sh; then",
        f"  sh {b}/send.sh {run_id} {shlex.quote(cid)} </dev/null; code=$?",
        "elif q=$(squeue -h -u \"${USER:-$(id -un)}\" -o '%i|%j|%T' </dev/null); then",
        f"  printf '%s\\n' \"$q\" | awk -F'|' -v p={run_files.JOB_PREFIX}{run_id}- "
        "'index($2, p) == 1 {print \"ok\", substr($2, length(p) + 1), $1}' | grep -v '^ok watch '",
        f"  set -f; set -- $(printf '%s\\n' \"$q\" | awk -F'|' -v p={run_files.JOB_PREFIX}{run_id}- "
        "'f == 1 {there[$2] = 1; next} {split($0, a, \" \"); if (a[1] != \"\" && !((p a[1]) in there)) print a[1]}' "
        f"f=1 - f=2 {order})",
        f"  code=0; [ $# -eq 0 ] || {{ sh {b}/send.sh {run_id} {shlex.quote(cid)} \"$@\" </dev/null; code=$?; }}",
        "else code=1; fi",
        "unset HPCHUB_SEND_UNTIL",
        f"echo {SENT}",
    ])


def _sent_so_far(s: Any, rid: str) -> dict[str, str] | None:
    """{job: slurm id} of what the cluster has, after a send that broke off (None: it doesn't answer)."""
    try:
        res = _run(s, f"cd {run_files.base(rid)} && grep -r '' sent </dev/null; echo {SENT}", timeout=20)
    except (OSError, subprocess.SubprocessError):  # quiet: the send's own error is shown
        return None
    lines = res.stdout.splitlines()
    if SENT not in lines:
        return None
    found = (line.removeprefix("sent/").partition(":") for line in lines if line.startswith("sent/"))
    return {job: sid.strip() for job, _, sid in found}


def _send(s: Any, rid: str, cid: str, name: str, order: list[str], watcher: str, res_out: dict, say: Say,
          until: float) -> None:
    """The cluster's jobs into its queue (bin/send.sh), then its watcher, in one command: with the connection or HPC Hub
    gone, the cluster still does both. Fills in res_out."""
    code, broke, out, err = 0, "", "", ""
    if order or watcher:  # neither with Jobs here off and the agent elsewhere
        seconds = int(max(SEND_LEAST, min(SEND_TIME, until - time.monotonic() - END_TIME)))
        send = send_command(rid, cid, seconds) if order else f"code=0; echo {SENT}"
        try:
            res = _run(s, f"{send}\n{watcher or ':'}\nexit $code", max(seconds + 30.0, _left(until)))
            code, out, err = res.returncode, res.stdout, res.stderr
            broke = "" if SENT in out.splitlines() else _tail(err) or f"exit {code}"
        except (OSError, subprocess.SubprocessError) as e:
            broke = _why(e)
    why, busy, off = "", False, set()
    for line in out.splitlines():
        word, _, rest = line.partition(" ")
        job, _, text = rest.partition(" ")
        if word == "ok" and text:
            res_out["jobs"][job] = text.strip()
        elif word == "off":  # another cluster has it, or it is done
            off.add(job)
        elif word in ("fail", "wait"):
            why = text.strip()
        busy = busy or line == "busy"
    if broke:
        so_far = _sent_so_far(s, rid) or {}
        res_out["jobs"].update({j: so_far[j] for j in order if j in so_far})
    n = len(res_out["jobs"])
    res_out["later"] = [j for j in order if j not in res_out["jobs"] and j not in off]
    rest_n = len(res_out["later"])
    if broke:
        res_out["error"] = t("backend.multirun.submit.brokeOff", cluster=name, error=broke, n=n)
        return
    if busy:
        res_out["error"] = t("backend.multirun.submit.busy", cluster=name, n=n)
    elif rest_n and not n:  # the watcher still starts, and they go when the queue takes them
        res_out["error"] = t("backend.multirun.submit.noneSent", cluster=name,
                             error=why or _tail(err) or f"exit {code}")
    elif rest_n:
        key = "queueFull" if why else "timeUp"
        say(t(f"backend.multirun.submit.{key}", cluster=name, n=n, rest=rest_n))
    if watcher:
        res_out["watcher"] = _one(_kv(out), "watcher")
        if not res_out["watcher"] and not res_out["error"]:
            res_out["error"] = t("backend.multirun.error.watcherFailed", cluster=name,
                                 error=_tail(err) or "scrontab")


# ---------------------------------------------------------------- status

# the last thing a cluster logged about a job, as a board cell
CELL = {"submitted": "waiting", "resubmitted": "waiting", "claimed": "running", "started": "running",
        "finished": "done", "failed": "failed", "fixed": "fixed", "cancelled": "cancelled", "tie-yield": "tie",
        "lost": "lost", "noclaim": "noclaim"}
EVENTS_SHOWN = 200


def status_script(run_id: str, folder: str, cid: str = "") -> str:
    """This cluster's queue, watcher, SU cap and SU used (bin/cap.sh: none in a run of an older HPC Hub), and the
    run's shared files: from the sync clone (after a fetch, so they are as GitHub has them, plus this cluster's events
    not pushed yet), else from the project folder."""
    d = run_files.folder(run_id)
    f = shell_path(folder) if folder else '""'
    return "\n".join([
        f"B={run_files.base(run_id)}", 'S="$B/sync"', f"F={f}",
        'echo "@@LOOK"; cat "$B/last-look" 2>/dev/null; echo',
        'echo "@@WATCHER"; cat "$B/watcher" 2>/dev/null; echo',
        "if q=$(squeue -h -u \"${USER:-$(id -un)}\" -o '%i|%j|%T' 2>/dev/null </dev/null); then",
        f"  echo \"@@QUEUE\"; printf '%s\\n' \"$q\" | grep '|{run_files.JOB_PREFIX}{run_id}-'",
        "fi",
        *([f'if [ -f "$S/{d}/bin/cap.sh" ]; then echo "@@SU"; sh "$S/{d}/bin/cap.sh" {run_id} {shlex.quote(cid)} '
           "</dev/null 2>/dev/null; fi"] if cid else []),
        'if [ -d "$S/.git" ]; then G="$S"; git -C "$G" fetch -q 2>/dev/null </dev/null && ref="@{u}" || ref=HEAD',
        f'elif [ -d "$F/.git" ]; then G="$F"; git -C "$G" fetch -q origin {run_files.BRANCH} 2>/dev/null </dev/null '
        "&& ref=FETCH_HEAD || ref=''",
        "else G=''; fi",
        'if [ -n "$G" ] && [ -n "$ref" ]; then',
        f'  echo "@@RUN"; git -C "$G" show "$ref:{d}/run.json" 2>/dev/null',
        f'  for p in $(git -C "$G" ls-tree --name-only "$ref" {d}/claims/ {d}/order/ {d}/caps/ 2>/dev/null); do',
        '    echo "@@FILE ${p#*/runs/*/}"; git -C "$G" show "$ref:$p" 2>/dev/null; done',
        f'  echo "@@EVENTS"; git -C "$G" show "$ref:{d}/events.log" 2>/dev/null',
        f'  [ "$G" = "$S" ] && cat "$S/{d}/events.log" 2>/dev/null',
        f'  echo "@@NOTES"; git -C "$G" show "$ref:{d}/notes.md" 2>/dev/null',
        "fi",
        "echo @@END",
    ]) + "\n"


def parse_status(text: str) -> dict:
    """status_script's answer: {"look", "watcher", "queue": {name: state} | None, "su": {"cap", "spent"} | None,
    "run", "claims", "order", "caps": {cluster id: SU}, "events": [line], "notes"}."""
    out: dict = {"look": None, "watcher": "", "queue": None, "su": None, "run": None, "claims": {}, "order": {},
                 "caps": {}, "events": [], "notes": ""}
    part, buf, name = "", [], ""

    def close():
        body = "\n".join(buf).strip()
        if part == "LOOK":
            out["look"] = int(body) if body.isdigit() else None
        elif part == "WATCHER":
            out["watcher"] = body
        elif part == "QUEUE":
            out["queue"] = {}
            for line in buf:
                bits = line.strip().split("|")
                if len(bits) == 3:
                    out["queue"][bits[1]] = bits[2]
        elif part == "SU":
            kv = {k: v.strip() for k, _, v in (line.partition("=") for line in buf)}
            out["su"] = {k: int(kv[k]) if kv.get(k, "").isdigit() else None for k in ("cap", "spent")}
        elif part == "FILE" and name.startswith("caps/"):
            if body.isdigit():
                out["caps"][name[5:]] = int(body)
        elif part == "RUN":
            try:
                out["run"] = json.loads(body) if body else None
            except ValueError as e:
                applog.note(f"multirun: run.json on the cluster isn't JSON ({e})")
        elif part == "FILE" and name.startswith("claims/"):
            out["claims"][name[7:]] = body.split()
        elif part == "FILE" and name.startswith("order/"):
            out["order"][name[6:]] = [line.split()[0] for line in buf if line.strip()]
        elif part == "EVENTS":
            out["events"] = [line for line in buf if line.strip()]
        elif part == "NOTES":
            out["notes"] = "\n".join(buf)

    for line in text.splitlines():
        if line.startswith("@@"):
            close()
            word, _, rest = line[2:].partition(" ")
            part, buf, name = word, [], rest.strip()
        else:
            buf.append(line)
    close()
    return out


def parse_notes(text: str) -> list[dict]:
    """notes.md: each "## <time> <who>" and the text under it."""
    notes: list[dict] = []
    for line in text.splitlines():
        if line.startswith("## "):
            time_, _, who = line[3:].strip().partition(" ")
            notes.append({"time": time_, "who": who.strip(), "text": ""})
        elif notes:
            notes[-1]["text"] += line + "\n"
    for n in notes:
        n["text"] = n["text"].strip()
    return notes


def _events(lines: list[str]) -> list[tuple[int, str, str, str, str, str]]:
    """(epoch, cluster, kind, job, text, line), oldest first, each line once."""
    out = []
    for line in dict.fromkeys(x.strip() for x in lines if x.strip()):
        bits = line.split(" ", 4)
        if len(bits) >= 4 and bits[0].isdigit():
            out.append((int(bits[0]), bits[1], bits[2], bits[3], bits[4] if len(bits) == 5 else "", line))
    return sorted(out, key=lambda e: e[0])


def _round(job: str, events: list) -> int:
    """How many times the job was fixed (bin/common.sh fixes): a claim made before the last fix no longer holds."""
    return sum(1 for e in events if e[2] == "fixed" and e[3] == job)


def _owner(claim: list[str], round_: int) -> str:
    """The cluster that has the job (bin/common.sh owner). A claim without a round is from an older HPC Hub, where
    the cluster that fixed a job kept it."""
    if len(claim) > 3 and claim[3].isdigit() and int(claim[3]) < round_:
        return ""
    return claim[0] if claim else ""


def _cell(job: str, cid: str, live: str | None, known: bool, events: list, owner: str) -> str:
    if live:
        if live in ("RUNNING", "COMPLETING"):
            return "running"
        return "fixed" if any(e[1] == cid and e[2] == "resubmitted" and e[3] == job for e in events) else "waiting"
    mine = [e for e in events if e[1] == cid and e[3] == job and e[2] in CELL]
    cell = CELL[mine[-1][2]] if mine else "waiting"
    if known and cell in ("waiting", "running") and mine:
        # it left this cluster's queue with nothing logged since: stopped there (killed, or cancelled by hand)
        return "failed" if cell == "running" and owner == cid else "cancelled"
    return cell


def status(sessions: dict[str, Any], run_id: str, folder_by_cluster: dict[str, str]) -> dict:
    """The run's board: {"jobs": [{"name", "cells": {cluster id: waiting|running|cancelled|tie|failed|fixed|done|
    lost|noclaim|capped|nojobs (Jobs here off)}}], "watchers": {cluster id: {"agent", "last_look", "kind"}},
    "notes": [{"time", "who", "text"}], "events": [line], "clusters": {cluster id: {"answered": bool, "error": str}}}.
    The shared files come from the first cluster that has them; each connected cluster adds its own queue and
    watcher."""
    looks: dict[str, dict] = {}
    answered: dict[str, dict] = {}
    for cid, folder in folder_by_cluster.items():
        s = sessions.get(cid)
        if s is None:
            answered[cid] = {"answered": False, "error": t("backend.multirun.notConnected", cluster=cid)}
            continue
        try:
            looks[cid] = parse_status(_run(s, status_script(run_id, folder, cid), timeout=60).stdout)
            answered[cid] = {"answered": True, "error": ""}
        except (OSError, subprocess.SubprocessError) as e:
            why = t("backend.multirun.unreachable", cluster=_name(s, {"id": cid}), error=_why(e))
            answered[cid] = {"answered": False, "error": why}
    shared = next((x for x in looks.values() if x["run"]), None) or {"run": None, "claims": {}, "order": {},
                                                                      "caps": {}, "notes": ""}
    run = shared["run"] or {"clusters": [{"id": c} for c in folder_by_cluster], "jobs": []}
    events = _events([line for x in looks.values() for line in x["events"]])
    clusters = [c["id"] for c in run["clusters"]]
    off = {c["id"] for c in run["clusters"] if c.get("jobs") is False}  # Jobs here off: no job goes there
    su = _su(clusters, looks, shared.get("caps") or {})
    jobs = []
    for j in run.get("jobs", []):
        owner = _owner(shared["claims"].get(j["name"]) or [], _round(j["name"], events))
        cells = {}
        for cid in clusters:
            if cid in off:
                cells[cid] = "nojobs"
                continue
            if shared["order"] and j["name"] not in shared["order"].get(cid, []):
                continue  # not one of this cluster's jobs (too big for it)
            look = looks.get(cid)
            queue = look["queue"] if look else None
            live = (queue or {}).get(run_files.job_name(run_id, j["name"]))
            cells[cid] = _cell(j["name"], cid, live, queue is not None, events, owner)
            if not live and cells[cid] in ("waiting", "cancelled") and owner in ("", cid) and _full(su.get(cid)):
                cells[cid] = "capped"  # not sent there, or its waiting copy cancelled, for the SU cap
        jobs.append({"name": j["name"], "cells": cells, "claimed_by": owner})
    watchers = {c["id"]: {"agent": c.get("agent", ""), "last_look": looks[c["id"]]["look"] if c["id"] in looks
                          else None, "kind": looks[c["id"]]["watcher"] if c["id"] in looks else ""}
                for c in run["clusters"]}
    return {"jobs": jobs, "watchers": watchers, "notes": parse_notes(shared["notes"]),
            "events": [e[5] for e in events][-EVENTS_SHOWN:], "clusters": answered, "su": su}


def _su(clusters: list[str], looks: dict[str, dict], caps: dict[str, int]) -> dict[str, dict]:
    """Each cluster's {"spent", "cap"}: what the cluster itself says (bin/cap.sh), else its cap on GitHub with the SU
    used not known (not connected). None of a cluster that said nothing and has no cap: a run of an older HPC Hub
    shows no SU lines at all."""
    out = {}
    for cid in clusters:
        own = (looks.get(cid) or {}).get("su")
        if own:
            out[cid] = own
        elif cid in caps:
            out[cid] = {"spent": None, "cap": caps[cid]}
    return out


def _full(su: dict | None) -> bool:
    """The cluster reached its SU cap: no new job starts there (bin/common.sh capped)."""
    return bool(su) and su["cap"] is not None and su["spent"] is not None and su["spent"] >= su["cap"]


def set_cap(s: Any, run: dict, cid: str, cap: int | None) -> dict:
    """A new SU cap on cid (None: none), set on that cluster (bin/cap.sh), then its housekeeping at once (tidy.sh):
    its waiting copies are cancelled at the cap, or the jobs held back by it go under a higher one."""
    name = _name(s, _cluster(run, cid))
    res = _run(s, f"sh {run_files.sync_bin(run['id'])}/cap.sh {run['id']} {shlex.quote(cid)} "
                  f"{'none' if cap is None else int(cap)} </dev/null")
    kv = _kv(res.stdout)
    if "cap" not in kv:
        if res.returncode == 127 or "No such file" in res.stderr:
            raise RuntimeError(t("backend.multirun.capOld", cluster=name))
        raise RuntimeError(t("backend.multirun.capFailed", cluster=name,
                             error=_tail(res.stderr) or f"exit {res.returncode}"))
    tidy(s, run["id"], cid)
    spent = _one(kv, "spent")
    return {"cap": cap, "spent": int(spent) if spent.isdigit() else None}


# ---------------------------------------------------------------- housekeeping

def tidy(s: Any, run_id: str, cid: str) -> str:
    """One round of bin/tidy.sh on a cluster without the agent: "open", "done", "stopped", or "" when it didn't say
    (no run there, or the cluster didn't answer as it should)."""
    # it stops sending in time to push and answer; thousands of jobs go over several rounds
    res = _run(s, f"HPCHUB_SEND_UNTIL=$(( $(date +%s) + 110 )) sh {run_files.sync_bin(run_id)}/tidy.sh {run_id} "
                  f"{shlex.quote(cid)} </dev/null", timeout=180)
    return _one(_kv(res.stdout), "state")


# ---------------------------------------------------------------- stop

def stop_command(run_id: str, cid: str) -> str:
    """stop.sh in the sync clone; without one (never sent there), its waiting copies and watcher by name."""
    prefix = run_files.JOB_PREFIX + run_id + "-"
    return (f"if [ -f {run_files.sync_bin(run_id)}/stop.sh ]; then sh {run_files.sync_bin(run_id)}/stop.sh {run_id} "
            f"{shlex.quote(cid)}; else squeue -h -u \"${{USER:-$(id -un)}}\" -t PENDING -o '%i|%j|%T' </dev/null | "
            f"while IFS='|' read -r i n st; do case \"$n\" in {prefix}watch) scancel \"$i\" ;; "
            f"{prefix}*) scancel \"$i\" && echo \"cancelled ${{n#{prefix}}} $i\" ;; esac; done; "
            f"scancel --name={prefix}watch 2>/dev/null; true; fi")


def stop(sessions: dict[str, Any], run: dict, say: Say) -> dict:
    """Cancel the run's waiting copies and its watchers on every cluster (copies already running go on).
    Returns {cluster id: {"ok", "cancelled": {job: slurm id}, "error"}}."""
    out = {}
    for c in run["clusters"]:
        cid = c["id"]
        s = sessions.get(cid)
        name = _name(s, c)
        if s is None:
            out[cid] = {"ok": False, "cancelled": {}, "error": t("backend.multirun.notConnected", cluster=name)}
            continue
        say(t("backend.multirun.stop.cluster", cluster=name))
        try:
            res = _run(s, stop_command(run["id"], cid), timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            out[cid] = {"ok": False, "cancelled": {},
                        "error": t("backend.multirun.unreachable", cluster=name, error=_why(e))}
            continue
        cancelled = {p[1]: p[2] for line in res.stdout.splitlines()
                     if len(p := line.split()) == 3 and p[0] == "cancelled"}
        ok = res.returncode == 0
        out[cid] = {"ok": ok, "cancelled": cancelled,
                    "error": "" if ok else t("backend.multirun.stop.failed", cluster=name,
                                             error=_tail(res.stderr) or f"exit {res.returncode}")}
    return out


# ---------------------------------------------------------------- runs

def runs_script(folder: str) -> str:
    f = shell_path(folder)
    return "\n".join([
        f"F={f}",
        '[ -d "$F/.git" ] || exit 0',
        f'if git -C "$F" fetch -q origin {run_files.BRANCH} 2>/dev/null </dev/null; then ref=FETCH_HEAD; '
        f'else ref=origin/{run_files.BRANCH}; fi',
        f'for p in $(git -C "$F" ls-tree -r --name-only "$ref" {run_files.RUNS}/ 2>/dev/null | '
        "grep '/run.json$'); do",
        '  echo "@@RUN"; git -C "$F" show "$ref:$p"; echo',
        "done",
    ]) + "\n"


def runs(ssh: Any, folder: str) -> list[dict]:
    """The run.json of each run of the project in folder (as GitHub has them), newest first."""
    res = ssh.run(runs_script(folder), timeout=60)
    found = []
    for chunk in res.stdout.split("@@RUN")[1:]:
        try:
            data = json.loads(chunk)
        except ValueError as e:
            applog.note(f"multirun: a run.json in {folder} isn't JSON ({e}): it isn't listed")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("id"), str):
            continue
        if not run_files.RUN_ID.fullmatch(data["id"]):  # it would go into shell lines on every cluster of the run
            applog.note(f"multirun: a run.json in {folder} has an id that isn't a run's ({data['id'][:80]!r}): "
                        "it isn't listed")
            continue
        found.append(data)
    return sorted(found, key=lambda r: -int(r.get("created") or 0))
