"""Runs on the cluster (python3 3.6+) before Claude starts with nobody watching. Claude is started there without your
settings file (its allow rules are for chats, where you see each command) and without the project's (a cloned project
brings its own), so what must still hold is handed over here.

python3 -I headless.py run [pid]    in the folder the agent works in: makes a private folder (0700) under
                                    ~/.hpc-hub/claude-runs with settings.json and instructions.md, and prints its path.
                                    pid: the shell that runs the agent, and takes the folder away as it ends.
                                    settings.json is yours (hooks, deny and ask rules, sign-in, proxy, model, ...)
                                    without what lets Claude do more, plus the project's deny and ask rules, which only
                                    take away. instructions.md is the text of the CLAUDE.md files Claude would read.
python3 -I headless.py sign-in      prints only the part of your settings that signs Claude in (the paper assistant)

Exit 1 with the reason on stderr when your settings.json is there but can't be read, or has a hook, a rule list or a
sign-in setting Claude doesn't take: Claude leaves out the whole file for one of those and goes on without your deny
rules. What only Claude itself can tell, the run asks it before it starts, without asking the API anything
(ask_all.py): check.json is settings.json with a hook that leaves check.ran, so the file was loaded when that is
there. control.json has that hook alone: when even that leaves nothing, this Claude can't be asked, and safe.json, with
only what is checked here, is used. Files, not arguments: settings can hold API keys, and a login node's process
list is everyone's."""

import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time

RUNS = "~/.hpc-hub/claude-runs"
# A run takes its folder away as it ends. One that was killed can't: the next run does, once the shell that made it is
# gone (on this machine), its Slurm job has ended, or, where neither can be told, after so many days
KEEP_DAYS = 7
GUARD = "~/.claude/hooks/guard.py"
GUARD_COMMAND = "python3 -I " + GUARD
SIGN_IN = ("env", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh", "forceLoginMethod",
           "forceLoginOrgUUID", "proxyAuthHelper", "modelOverrides")
# what lets Claude do more or loads what these runs leave out: the mode and the allow list come on the command line,
# and skills, plugins, MCP servers and your own agents aren't loaded (a skill can bring its own allow rules)
LEFT_OUT = ("agent", "enabledPlugins", "extraKnownMarketplaces", "enableAllProjectMcpServers", "enabledMcpjsonServers",
            "statusLine", "$schema")
WIDENS = ("allow", "defaultMode", "additionalDirectories")
TEXTS = SIGN_IN[1:-1] + ("model",)  # settings that are text
# a hook's type: what it needs
HOOK_TEXTS = {"command": "command", "http": "url", "prompt": "prompt", "agent": "prompt"}
IMPORT = re.compile(r"(?<![\w`@])@((?:\\.|[^\s`,;)\]\"'<>])+)")  # @file in a CLAUDE.md, as Claude reads it
CODE = re.compile(r"^(```|~~~).*?^\1|`[^`\n]*`", re.S | re.M)
DEEPEST = 5  # files that include files
PATH_RULE = re.compile(r"^(\w+)\(/(?!/)(.*)\)$", re.S)  # Read(/x): from the settings file's own folder
FILE_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead", "Glob", "Grep", "LS"}
MOST = 200000  # characters read of one instructions file


class Stop(Exception):
    pass


