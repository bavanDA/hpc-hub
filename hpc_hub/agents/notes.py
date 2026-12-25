"""What HPC Hub tells the agents it starts.

Claude and Codex get HPC Hub's note (guard_files/hub_note.md: that they run inside HPC Hub, the buttons it has for
what people ask, and hpchub-size) only when HPC Hub starts them, as extra instructions on their command line
(catalog.command for tabs, ask_all.headless for Ask all, schedules, code asks and the backup scan). prepare puts it
on the cluster first, in ~/.hpc-hub/agents. The person's own ~/.claude/CLAUDE.md and ~/.codex/AGENTS.md are theirs
(2026-12-02 owner: agents should know about HPC Hub, without our prompts in their files). An older HPC Hub put a
job-size note in those two files, between two markers: prepare takes out that block, and only that, wherever it
still is.

Antigravity takes no extra instructions at launch, so its job-size note stays in ~/.gemini/GEMINI.md, between the
same markers: a newer HPC Hub replaces its own text there and leaves the rest of the file alone, and a note you
deleted stays deleted (~/.hpc-hub/agent-notes.json remembers where one was added)."""

import base64
import json
import shlex
from pathlib import Path

from ..compute import job_size
from ..core import applog, hub_dir
from ..core.ssh import SshMaster
from ..multirun import install as hpchub

BEGIN, END = "<!-- hpc-hub: job size -->", "<!-- /hpc-hub: job size -->"
FILES = ["~/.gemini/GEMINI.md"]  # the agents that still read the job-size note from their own file
TIDY = ["~/.claude/CLAUDE.md", "~/.codex/AGENTS.md"]  # they get it at launch now: the old block goes
ADDED = "~/.hpc-hub/agent-notes.json"
PAST = "f6daedb162cc5ab1df4b4e154dad4a453b2b6f973f68556d4dbb977739c8ba7d"  # sha256 of the one note shipped so far

HUB_NOTE = Path(__file__).parent / "guard_files" / "hub_note.md"
NOTE = ".hpc-hub/agents/hub-note"  # in the home folder: .md for Claude, .toml (one TOML string) for Codex


def hub_note() -> str:
    return HUB_NOTE.read_text(encoding="utf-8")


JOB_SIZE = """# Slurm job size
Before you submit a job with sbatch, run `hpchub-size` (in ~/.local/bin) with the same words you would give sbatch,
for example `hpchub-size run.sh --plan-only` or `hpchub-size --mem=64G run.sh`. It shows what earlier runs of that
job really used (peak memory, busy cores, time) and suggests --mem, --cpus-per-task and --time.
- Ask for about what the job needs, not the most the queue allows. Memory and cores you ask for are held while the
  job runs, and other people's jobs wait for them.
- A first run with no history: ask for a modest amount (for example 4 cores and 8G) and a short --time (for example
  30 minutes), then run `hpchub-size` again after it ends.
- When the program has its own dry run (for example `--plan-only`), its estimate counts: size the first real run
  from it.
- A job that takes whole nodes (all their cores, or --exclusive) blocks nobody by asking for extra memory. Size jobs
  that share a node with care.
"""

# Runs on the cluster's python3, which may be 3.6. argv: the note in base64, then the files.
WRITE = r"""import base64, hashlib, json, os, sys
note = base64.b64decode(sys.argv[1]).decode()
begin, end = sys.argv[2], sys.argv[3]
added_at = os.path.expanduser(sys.argv[4])
try:
    added = json.load(open(added_at))
except (OSError, ValueError):  # quiet: never written: nothing taken out yet
    added = {}
sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
for name in sys.argv[5:]:
    path = os.path.realpath(os.path.expanduser(name))  # a link (dotfiles) stays one
    if not os.path.isdir(os.path.dirname(path)):
        continue  # that agent was never used here
    try:
        old = open(path).read()
    except OSError:  # quiet: no file yet: the note is the whole of it
        old = ""
    block = begin + "\n" + note + end
    a, b = old.find(begin), old.find(end)
    if a >= 0 and b > a and sha(old[a + len(begin) + 1:b]) not in (sha(note), added.get(name), "@@PAST@@"):
        continue  # you changed the text in it: it stays yours
    if a >= 0 and b > a:
        new = old[:a] + block + old[b + len(end):]
    elif added.get(name):
        continue  # you took it out: it stays out
    else:
        new = old + ("\n" if old and not old.endswith("\n") else "") + ("\n" if old else "") + block + "\n"
    if new != old:
        with open(path + ".hpchub", "w") as f:
            f.write(new)
        os.replace(path + ".hpchub", path)
    added[name] = sha(note)
os.makedirs(os.path.dirname(added_at), exist_ok=True)
json.dump(added, open(added_at, "w"))
""".replace("@@PAST@@", PAST)

