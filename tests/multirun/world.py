"""A run on several clusters with nothing real: a bare git repo stands in for GitHub, and each "cluster" is a home
folder with its own clone of the project, its sync clone, and fake Slurm commands (squeue, sbatch, scancel, sacct,
scrontab) and a fake `claude` on its PATH that keep what they were asked in the cluster's fake/ folder."""

import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.multirun import run_files
from hpc_hub.multirun.plan import make_plan
from tests.helpers import GNU_PATH

RUN = "r3fa91c"
GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.edu", "-c", "init.defaultBranch=main"]

FAKES = {
    "squeue": """[ -f "$FAKE/squeue-fails" ] && { echo "squeue: error: slurm_load_jobs" >&2; exit 1; }
cat "$FAKE/squeue.txt" 2>/dev/null; exit 0""",
    "sbatch": """echo "$*" >> "$FAKE/sbatch.log"
if [ -f "$FAKE/sbatch-fails" ]; then cat "$FAKE/sbatch-fails" >&2; exit 1; fi
n=$(cat "$FAKE/squeue.txt" 2>/dev/null | wc -l)
if [ -f "$FAKE/sbatch-max" ] && [ "$n" -ge "$(cat "$FAKE/sbatch-max")" ]; then
  echo "sbatch: error: QOSMaxSubmitJobPerUserLimit" >&2; exit 1
fi
n=$(cat "$FAKE/next-id" 2>/dev/null || echo 500); echo $((n + 1)) > "$FAKE/next-id"
name=""; for a in "$@"; do case "$a" in --job-name=*) name=${a#--job-name=} ;; esac; done
echo "$n|$name|PENDING" >> "$FAKE/squeue.txt"; echo "$n|$name" >> "$FAKE/taken.txt"
echo "$n" """,
    "scancel": """echo "$*" >> "$FAKE/scancel.log"
for a in "$@"; do case "$a" in -*) ;; *) grep -v "^$a|" "$FAKE/squeue.txt" > "$FAKE/q.new"; mv "$FAKE/q.new" \
"$FAKE/squeue.txt" ;; esac; done""",
    # with -j: how that job ended (sacct/<id>); by name: every job sbatch took, waiting unless sacct/<id> says how it
    # ended; else the jobs since -S (usage.txt), as the SU count asks
    "sacct": """echo "$*" >> "$FAKE/sacct.log"
[ -f "$FAKE/sacct-fails" ] && { echo "sacct: error: slurmdbd not responding" >&2; exit 1; }
case "$*" in *JobIDRaw,JobName,State*) [ -f "$FAKE/taken.txt" ] || exit 0
  while IFS='|' read -r i n; do st=PENDING; [ ! -f "$FAKE/sacct/$i" ] || read -r st < "$FAKE/sacct/$i"; echo "$i|$n|$st"
  done < "$FAKE/taken.txt"; exit 0 ;; esac
id=""; while [ $# -gt 0 ]; do [ "$1" = -j ] && id=$2; shift; done
if [ -n "$id" ]; then cat "$FAKE/sacct/$id" 2>/dev/null; else cat "$FAKE/usage.txt" 2>/dev/null; fi; exit 0""",
    "sacctmgr": """cat "$FAKE/qos.txt" 2>/dev/null; exit 0""",
    "scrontab": """if [ -f "$FAKE/scrontab-off" ]; then
  echo "scrontab: error: scrontab is disabled on this cluster" >&2; exit 1
fi
case "${1:-}" in
  -l) [ -f "$FAKE/scrontab.txt" ] || { echo "no crontab for $USER" >&2; exit 1; }; cat "$FAKE/scrontab.txt" ;;
  -r) rm -f "$FAKE/scrontab.txt" ;;
  -|"") cat > "$FAKE/scrontab.txt" ;;
  *) cp "$1" "$FAKE/scrontab.txt" ;;
esac""",
    # GitHub's gh, signed in as jdoe; its repos are bare repos under $GITHUB
    "gh": """echo "$*" >> "$FAKE/gh.log"
case "${1:-} ${2:-}" in
  "api user") if [ -f "$FAKE/gh-signed-out" ]; then echo "To get started with GitHub CLI, run gh auth login" >&2; exit 4
              fi; echo jdoe ;;
  "auth setup-git") ;;
  "repo view") if [ -f "$FAKE/gh-public" ]; then echo false; else echo true; fi ;;
  "repo create") d="$GITHUB/$3.git"; mkdir -p "$(dirname "$d")" && git init -q --bare "$d" &&
                 git remote add origin "$d" && git push -q -u origin HEAD && echo "https://github.com/$3" ;;
  "pr create") [ -f "$FAKE/gh-pr-fails" ] && { echo "pull request create failed" >&2; exit 1; }
               echo "https://github.com/jdoe/genes/pull/7" ;;
  "pr view") cat "$FAKE/pr-state" 2>/dev/null || echo OPEN ;;
  *) echo "gh: unknown command $*" >&2; exit 1 ;;
esac""",
    # keeps each prompt, its arguments and folder; writes the note and a fix the test asked for
    "claude": """mkdir -p "$FAKE/prompts"; n=$(ls "$FAKE/prompts" | grep -c '\\.md$'); n=$((n + 1))
for a in "$@"; do last=$a; done
printf '%s' "$last" > "$FAKE/prompts/$n.md"; printf '%s\\n' "$@" > "$FAKE/prompts/$n.args"; pwd > "$FAKE/prompts/$n.cwd"
echo "$OUT" > "$FAKE/prompts/$n.out"
[ -f "$FAKE/agent-note" ] && cp "$FAKE/agent-note" "$OUT/note.md"
job=$(sed -n 's/.*Job \\([^ ]*\\) failed on .*/\\1/p' "$FAKE/prompts/$n.md" | head -n 1)
[ -f "$FAKE/agent-opts" ] && [ -n "$job" ] && cp "$FAKE/agent-opts" "$OUT/opts/$job"
[ -d "$FAKE/agent-opts-of" ] && cp "$FAKE/agent-opts-of"/* "$OUT/opts/"
[ -f "$FAKE/agent-script" ] && sh "$FAKE/agent-script"
if [ -f "$FAKE/agent-fixes" ]; then echo "fixed $n" >> fix.txt; fi
exit "$(cat "$FAKE/agent-exit" 2>/dev/null || echo 0)" """,
}