def config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def load(path):
    """The settings object in the file; {} when there is none. ValueError or OSError when it can't be read."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except (FileNotFoundError, NotADirectoryError):  # quiet: no settings: nothing to keep
        return {}
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("it isn't a JSON object")
    return data


def rules(settings, key, root):
    """The deny or ask rules, as strings. One that starts at its settings file's folder (/x) is written with the
    whole path, as it is read from another file here."""
    perm = settings.get("permissions")
    value = perm.get(key) if isinstance(perm, dict) else None
    value = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    out = []
    for r in value:
        if not isinstance(r, str) or not r.strip():
            continue
        m = PATH_RULE.match(r)
        if m and m.group(1) in FILE_TOOLS:
            r = "%s(/%s/%s)" % (m.group(1), root.rstrip("/"), m.group(2))
        out.append(r)
    return out


def checked(settings):
    """Stop when it holds a shape Claude doesn't take: it would leave out all of it, your deny rules too."""
    def no(what):
        raise Stop("Claude would not load your settings.json (%s), so your deny rules and hooks would not hold" % what)

    perm = settings.get("permissions", {})
    if not isinstance(perm, dict):
        no("permissions isn't an object")
    for key in ("allow", "deny", "ask"):
        if not isinstance(perm.get(key, []), list):
            no("permissions.%s isn't a list" % key)
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        no("hooks isn't an object")
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            no("hooks.%s isn't a list" % event)
        for e in entries:
            if not isinstance(e, dict) or not isinstance(e.get("hooks"), list) \
                    or not isinstance(e.get("matcher", ""), str):
                no("an entry of hooks.%s needs a list of hooks, and a matcher that is text" % event)
            for h in e["hooks"]:
                if not isinstance(h, dict) or not isinstance(h.get("type"), str) \
                        or not isinstance(h.get(HOOK_TEXTS.get(h["type"], "type")), str):
                    no("a hook of hooks.%s has no type, or not what its type needs" % event)
                wait = h.get("timeout", 1)
                if isinstance(wait, bool) or not isinstance(wait, (int, float)):
                    no("a hook's timeout in hooks.%s isn't a number" % event)
    for key in TEXTS:
        if not isinstance(settings.get(key, ""), str):
            no("%s isn't text" % key)
    if not isinstance(settings.get("env", {}), dict):
        no("env isn't an object")
    if not isinstance(settings.get("disableAllHooks", False), bool):
        no("disableAllHooks isn't true or false")


def hooks_of(settings):
    """Your hooks, HPC Hub's own check with python3 -I where an older HPC Hub wrote it without."""
    out = json.loads(json.dumps(settings.get("hooks", {})))
    for entries in out.values():
        for e in entries:
            for h in e["hooks"]:
                if h.get("command") == "python3 " + GUARD:
                    h["command"] = GUARD_COMMAND
    return out