# Runs on the cluster's python3 (3.6+). argv: the launch note as Markdown and as a TOML string (base64), its path
# without the ending, the markers, then the files to take HPC Hub's old block out of. Writes only what changed.
LAUNCH = r"""import base64, hashlib, os, stat, sys
md, toml = (base64.b64decode(x).decode() for x in sys.argv[1:3])
note = os.path.join(os.path.expanduser("~"), sys.argv[3])
begin, end = sys.argv[4], sys.argv[5]
def put(path, text):
    try:
        if open(path).read() == text:
            return
    except OSError:  # quiet: no file yet: it is written
        pass
    mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o600
    with open(path + ".hpchub", "w") as f:
        f.write(text)
    os.chmod(path + ".hpchub", mode)
    os.replace(path + ".hpchub", path)
folder = os.path.dirname(note)
if not os.path.isdir(folder):
    os.makedirs(folder, 0o700)
put(note + ".md", md)
put(note + ".toml", toml)
for name in sys.argv[6:]:
    path = os.path.realpath(os.path.expanduser(name))  # a linked file is changed where it lives, the link stays
    try:
        old = open(path).read()
    except OSError:  # quiet: no such file: nothing to take out
        continue
    a = old.find(begin)
    b = old.find(end, a + len(begin)) if a >= 0 else -1
    if a < 0 or b < 0:
        continue  # not HPC Hub's block: nothing to do
    if hashlib.sha256(old[a + len(begin) + 1:b].encode()).hexdigest() != "@@PAST@@":
        continue  # you changed the text in it: it stays yours
    head, tail = old[:a], old[b + len(end):]
    if head.endswith("\n\n"):  # the empty line HPC Hub put before its block
        head = head[:-1]
    if tail.startswith("\n"):  # and the line end after it
        tail = tail[1:]
    put(path, head + tail)
""".replace("@@PAST@@", PAST)


def write_command(note: str = JOB_SIZE) -> str:
    """Puts the note in each agent's instructions file (replacing an older one), for the agents used here."""
    data = base64.b64encode(note.encode()).decode()
    args = [WRITE, data, BEGIN, END, ADDED, *FILES]
    return f"{hub_dir.PRIVATE} && python3 -I -c " + " ".join(shlex.quote(x) for x in args)


def launch_command(note: str | None = None) -> str:
    """Puts the launch note in ~/.hpc-hub/agents (catalog.command gives it to Claude and Codex), and takes HPC Hub's
    old job-size block out of their own instructions files."""
    note = hub_note() if note is None else note
    md, toml = (base64.b64encode(x.encode()).decode() for x in (note, json.dumps(note)))  # JSON's string is TOML's
    args = [LAUNCH, md, toml, NOTE, BEGIN, END, *TIDY]
    return f"{hub_dir.PRIVATE} && python3 -I -c " + " ".join(shlex.quote(x) for x in args)


def prepare(ssh: SshMaster) -> None:
    """Before an agent starts: the launch note, hpchub-size, and hpchub with its skill (multirun/install.py) on the
    cluster, so every chat knows how to reach the other clusters (2026-12-13: asked about Wulver, a chat on Yale
    tried ssh and said it can't), and
    Antigravity's note where it reads it."""
    say = getattr(ssh, "log", applog.note)
    try:
        res = ssh.run(f"{launch_command()}; {job_size.install_line()} && {hpchub.install_line()} && "
                      f"{write_command()}", timeout=60)
    except Exception as e:  # noqa: BLE001 - the agent starts without them, and the log says why
        say(f"Agents: the launch note and hpchub-size couldn't be put on the cluster: {type(e).__name__}: {e}")
        return
    if res.returncode != 0:
        said = res.stderr.strip()
        say(f"Agents: putting the launch note and hpchub-size on the cluster failed (exit code {res.returncode})"
            + (f": {said.splitlines()[-1]}" if said else ""))
