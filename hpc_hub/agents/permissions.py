"""What Claude may run without asking: the Bash allow list in ~/.claude/settings.json, the guard hook (rm
goes to trash, some commands always ask) and the trash command."""

import base64
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from ..core import applog
from ..core.ssh import SshMaster, feed
from ..core.sums import SUM, TOOLS
from ..core.text import t
from . import shipped

FILES = Path(__file__).parent / "guard_files"
SETTINGS = ".claude/settings.json"
GUARD = ".claude/hooks/guard.py"
GUARD_CONF = ".claude/hooks/guard.json"
TRASH = ".local/bin/trash"
CLAUDE_MD = ".claude/CLAUDE.md"
TRASH_NOTE = ("# Deleting files\nNever use rm. Use `trash <paths>` (same flags as rm); it keeps files for 7 days "
              "in a .trash folder. `trash --list` shows them.\n")

# the groups of commands, by id; their title and note: backend.agents.permissions.group.<id> in the words file
GROUPS = [
    ("read", """grep rg head tail cat less ls cd pwd echo printf sed
        awk cut sort uniq wc nl tr diff cmp comm paste column tac find which type file stat du df realpath readlink
        basename dirname date seq sleep true test env printenv export source hostname nproc lscpu free ps pgrep
        ulimit md5sum sha256sum strings ldd od xxd jq tree zcat"""),
    ("files", "mkdir cp mv ln touch tee chmod rmdir zip unzip tar gzip gunzip xargs timeout"),
    ("code", "python3 python bash sh make cmake gcc g++ nvcc gdb perf"),
    ("latex", "pdflatex latexmk bibtex biber pdftotext pdfinfo pdftoppm"),
    ("jobs", "squeue sacct sinfo sacctmgr sreport sstat seff sshare sprio scontrol sbatch srun module ml quota "
             "hpchub-size"),
    ("git", "git gh"),
    ("network", "ssh scp rsync curl wget"),
    ("processes", "kill pkill codex claude"),
]
GROUPS = [(gid, cmds.split()) for gid, cmds in GROUPS]
NOTED = {"read", "files", "code", "jobs", "git", "network"}  # the groups with a note under their title
KNOWN = {c for _, cmds in GROUPS for c in cmds}
ASKS = ["scancel", "force_push", "discard"]
ASK_WORDS = {"scancel": "scancel", "force_push": "forcePush", "discard": "discard"}  # backend.agents.permissions.ask.*


def group_json(id: str, commands: list[str]) -> dict:
    """A group as the app shows it: its id (what the app compares), its title and note in words."""
    key = f"backend.agents.permissions.group.{id}"
    return {"id": id, "title": t(f"{key}.title"), "note": t(f"{key}.note") if id in NOTED else "",
            "commands": commands}


def ask_label(key: str) -> str:
    return t(f"backend.agents.permissions.ask.{ASK_WORDS[key]}")
COMMANDS = {"scancel": "scancel", "force_push": "git push --force", "discard": "git reset --hard, git clean -f"}
RULE = re.compile(r"^Bash\(([^:() ]+):\*\)$")


@dataclass
class Permissions:
    allowed: set[str] = field(default_factory=set)  # program names
    trash: bool = True  # rm is blocked, trash is used instead
    ask: set[str] = field(default_factory=lambda: set(ASKS))
    accept_edits: bool = True  # Claude edits files without asking
    settings: dict = field(default_factory=dict)  # the whole settings.json, kept as is apart from our keys
    guard: dict = field(default_factory=dict)  # guard.json as read: a key we don't know stays
    noted: bool = False  # trash was on before: CLAUDE.md was told then (and a note taken out stays out)
    unread: bool = False  # settings.json holds something, but no JSON object: a copy is kept
    migrated: bool = False  # the old suggestion, saved as it came, read as the new one (saving writes it)
    # settings.json's sha256 when read ("" when there was none, "?" when it can't be told): save(expect=) checks it
    read_as: str = ""

    @property
    def custom(self) -> list[str]:
        return sorted(self.allowed - KNOWN)