def with_guard(hooks):
    """HPC Hub's own command check too, where the Permissions page put it but your settings don't name it."""
    if "guard.py" not in json.dumps(hooks):
        command = "[ ! -f %s ] || %s" % (GUARD, GUARD_COMMAND)
        hooks = dict(hooks)
        hooks["PreToolUse"] = hooks.get("PreToolUse", []) + [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    return hooks


def sandbox_of(value, root):
    """Your sandbox stays, but it is no reason to run commands without asking; its relative paths are yours."""
    if not isinstance(value, dict):
        return None
    value = dict(value, autoAllowBashIfSandboxed=False)
    files = value.get("filesystem")
    if isinstance(files, dict):
        value["filesystem"] = {
            k: [os.path.normpath(os.path.join(root, x)) if isinstance(x, str) and x[:1] not in ("/", "~") else x
                for x in v] if isinstance(v, list) else v for k, v in files.items()}
    return value


def yours():
    path = os.path.join(config_dir(), "settings.json")
    try:
        mine = load(path)
    except (OSError, ValueError, RecursionError) as e:
        raise Stop("%s can't be read (%s), so your deny rules and hooks would not hold" % (path, e))
    checked(mine)
    return mine


def settings_for(cwd):
    root = config_dir()
    mine = yours()
    out = {k: v for k, v in mine.items() if k not in LEFT_OUT and k not in ("permissions", "hooks", "sandbox")}
    perm = mine.get("permissions")
    kept = {k: v for k, v in perm.items() if k not in WIDENS} if isinstance(perm, dict) else {}
    sources = [(mine, root)]
    for name in ("settings.json", "settings.local.json"):
        path = os.path.join(cwd, ".claude", name)
        try:
            sources.append((load(path), cwd))
        except (OSError, ValueError, RecursionError) as e:
            sys.stderr.write("HPC Hub: %s can't be read (%s): its deny rules are left out\n" % (path, e))
    for key in ("deny", "ask"):
        found = [r for s, folder in sources for r in rules(s, key, folder)]
        kept[key] = sorted(set(found), key=found.index)
    out["permissions"] = kept
    out["hooks"] = with_guard(hooks_of(mine))
    sandbox = sandbox_of(mine.get("sandbox"), root)
    if sandbox is not None:
        out["sandbox"] = sandbox
    return out


def left_out(path, why):
    sys.stderr.write("HPC Hub: %s is not read in this run: %s\n" % (path, why))


def read_text(path, inside, depth=0, seen=None):
    """The file's text ("" when there is none), then that of the files it includes with @, each when it really lies in
    the folder `inside`: a cloned project's CLAUDE.md may be a link to, or name, a private file of yours."""
    seen = set() if seen is None else seen
    real = os.path.realpath(path)
    if not os.path.isfile(path) or real in seen:
        return ""
    seen.add(real)
    if not real.startswith(os.path.realpath(inside).rstrip("/") + "/"):
        left_out(path, "it is a link out of its folder")
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(MOST).strip()
    except OSError as e:
        left_out(path, e.strerror)
        return ""
    more = []
    for name in IMPORT.findall(CODE.sub(" ", text).replace("\0", " ")):
        name = re.sub(r"\\(.)", r"\1", name)
        p = os.path.join(os.path.dirname(real), os.path.expanduser(name))
        if not os.path.isfile(p):
            p = p.rstrip(".:!?")  # the end of a sentence
            if not os.path.isfile(p):
                continue  # an @name that is no file
        if not os.path.realpath(p).startswith(os.path.realpath(inside).rstrip("/") + "/"):
            left_out("@" + name, "%s includes it, and it lies outside %s" % (path, inside))
        elif depth + 1 >= DEEPEST:
            left_out("@" + name, "files include files too deep")
        else:
            more.append((p, read_text(p, inside, depth + 1, seen)))
    return "\n\n".join([text] + ["Contents of %s:\n\n%s" % (p, t) for p, t in more if t])


def rule_files(folder):
    out = []
    for d, dirs, files in os.walk(os.path.join(folder, "rules")):
        dirs.sort()
        out += [os.path.join(d, n) for n in sorted(files) if n.endswith(".md")]
    return out


def instructions(cwd):
    """The CLAUDE.md files Claude would read as it starts: yours, then from the top folder down to this one."""
    home = config_dir()
    found = [(p, home) for p in [os.path.join(home, "CLAUDE.md")] + rule_files(home)]
    folders, d = [], cwd
    while True:
        folders.append(d)
        if os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    for d in reversed(folders):
        dot = os.path.join(d, ".claude")
        if os.path.realpath(dot) == os.path.realpath(home):  # your home: given above
            names = ["CLAUDE.md", "CLAUDE.local.md"]
            found += [(os.path.join(d, n), d) for n in names]
            continue
        found += [(p, d) for p in [os.path.join(d, "CLAUDE.md"), os.path.join(dot, "CLAUDE.md")] + rule_files(dot)
                  + [os.path.join(d, "CLAUDE.local.md")]]
    seen = set()
    parts = [(p, read_text(p, inside, seen=seen)) for p, inside in found]
    parts = ["Contents of %s:\n\n%s" % (p, text) for p, text in parts if text]
    if trash_here():
        parts.append("To delete a file of this folder, run %s <path>: it goes to the trash. No other command may "
                     "delete here." % trash_here())
    if not parts:
        return ""
    return "The user's own instructions, for every project and for this folder. Follow them.\n\n" + "\n\n".join(parts) \
        + "\n"


def trash_here():
    """HPC Hub's trash command by its whole path, when the Permissions page's switch is on and this one keeps to the
    run's folder (HPCHUB_TRASH_ONLY); "" otherwise. ask_all.py allows the same path."""
    path = os.path.expanduser("~/.local/bin/trash")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            ours = "hpc-hub trash 2" in f.read()
        allow = yours().get("permissions", {}).get("allow")
    except (OSError, AttributeError):  # quiet: none installed, or no permissions
        return ""
    on = isinstance(allow, list) and "Bash(trash:*)" in allow
    return path if ours and on and re.match(r"[\w./-]+$", path) else ""


def private(path):
    if not os.path.isdir(path):
        os.makedirs(path, 0o700)
    os.chmod(path, 0o700)


def write(path, text):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(text)


def lines_of(command):
    try:
        res = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                             timeout=20)
    except (OSError, subprocess.SubprocessError):  # quiet: can't be asked here
        return None
    return (res.returncode, res.stdout + res.stderr)


def this_cluster():
    found = re.search(r"^ClusterName\s*=\s*(\S+)", (lines_of(["scontrol", "show", "config"]) or (1, ""))[1], re.M)
    return found.group(1) if found else None