# the real ones of this machine never run in a test: only the fakes above
HIDDEN = {"gh", "claude", "codex", "agy", "cursor-agent", "sbatch", "squeue", "scancel", "sacct", "sacctmgr",
          "scrontab", "scontrol", "salloc", "srun", "sinfo"}


_SYSBIN: list[Path] = []


def system_path(tmp: Path | None = None) -> str:
    """PATH of the stand-in cluster's own tools: the system's, without any real gh, agent or Slurm command. One
    folder of links for the whole test run (thousands of them: one a test ran /tmp out of inodes)."""
    if not _SYSBIN:
        d = Path(tempfile.mkdtemp(prefix="hpchub-sysbin-"))
        atexit.register(shutil.rmtree, d, True)
        for src in ("/usr/bin", "/bin"):
            if Path(src).is_dir():
                for f in Path(src).iterdir():
                    if f.name not in HIDDEN and not (d / f.name).exists():
                        (d / f.name).symlink_to(f)
        _SYSBIN.append(d)
    return ":".join([*GNU_PATH, str(_SYSBIN[0])])


def make_fakes(fake: Path) -> None:
    fb = fake / "bin"
    fb.mkdir(parents=True)
    (fake / "sacct").mkdir()
    for name, body in FAKES.items():
        (fb / name).write_text("#!/bin/sh\n" + body + "\n")
        (fb / name).chmod(0o755)


def git(*args, cwd=None, check=True) -> str:
    return subprocess.run([*GIT, *args], cwd=cwd, check=check, capture_output=True, text=True,
                          env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}).stdout


def jobs(n: int) -> list[dict]:
    return [{"name": f"g{i:02d}", "script": "run.slurm", "args": f"--gene {i}", "mem": "64G", "cores": 8,
             "time": "12:00:00"} for i in range(n)]