# What the page suggests, ticked on a cluster never set up. Headless runs (schedules, Ask all,
# code asks) use the list with nobody watching, so it holds only programs that look at things or make a folder:
# nothing that runs other code (shells, interpreters, compilers, make, xargs, timeout, find -exec, sed's e, awk's
# system(), rg --pre, sort --compress-program, tar's --to-command, module files, sbatch/srun scripts, git hooks and
# aliases), nothing that reaches another machine (curl, wget, ssh, scp, rsync, git push, gh), nothing that writes
# a file it is told to (cp, mv, ln, tee, chmod, xxd -r, tree -o, uniq's output file, file -C, sacctmgr dump), and
# nothing that changes jobs (scontrol update/hold/requeue). tests/agents/test_suggested_commands.py holds what each
# one can write. Each group still lists them all: tick what you want. The app's own commands are in: hpchub-size,
# Slurm's commands that only show things, and trash (with the trash switch).
SUGGESTED = set("""grep head tail cat ls cd pwd echo printf cut wc nl tr diff cmp comm paste column tac which
    type stat du df realpath readlink basename dirname date seq sleep true test hostname nproc lscpu free ps
    pgrep md5sum sha256sum strings od jq zcat mkdir touch squeue sacct sinfo sreport sstat seff sshare sprio quota
    hpchub-size""".split())
# What HPC Hub suggested before (every group, all ticked). A list saved with all of it was the old suggestion taken
# as it came, so it is narrowed to SUGGESTED once (parse, migrate), the person's own extra commands kept.
OLD_DEFAULT = set("""grep rg head tail cat less ls cd pwd echo printf sed awk cut sort uniq wc nl tr diff cmp comm
    paste column tac find which type file stat du df realpath readlink basename dirname date seq sleep true test env
    printenv export source hostname nproc lscpu free ps pgrep ulimit md5sum sha256sum strings ldd od xxd jq tree
    zcat mkdir cp mv ln touch tee chmod rmdir zip unzip tar gzip gunzip xargs timeout python3 python bash sh make
    cmake gcc g++ nvcc gdb perf pdflatex latexmk bibtex biber pdftotext pdfinfo pdftoppm squeue sacct sinfo sacctmgr
    sreport sstat seff sshare sprio scontrol sbatch srun module ml quota hpchub-size git gh ssh scp rsync curl wget
    kill pkill codex claude""".split())
# Every list an older HPC Hub suggested, newest first: v0.2.7 to v0.2.10 (OLD_DEFAULT), and v0.1.0 to v0.2.6
# (the same without hpchub-size). tests/agents/test_permission_defaults.py checks them against the release tags.
PAST_DEFAULTS = (OLD_DEFAULT, OLD_DEFAULT - {"hpchub-size"})
DEFAULTS = 2  # guard.json's "defaults": the suggestion a list was saved under (none: an older HPC Hub's)


def defaults() -> set[str]:
    return set(SUGGESTED)


def _rules(perm: dict, key: str) -> list[str]:
    """A rule list as Claude reads it: one rule written as a string is that rule; anything else that isn't a list of
    strings holds no rules (a hand edit or another tool: the page still opens, and saving keeps the strings)."""
    value = perm.get(key)
    if isinstance(value, str):
        value = [value]
    return [r for r in value if isinstance(r, str)] if isinstance(value, list) else []


def _asks(value) -> set[str]:
    """guard.json's ask list: one ask written as a string is that ask (not its letters); only the asks we know."""
    if isinstance(value, str):
        value = [value]
    return {a for a in value if isinstance(a, str) and a in ASKS} if isinstance(value, list) else set()