def in_use(folder):
    """Whether the run that made this folder may still be on: Claude reads its settings from it."""
    try:
        with open(os.path.join(folder, "owner.json")) as f:
            owner = json.load(f)
        age = time.time() - os.lstat(folder).st_mtime
    except (OSError, ValueError):  # quiet: being made right now, or gone meanwhile
        try:
            return time.time() - os.lstat(folder).st_mtime < 3600
        except OSError:  # quiet: another run took it away
            return False
    if owner.get("host") == socket.gethostname() and os.path.isdir("/proc/self"):
        if os.path.exists("/proc/%s" % owner.get("pid")):
            return True
        for n in os.listdir("/proc"):  # its Claude may outlive the shell
            try:
                with open("/proc/%s/cmdline" % n, "rb") as f:
                    if n.isdigit() and os.path.basename(folder).encode() in f.read():
                        return True
            except OSError:  # quiet: gone, or someone else's
                continue
        return False
    if owner.get("job") and owner.get("cluster") == this_cluster():  # a home shared by two clusters: only its own knows
        got = lines_of(["squeue", "-h", "-o", "%T", "-j", str(owner["job"])])
        if got and got[0] == 0:
            return bool(got[1].strip())
        if got and "Invalid job id" in got[1]:
            return False
    return age < KEEP_DAYS * 86400


def make(cwd, pid):
    settings, text = settings_for(cwd), instructions(cwd)
    runs = os.path.expanduser(RUNS)
    private(os.path.dirname(runs))
    private(runs)
    for n in os.listdir(runs):
        if not in_use(os.path.join(runs, n)):
            shutil.rmtree(os.path.join(runs, n), ignore_errors=True)
    folder = tempfile.mkdtemp(dir=runs)
    put = lambda name, data: write(os.path.join(folder, name), json.dumps(data))  # noqa: E731
    put("owner.json", {"host": socket.gethostname(), "pid": pid, "job": os.environ.get("SLURM_JOB_ID", ""),
                       "cluster": os.environ.get("SLURM_CLUSTER_NAME", "")})
    put("settings.json", settings)

    def ran(name):  # this folder's path has no quote in it but for a home with one
        return {"hooks": [{"type": "command", "command": "touch " + shlex.quote(os.path.join(folder, name + ".ran"))}]}
    asked = json.loads(json.dumps(settings))  # your own hooks for a session's start and end don't run just for this
    for event in ("SessionStart", "SessionEnd", "Setup"):
        for e in asked["hooks"].get(event, []):
            for h in e["hooks"]:
                if h["type"] != "command":
                    h.clear()
                    h["type"] = "command"
                h["command"] = "true"
    asked["hooks"].setdefault("SessionStart", []).append(ran("check"))
    asked.pop("disableAllHooks", None)
    put("check.json", asked)
    put("control.json", {"hooks": {"SessionStart": [ran("control")]}})
    keep = SIGN_IN + ("model", "disableAllHooks", "hooks", "sandbox")  # Claude ends itself for a bad sandbox
    safe = {k: settings[k] for k in keep if k in settings and k not in ("proxyAuthHelper", "modelOverrides")}
    safe["permissions"] = {k: settings["permissions"][k] for k in ("deny", "ask")}
    safe["hooks"] = {event: [dict(e, hooks=[h for h in e["hooks"] if h["type"] in HOOK_TEXTS]) for e in entries]
                     for event, entries in settings["hooks"].items()}
    put("safe.json", safe)
    if text:
        write(os.path.join(folder, "instructions.md"), text)
    return folder


def main(argv):
    try:
        if argv[1:] == ["sign-in"]:
            mine = load(os.path.join(config_dir(), "settings.json"))  # no tools there, so no rule or hook to miss
            print(json.dumps({k: mine[k] for k in SIGN_IN if k in mine
                              and isinstance(mine[k], dict if k == "env" else str if k in TEXTS else object)}))
        else:
            pid = argv[2] if len(argv) > 2 and argv[2].isdigit() else str(os.getppid())
            print(make(os.path.realpath(os.getcwd()), pid))
    except (Stop, OSError, ValueError, RecursionError) as e:
        sys.stderr.write("HPC Hub did not start the agent: %s.\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
