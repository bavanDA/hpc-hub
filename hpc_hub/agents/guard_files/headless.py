"""Runs on the cluster (python3 3.6+) before Claude starts with nobody watching. Claude is started there without your
settings file (its allow rules are for chats, where you see each command) and without the project's (a cloned project
brings its own), so what must still hold is handed over here.

python3 -I headless.py run          in the folder the agent works in: makes a private folder (0700) under
                                    ~/.hpc-hub/claude-runs with settings.json and instructions.md, and prints its path.
                                    settings.json is yours (hooks, deny and ask rules, sign-in, proxy, model, ...)
                                    without what lets Claude do more, plus the project's deny and ask rules, which only
                                    take away. instructions.md is the text of the CLAUDE.md files Claude would read.
python3 -I headless.py sign-in      prints only the part of your settings that signs Claude in (the paper assistant)

Exit 1 with the reason on stderr when your settings.json is there but can't be read: a run with nobody watching
never goes on without your deny rules. Files, not arguments: settings can hold API keys, and a login node's process
list is everyone's."""

import json
import os
import re
import shutil
import sys
import tempfile
import time

RUNS = "~/.hpc-hub/claude-runs"
KEEP_DAYS = 100  # a run takes its folder away as it ends; one that was killed leaves it (a run may last 99 days)
GUARD = "~/.claude/hooks/guard.py"
GUARD_COMMAND = "python3 -I " + GUARD
SIGN_IN = ("env", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh", "forceLoginMethod",
           "forceLoginOrgUUID", "proxyAuthHelper", "modelOverrides")
# what lets Claude do more or loads what these runs leave out: the mode and the allow list come on the command line,
# and skills, plugins, MCP servers and your own agents aren't loaded (a skill can bring its own allow rules)
LEFT_OUT = ("agent", "enabledPlugins", "extraKnownMarketplaces", "enableAllProjectMcpServers", "enabledMcpjsonServers",
            "statusLine", "$schema")
WIDENS = ("allow", "defaultMode", "additionalDirectories")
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


def hooks_of(settings):
    """Your hooks. An entry Claude can't read makes it drop the whole file, so only well-formed ones go on."""
    hooks = settings.get("hooks")
    out = {}
    for event, entries in (hooks.items() if isinstance(hooks, dict) else ()):
        good = []
        for e in entries if isinstance(entries, list) else []:
            if not isinstance(e, dict) or not isinstance(e.get("hooks"), list):
                continue
            mine = [dict(h) for h in e["hooks"] if isinstance(h, dict) and isinstance(h.get("type"), str)]
            for h in mine:
                if h.get("command") == "python3 " + GUARD:  # as an older HPC Hub wrote it
                    h["command"] = GUARD_COMMAND
            if mine:
                good.append(dict(e, hooks=mine))
        if good:
            out[event] = good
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
        return load(path)
    except (OSError, ValueError, RecursionError) as e:
        raise Stop("%s can't be read (%s), so your deny rules and hooks would not hold" % (path, e))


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


def read_text(path, inside=""):
    """The file's text ("" when there is none). inside: only when it really lies in that folder: a cloned project's
    CLAUDE.md may be a link to a private file of yours."""
    if not os.path.isfile(path):
        return ""
    real = os.path.realpath(path)
    if inside and not real.startswith(os.path.realpath(inside).rstrip("/") + "/"):
        sys.stderr.write("HPC Hub: %s is a link out of its folder: it is left out\n" % path)
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(MOST).strip()
    except OSError as e:
        sys.stderr.write("HPC Hub: %s can't be read (%s): it is left out\n" % (path, e.strerror))
        return ""


def rule_files(folder):
    out = []
    for d, dirs, files in os.walk(os.path.join(folder, "rules")):
        dirs.sort()
        out += [os.path.join(d, n) for n in sorted(files) if n.endswith(".md")]
    return out


def instructions(cwd):
    """The CLAUDE.md files Claude would read as it starts: yours, then from the top folder down to this one."""
    home = config_dir()
    found = [(p, "") for p in [os.path.join(home, "CLAUDE.md")] + rule_files(home)]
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
    parts = [(p, read_text(p, inside)) for p, inside in found]
    parts = ["Contents of %s:\n\n%s" % (p, text) for p, text in parts if text]
    if not parts:
        return ""
    return ("The user's own instructions, for every project and for this folder. Follow them. A file they name with @ "
            "is not included here.\n\n" + "\n\n".join(parts) + "\n")


def private(path):
    if not os.path.isdir(path):
        os.makedirs(path, 0o700)
    os.chmod(path, 0o700)


def write(path, text):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(text)


def make(cwd):
    settings, text = settings_for(cwd), instructions(cwd)
    runs = os.path.expanduser(RUNS)
    private(os.path.dirname(runs))
    private(runs)
    for n in os.listdir(runs):
        old = os.path.join(runs, n)
        try:
            if time.time() - os.lstat(old).st_mtime > KEEP_DAYS * 86400:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:  # quiet: another run took it away meanwhile
            pass
    folder = tempfile.mkdtemp(dir=runs)
    write(os.path.join(folder, "settings.json"), json.dumps(settings))
    if text:
        write(os.path.join(folder, "instructions.md"), text)
    return folder


def main(argv):
    try:
        if argv[1:] == ["sign-in"]:
            mine = yours()
            print(json.dumps({k: mine[k] for k in SIGN_IN if k in mine}))
        else:
            print(make(os.path.realpath(os.getcwd())))
    except (Stop, OSError) as e:
        sys.stderr.write("HPC Hub did not start the agent: %s.\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