def parse(settings_text: str, guard_text: str) -> Permissions:
    try:
        settings = json.loads(settings_text) if settings_text.strip() else {}
    except ValueError as e:  # a hand edit gone wrong: saving replaces it (settings.json.bak keeps it)
        applog.note(f"Permissions: ~/{SETTINGS} on the cluster isn't valid JSON ({e}): it is read as empty")
        settings = {}
    if not isinstance(settings, dict):  # 2026-12-06: valid JSON but no object failed the Permissions page
        applog.note(f"Permissions: ~/{SETTINGS} on the cluster isn't a JSON object: it is read as empty")
        settings = {}
    unread = bool(settings_text.strip()) and not settings and settings_text.strip() != "{}"
    perm = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
    allowed = {m.group(1) for r in _rules(perm, "allow") if (m := RULE.fullmatch(r))}
    try:
        guard = json.loads(guard_text) if guard_text.strip() else None
    except ValueError as e:
        applog.note(f"Permissions: ~/{GUARD_CONF} on the cluster isn't valid JSON ({e}): its defaults are used")
        guard = None
    if guard is not None and not isinstance(guard, dict):
        applog.note(f"Permissions: ~/{GUARD_CONF} on the cluster isn't a JSON object: its defaults are used")
        guard = None
    has_hook = GUARD in json.dumps(settings.get("hooks", {}))
    if not has_hook:  # never set up by HPC Hub: start from the suggested list
        return Permissions(allowed=allowed or defaults(), accept_edits=True, settings=settings, unread=unread)
    migrated = False
    old = next((d for d in PAST_DEFAULTS if d <= allowed), None)
    if not (guard and guard.get("defaults") == DEFAULTS) and old is not None:
        allowed, migrated = (allowed - old) | defaults(), True
    trash = guard.get("trash", True) is not False if guard else True
    return Permissions(allowed=allowed, trash=trash, noted=trash, guard=guard or {},
                       ask=_asks(guard.get("ask", [])) if guard else set(ASKS),
                       accept_edits=perm.get("defaultMode") == "acceptEdits", settings=settings, migrated=migrated)


def apply(p: Permissions) -> dict:
    """settings.json with our choices; rules and keys we don't manage are kept."""
    s = json.loads(json.dumps(p.settings))
    if not isinstance(s.get("permissions"), dict):  # a shape Claude doesn't write: ours replaces it (.bak keeps it)
        s["permissions"] = {}
    perm = s["permissions"]
    ours = lambda r: bool(RULE.fullmatch(r))  # noqa: E731
    allowed = set(p.allowed) | ({"trash"} if p.trash else set())
    perm["allow"] = [r for r in _rules(perm, "allow") if not ours(r)] + [f"Bash({c}:*)" for c in sorted(allowed)]
    deny = [r for r in _rules(perm, "deny") if r != "Bash(rm:*)"]
    perm["deny"] = deny + (["Bash(rm:*)"] if p.trash else [])
    managed_ask = {"Bash(scancel:*)", "Bash(git push --force:*)", "Bash(git push -f:*)"}
    ask = [r for r in _rules(perm, "ask") if r not in managed_ask]
    if "scancel" in p.ask:
        ask.append("Bash(scancel:*)")
    if "force_push" in p.ask:
        ask += ["Bash(git push --force:*)", "Bash(git push -f:*)"]
    perm["ask"] = ask
    if p.accept_edits:
        perm["defaultMode"] = "acceptEdits"
    elif perm.get("defaultMode") == "acceptEdits":
        del perm["defaultMode"]
    if not isinstance(s.get("hooks"), dict):
        s["hooks"] = {}
    if not isinstance(s["hooks"].get("PreToolUse"), list):
        s["hooks"]["PreToolUse"] = []
    pre = s["hooks"]["PreToolUse"]
    at, there = f"~/{GUARD}", False  # ours is renewed where it is; another hook in the same entry, and a timeout, stay
    for e in pre:
        for h in e["hooks"] if isinstance(e, dict) and isinstance(e.get("hooks"), list) else []:
            if isinstance(h, dict) and str(h.get("command")).split() in (["python3", at], ["python3", "-I", at]):
                h.update(type="command", command=f"python3 -I ~/{GUARD}")
                there = there or e.get("matcher", "") in ("", "*") or "Bash" in str(e["matcher"]).split("|")
    if not there:
        pre.append({"matcher": "Bash", "hooks": [{"type": "command", "command": f"python3 -I ~/{GUARD}"}]})
    return s


SET_KEY = """import json, os, sys
p = os.path.realpath(os.path.expanduser("~/.claude/settings.json"))  # a link (dotfiles) stays one
try:
    s = json.load(open(p)) if os.path.exists(p) and os.path.getsize(p) else {}
except ValueError:
    s = None
if not isinstance(s, dict):
    sys.exit("~/.claude/settings.json isn't valid JSON, so nothing was changed in it. Fix it first")
s[sys.argv[1]] = json.loads(sys.argv[2])
os.makedirs(os.path.dirname(p), exist_ok=True)
with open(os.open(p + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    json.dump(s, f, indent=2)  # 0600: it can hold API keys, and login nodes are shared
os.replace(p + ".new", p)
"""