class World:
    """The run's agent is on the first cluster; the others have none. private: the repo is, so it has reports/."""

    def __init__(self, tmp: Path, clusters=("wulver", "expanse", "bouchet"), n_jobs=3, private=True,
                 extra: dict | None = None, **run_extra):
        """extra: more fields of a cluster in run.json, by its id ({"bouchet": {"su_cap": 100}})."""
        self.tmp = tmp
        self.hub = tmp / "hub.git"
        git("init", "-q", "--bare", str(self.hub))
        self.run = {"id": RUN, "project": "genes", "created": 1790000000,
                    "clusters": [{"id": c, "name": c.capitalize(), "rank": i,
                                  "agent": "claude" if i == 1 else "", "folder": "~/genes", **(extra or {}).get(c, {})}
                                 for i, c in enumerate(clusters, 1)],
                    "jobs": jobs(n_jobs), **run_extra}
        self.plan = make_plan(self.run["jobs"], self.run["clusters"], {})
        seed = tmp / "seed"  # your project on main; the run's files on their own branch
        git("clone", "-q", str(self.hub), str(seed))
        (seed / "run.slurm").write_text('echo "gene $2"\n')
        git("add", "-A", cwd=seed)
        git("commit", "-qm", "project", cwd=seed)
        git("push", "-q", "origin", "HEAD:main", cwd=seed)
        git("--git-dir", str(self.hub), "symbolic-ref", "HEAD", "refs/heads/main")
        git("checkout", "-q", "--orphan", run_files.BRANCH, cwd=seed)
        git("rm", "-rfq", ".", cwd=seed)
        for name, content in run_files.repo_files(self.run, self.plan).items():
            (seed / name).parent.mkdir(parents=True, exist_ok=True)
            (seed / name).write_text(content)
        if private:
            (seed / ".hpchub" / "runs" / RUN / "reports").mkdir()
            (seed / ".hpchub" / "runs" / RUN / "reports" / "README.md").write_text("reports\n")
        git("add", "-A", cwd=seed)
        git("commit", "-qm", "run files", cwd=seed)
        git("push", "-q", "-u", "origin", run_files.BRANCH, cwd=seed)
        for c in clusters:
            self.add_cluster(c)

    def home(self, c: str) -> Path:
        return self.tmp / c / "home"

    def fake(self, c: str) -> Path:
        return self.tmp / c / "fake"

    def base(self, c: str) -> Path:
        return self.home(c) / ".hpc-hub" / "runs" / RUN

    def sync(self, c: str) -> Path:
        return self.base(c) / "sync"

    def runs(self, c: str) -> Path:
        """The run's folder in the cluster's sync clone."""
        return self.sync(c) / ".hpchub" / "runs" / RUN

    def bin(self, c: str, name: str) -> str:
        return str(self.runs(c) / "bin" / name)

    def add_cluster(self, c: str) -> None:
        agent = next(x["agent"] for x in self.run["clusters"] if x["id"] == c)
        git("clone", "-q", str(self.hub), str(self.home(c) / "genes"))
        git("clone", "-q", "--single-branch", "-b", run_files.BRANCH, str(self.hub), str(self.sync(c)))
        # GitHub reads none of your settings; a remote that is a folder does, and runs the hooks they name
        for clone in (self.home(c) / "genes", self.sync(c)):
            git("config", "remote.origin.receivepack", "env GIT_CONFIG_GLOBAL=/dev/null git-receive-pack", cwd=clone)
        make_fakes(self.fake(c))
        files = run_files.cluster_files(self.run, self.plan, c, ComputeProfile(account="ab12", partition="general"),
                                        AgentSettings(command="claude"), "scrontab" if agent else "none")
        for name, content in files.items():
            (self.base(c) / name).write_text(content)

    def env(self, c: str, **extra) -> dict:
        return {"PATH": f"{self.fake(c) / 'bin'}:{system_path(self.tmp)}", "HOME": str(self.home(c)), "USER": "jdoe",
                "FAKE": str(self.fake(c)), "GIT_CONFIG_NOSYSTEM": "1", "HPCHUB_PAUSE": "0.2", "LANG": "C",
                "HPCHUB_CLAIM_WAIT": "30", "HPCHUB_END_WAIT": "2", **{k: str(v) for k, v in extra.items()}}

    def start(self, c: str, script: str, *args, **env) -> subprocess.Popen:
        return subprocess.Popen(["sh", self.bin(c, script), *args], env=self.env(c, **env), text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def sh(self, c: str, script: str, *args, **env) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", self.bin(c, script), *args], env=self.env(c, **env), text=True,
                              capture_output=True, timeout=120)

    def claim(self, c: str, job: str, now: int, **env) -> subprocess.CompletedProcess:
        rank = next(x["rank"] for x in self.run["clusters"] if x["id"] == c)
        return self.sh(c, "claim.sh", RUN, job, c, str(rank), HPCHUB_NOW=now, **env)

    def shared(self, path: str) -> str:
        """A file of the run as GitHub has it ("" when it isn't there)."""
        res = subprocess.run(["git", "--git-dir", str(self.hub), "show",
                              f"{run_files.BRANCH}:.hpchub/runs/{RUN}/{path}"], capture_output=True, text=True)
        return res.stdout if res.returncode == 0 else ""

    def events(self, kind: str = "") -> list[list[str]]:
        rows = [line.split(" ", 4) for line in self.shared("events.log").splitlines() if line.strip()]
        return [r for r in rows if not kind or r[2] == kind]

    def change(self, path: str, text: str, append: bool = True) -> None:
        """Another cluster changed a file of the run on GitHub."""
        seed = self.tmp / "seed"
        git("pull", "-q", "--rebase", cwd=seed)
        f = seed / ".hpchub" / "runs" / RUN / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text((f.read_text() if append and f.exists() else "") + text)
        git("add", "-A", cwd=seed)
        git("commit", "-qm", f"change {path}", cwd=seed)
        git("push", "-q", cwd=seed)

    def job(self, c: str, job: str, slurm_id: str, now: int = 1000, **env) -> subprocess.CompletedProcess:
        """Slurm starts the copy of job on c: job.sh runs, its output in the file Slurm would write."""
        (self.base(c) / "logs").mkdir(exist_ok=True)
        out = self.base(c) / "logs" / f"{job}-{slurm_id}.out"
        with open(out, "w") as f:
            res = subprocess.run(["sh", str(self.base(c) / "job.sh"), job], stdout=f, stderr=subprocess.STDOUT,
                                 env=self.env(c, SLURM_JOB_ID=slurm_id, SLURMD_NODENAME="n0042", HPCHUB_NOW=now, **env),
                                 timeout=120)
        return subprocess.CompletedProcess(res.args, res.returncode, out.read_text(), "")

    def project(self, c: str) -> Path:
        return self.home(c) / "genes"

    def push_project(self, text: str) -> None:
        """You changed run.slurm and pushed it."""
        you = self.tmp / "you"
        if not you.exists():
            git("clone", "-q", str(self.hub), str(you))
        git("pull", "-q", cwd=you)
        (you / "run.slurm").write_text(text)
        git("commit", "-q", "--allow-empty", "-am", "change", cwd=you)
        git("push", "-q", cwd=you)

    # the fake Slurm of one cluster
    def queue(self, c: str, *rows: str) -> None:
        (self.fake(c) / "squeue.txt").write_text("".join(r + "\n" for r in rows))

    def ended(self, c: str, slurm_id: str, state: str) -> None:
        (self.fake(c) / "sacct" / slurm_id).write_text(state + "\n")

    def mine(self, c: str, job: str, slurm_id: str) -> None:
        """This cluster sent job as slurm_id (what submit.sh notes)."""
        for d in ("ids", "sent"):
            (self.base(c) / d).mkdir(exist_ok=True)
            (self.base(c) / d / job).write_text(slurm_id + "\n")

    def log(self, c: str, name: str) -> str:
        p = self.fake(c) / name
        return p.read_text() if p.exists() else ""

    def prompts(self, c: str) -> list[str]:
        d = self.fake(c) / "prompts"
        return [(d / f"{i}.md").read_text() for i in range(1, len(list(d.glob("*.md"))) + 1)] if d.exists() else []