def set_key_command(key: str, value) -> str:
    """Set one top-level key in Claude's settings.json, keeping the rest. One save at a time, as save_command."""
    return "umask 077 && mkdir -p ~/.claude && " + locked(
        f"python3 -I -c {shlex.quote(SET_KEY)} {shlex.quote(key)} {shlex.quote(json.dumps(value))}")


def set_key(ssh: SshMaster, key: str, value) -> None:
    res = ssh.run(set_key_command(key, value))
    if res.returncode != 0:
        raise OSError(res.stderr.strip() or t("backend.agents.couldNotSet", setting=key))


def set_remote(ssh: SshMaster, startup_key: str, on: bool) -> None:
    """Remote control on or off for real. The startup key only covers new chats: a resumed chat reconnects to the
    remote session it had, unless disableRemoteControl is set (Claude Code's switch for everywhere)."""
    set_key(ssh, startup_key, on)
    set_key(ssh, "disableRemoteControl", not on)


def read(ssh: SshMaster) -> Permissions:
    res = ssh.run(f"cat ~/{SETTINGS} 2>/dev/null; echo; echo @@HPCHUB@@; cat ~/{GUARD_CONF} 2>/dev/null; echo; "
                  f"echo @@HPCHUB@@; {SUM}{HASH}; true")
    if res.returncode != 0:
        raise OSError(res.stderr.strip() or t("backend.agents.settingsUnread"))
    settings_text, _, rest = res.stdout.partition("@@HPCHUB@@")
    guard_text, _, digest = rest.partition("@@HPCHUB@@")
    p = parse(settings_text, guard_text)
    p.read_as = digest.strip()[:64]
    return p


def _file(name: str) -> str:
    return (FILES / name).read_text(encoding="utf-8")


# Shell, after SUM: settings.json's sha256, nothing when there is no settings.json, ? when it can't be told (nothing to
# make the sum with, or the file can't be read)
HASH = (f"if [ -e ~/{SETTINGS} ]; then hpchub_h=$({{ hpchub_sum < ~/{SETTINGS}; }} 2>/dev/null); "
        "echo \"${hpchub_h:-?}\"; fi")
LOCK = ".claude/.hpchub-settings.lock"  # one save at a time: HPC Hub's and remote-lock's (it flocks it too)
CHANGED = 3  # save's exit code when settings.json changed since it was read


def locked(line: str, lock: str = LOCK, shell: str = "sh") -> str:
    """The shell line run while no one else holds the lock (a file under $HOME, its folder there): settings.json's by
    default. Its exit code is the line's; stdin is its own."""
    body = '"$hpchub_line"'  # the line once: Windows starts no program with more than 32,767 characters
    return (f"if hpchub_line={shlex.quote(line)}; command -v flock >/dev/null 2>&1; then "
            f"flock -w 30 ~/{lock} {shell} -c {body}; else "
            f"i=0; until mkdir ~/{lock}.d 2>/dev/null; do i=$((i + 1)); "
            f"if [ \"$i\" -ge 30 ]; then rmdir ~/{lock}.d 2>/dev/null; i=0; fi; sleep 1; done; "
            f"{shell} -c {body}; r=$?; rmdir ~/{lock}.d; (exit \"$r\"); fi")


SENT = ("settings", "guard", "conf", "trash", "note")  # save_input's lines, and save_command's variables for them
WHOLE = "@@WHOLE"  # its last line: without it something was cut off, and nothing is written


def save_input(p: Permissions) -> str:
    """What save_command reads on stdin: settings.json, the hook, its settings, the trash command and the note for
    CLAUDE.md, one base64 line each. settings.json can hold API keys, and a command line shows in ps on the shared
    login node; the others are too long for one (Windows starts no program with more than 32,767 characters)."""
    guard = {**p.guard, "trash": p.trash, "ask": sorted(p.ask), "defaults": DEFAULTS}
    texts = {"settings": json.dumps(apply(p), indent=2) + "\n", "guard": _file("guard.py"),
             "conf": json.dumps(guard) + "\n", "trash": _file("trash"), "note": TRASH_NOTE}
    return "\n".join([base64.b64encode(texts[x].encode()).decode() for x in SENT] + [WHOLE]) + "\n"


def save_command(p: Permissions, expect: str | None = None) -> str:
    """Writes the files that come on stdin (save_input), all of them or, when something was cut off, none. One save at
    a time (flock, else a lock folder); expect: only when settings.json is still what was read (its sha256, "" for
    none, "?" for one that couldn't be told), so a change made meanwhile is never lost."""
    same = (f'{{ {SUM}now=$({HASH}); was={shlex.quote(expect)}; [ "$now" != "?" ] && [ "$was" != "?" ] || {{ '
            f'echo "HPC Hub can\'t tell whether settings.json changed meanwhile (it can\'t be read, or there is no '
            f'{TOOLS}), so nothing was saved" >&2; exit {CHANGED}; }}; '
            f'[ "$now" = "$was" ] || {{ echo "settings.json changed meanwhile" >&2; exit {CHANGED}; }}; }}'
            ) if expect is not None else "true"
    steps = [
        "{ " + " && ".join(f"IFS= read -r {x}" for x in (*SENT, "whole")) + f' && [ "$whole" = {WHOLE} ]; }} || exit 1',
        same,
        # .bak is written at every save: one that couldn't be read gets a copy that stays
        f'cp ~/{SETTINGS} ~/{SETTINGS}.unread-"$(date +%F-%H%M%S)"' if p.unread else "true",
        f"{{ cp ~/{SETTINGS} ~/{SETTINGS}.bak 2>/dev/null || true; }}",
        # a link (dotfiles) stays one; only for a link: a Mac's readlink -f fails for a file that isn't there yet
        f'f=~/{SETTINGS} && {{ [ ! -L "$f" ] || f=$(readlink -f "$f"); }} && '
        'echo "$settings" | base64 -d > "$f.new" && mv "$f.new" "$f"',
        shipped.put("guard", mode="+x", var="guard"),
        f'echo "$conf" | base64 -d > ~/{GUARD_CONF}.new && mv ~/{GUARD_CONF}.new ~/{GUARD_CONF}',
        shipped.put("trash", mode="+x", var="trash"),
    ]
    if p.trash and not p.noted:  # tell Claude once, in every project
        steps.append(f"{{ grep -qs 'Use `trash' ~/{CLAUDE_MD} || "
                     f'{{ echo; echo "$note" | base64 -d; }} >> ~/{CLAUDE_MD}; }}')
    return ("umask 077 && mkdir -p ~/.claude/hooks ~/.local/bin && "  # settings.json can hold API keys
            + locked(" && ".join(steps)))


def save(ssh: SshMaster, p: Permissions, expect: str | None = None) -> None:
    res = feed(ssh.node_argv(save_command(p, expect)), save_input(p), timeout=60)
    if res.returncode != 0:
        raise OSError(res.stderr.strip() or t("backend.agents.settingsNotSaved"))


def renew(ssh: SshMaster, p: Permissions) -> list[tuple[str, str]]:
    """HPC Hub's trash command and hook put in place where an older one of its own is, or none though the page set them
    up; also before a chat starts. What is the person's own stays: (which, path) of each (shipped.py)."""
    set_up = GUARD in json.dumps(p.settings.get("hooks", {}))
    steps = [shipped.put("trash", _file("trash"), "+x", missing=set_up)] if p.trash else []
    steps += [shipped.put("guard", _file("guard.py"), "+x")] if set_up else []
    first = f"[ ! -d ~/.claude ] || {{ {locked('umask 077; ' + '; '.join(steps))}; }}" if steps else "true"
    return [x for x in shipped.theirs(ssh, first) if p.trash or x[0] != "trash"]


def migrate(ssh: SshMaster) -> bool:
    """A list an older HPC Hub saved with its whole old suggestion (shells, interpreters, network tools) is saved again
    with the narrow one, once; nothing else in the files changes. True when it was. Run before agents start."""
    p = read(ssh)
    if not p.migrated:
        renew(ssh, p)
        return False
    save(ssh, p, expect=p.read_as)  # changed meanwhile: not saved (OSError); the next start reads it again
    applog.note("Permissions: the old suggested allow list on the cluster was narrowed (no shells, interpreters or "
                "network tools without asking); commands you added are kept")
    return True


def migrate_quietly(ssh: SshMaster) -> None:
    """migrate before Claude starts; a cluster it fails on starts Claude as it is, and the log says why."""
    try:
        migrate(ssh)
    except Exception as e:  # noqa: BLE001 - starting the agent goes on; the log says why
        getattr(ssh, "log", applog.note)(f"Permissions: the old suggested allow list couldn't be narrowed: "
                                         f"{type(e).__name__}: {e}")
