"""Runs on the cluster (python3 3.6+) before Claude starts with nobody watching. Claude is started there without your
settings file (its allow rules are for chats, where you see each command) and without the project's (a cloned project
brings its own), so what must still hold is handed over here.

python3 -I headless.py run [pid] [no-trash]
                                    in the folder the agent works in: makes a private folder (0700) under
                                    ~/.hpc-hub/claude-runs with settings.json and instructions.md, and prints its path.
                                    pid: the shell that runs the agent, and takes the folder away as it ends.
                                    settings.json is yours (hooks, deny and ask rules, sign-in, proxy, model, ...)
                                    without what lets Claude do more, plus the project's deny and ask rules, which only
                                    take away, and home_rules. instructions.md is the text of the
                                    CLAUDE.md files Claude would read.
python3 -I headless.py sign-in      prints only the part of your settings that signs Claude in (the paper assistant)
python3 -I headless.py free [name]  exit 0 when the folder holds nothing that is run later, or says what may run,
                                    without anyone being asked (held); else 1, with the reason for the agent named.
                                    Without a name, for Codex: prints the options that close the temporary folders
                                    to it, when one of your programs is in there
python3 -I headless.py codex <command> [argument ...]
                                    becomes Codex, on the prompt on stdin, in a folder that does hold such things

Exit 1 with the reason on stderr when your settings.json is there but can't be read, or has a hook, a rule list or a
sign-in setting Claude doesn't take: Claude leaves out the whole file for one of those and goes on without your deny
rules. What only Claude itself can tell, the run asks it before it starts, without asking the API anything
(ask_all.py): check.json is settings.json with a hook that leaves check.ran, so the file was loaded when that is
there. control.json has that hook alone: when even that leaves nothing, this Claude can't be asked, and safe.json, with
only what is checked here, is used; where a hook in it can't be judged here, the file unsafe says which, and the run
stops. trash is HPC Hub's own trash command, when its switch is on: the one in ~/.local/bin may be yours.
Files, not arguments: settings can hold API keys, and a login node's process list is everyone's."""

import errno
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
TRASH = ""  # HPC Hub's own trash command, put in by ask_all.py
GUARD = "~/.claude/hooks/guard.py"
GUARD_COMMAND = "python3 -I " + GUARD
# in your home folder: what runs, or says what may run, without anyone being asked
KEPT = (".hpc-hub", ".local/bin", ".claude", ".codex", ".ssh", ".config/autostart", ".config/systemd", ".config/git")
SIGN_IN = ("env", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh", "forceLoginMethod",
           "forceLoginOrgUUID", "proxyAuthHelper", "modelOverrides")
# what lets Claude do more or loads what these runs leave out: the mode and the allow list come on the command line,
# and skills, plugins, MCP servers and your own agents aren't loaded (a skill can bring its own allow rules)
LEFT_OUT = ("agent", "enabledPlugins", "extraKnownMarketplaces", "enableAllProjectMcpServers", "enabledMcpjsonServers",
            "statusLine", "$schema")
WIDENS = ("allow", "defaultMode", "additionalDirectories")
# what of Codex can act outside its sandbox, by your settings: not used where its folder is held
CODEX_OFF = ("apps", "plugins", "remote_plugin", "hooks", "shell_snapshot", "browser_use", "computer_use")
CODEX_PROVIDER = re.compile(r"^[^\S\n]*(model_provider|openai_base_url|chatgpt_base_url|profile)\s*=", re.M)
CODEX_TABLE = re.compile(r"^[^\S\n]*\[", re.M)
# run in that sandbox: each of the first $1 paths can be written, and none of the others
CODEX_LOOK = """n=$1; shift
while [ "$n" -gt 0 ]; do [ -w "$1" ] || exit 4; shift; n=$((n-1)); done
for p; do [ ! -w "$p" ] || { echo "open: $p"; exit 5; }; done; echo closed"""
# Codex opens /tmp and TMPDIR beside a project folder by itself
CODEX_NO_TEMP = " ".join("-c sandbox_workspace_write.exclude_%s=true" % x for x in ("slash_tmp", "tmpdir_env_var"))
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
    if GUARD[2:] not in json.dumps(hooks):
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
    answers = os.environ.get("OUT")  # exported only where the agent is told to write its answer there
    kept["deny"] += home_rules(cwd, answers, out)
    here = os.environ.get("PWD", cwd)
    links = [os.path.realpath(answers)] if answers and os.path.realpath(answers) != os.path.abspath(answers) else []
    links += [here] if here != cwd and os.path.realpath(here) == cwd else []
    if links:  # Claude wants the path behind a link too, and the folder's as you write it (a linked home)
        kept["additionalDirectories"] = links
    sandbox = sandbox_of(mine.get("sandbox"), root)
    if sandbox is not None:
        out["sandbox"] = sandbox
    return out


def names_in(folder):
    try:
        return os.listdir(folder)
    except OSError:  # quiet: not there: nothing in it
        return []


def way(path):
    """What has to stay as it is for this path to lead where it does: each link on the way, by the place where it lies
    itself, and last where it all leads. Who can put another link there chooses what runs."""
    links, at, left = [], "/", path.split("/")
    while left:
        part = left.pop(0)
        if part == "..":
            at = os.path.dirname(at)
        elif part not in ("", "."):
            p = os.path.join(at, part)
            if os.path.islink(p) and len(links) < 40:  # as many as the system follows
                links.append(p)
                to = os.readlink(p)
                at, left = "/" if to.startswith("/") else at, to.split("/") + left
            else:
                at = p
    return links + [at]


def entry_of(p):
    """The entry of PATH that this path is held for, "" when it is held for something else."""
    return next((e for e in os.environ.get("PATH", "").split(":") if os.path.isabs(e) and p in way(e)), "")


def named(p):
    entry = entry_of(p)
    return "%s (%s is in your PATH)" % (p, entry) if entry.rstrip("/") not in ("", p) else p


def programs(settings, more=""):
    """Files that run later by a setting of yours: your command folders, what your hooks and sign-in name (and the text
    more), git's hooks folder, and dotfiles that are kept elsewhere; for each of them all of its way()."""
    found = [p for p in os.environ.get("PATH", "").split(":") if os.path.isabs(p)]
    for folder in ("", ".config", ".claude", ".codex", ".ssh", ".local"):
        at = os.path.join(os.path.expanduser("~"), folder)
        found += [os.path.join(at, n) for n in names_in(at) if (folder or n[0] == ".")
                  and os.path.islink(os.path.join(at, n))]
    texts = [settings[k] for k in TEXTS if k in settings] + [
        h["command"] for entries in settings["hooks"].values() for e in entries for h in e["hooks"] if "command" in h]
    for word in re.split(r"[\s;&|()<>`\"'=,]+", " ".join(texts + [more])):
        p = os.path.expanduser(re.sub(r"^\$(HOME|\{HOME\})(?=/)", "~", word))
        found += [p] if "/" in p and os.path.isfile(p) else []
    hooks = lines_of(["git", "config", "--global", "--path", "core.hooksPath"])
    found += [hooks[1].strip()] if hooks and hooks[0] == 0 else []
    return [q for p in found if p for q in way(os.path.join(os.getcwd(), p))]


def spelled(path):
    """The path as a rule spells it: from the top (//), what is special in a pattern taken as it is."""
    return "/" + re.sub(r"([\\*?\[\]!#])", r"\\\1", path.rstrip("/"))


def other(char):
    """The one character of a pattern that is any but this one, in either case (rules ignore case) and but /."""
    spans, start = [], ord(" ")
    for c in sorted({"/", char.lower(), char.upper()}) + ["\U00010000"]:
        if start < ord(c):
            spans.append((start, ord(c) - 1))
        start = ord(c) + 1
    return "[%s]" % "".join("-".join(chr(x) if chr(x).isalnum() or x > 127 else "\\" + chr(x) for x in span)
                            for span in spans)


def all_but(folder, name, dots=False):
    """What rules call everything in the folder but that one name, dots: of the names that start with a dot. No rule
    can leave a name out (Claude reads ! and ^ as characters), so: what differs from it in the first character, or in
    the second, ..., what ends sooner, and what goes on."""
    start = 1 if dots else 0
    at = [spelled(folder) + spelled("/" + name[:i])[1:] if i else spelled(folder) + "/" for i in range(len(name) + 1)]
    longer = at[-1] + other("/") + "*"
    return [at[i] + other(name[i]) + "*" for i in range(start, len(name))] + at[start + 1:-1] + [longer]


def home_rules(cwd, out, settings):
    """Deny rules for what is run later, or says what may run, without anyone being asked, where the run's folder
    holds it: in a run in your home folder everything there whose name starts with a dot. out: the agent's own folder,
    which may lie in one of those. It stays open: nothing of HPC Hub's is in it."""
    home = os.path.realpath(os.path.expanduser("~"))
    given = os.path.abspath(out) if out else ""  # by its own path: a folder on the way may be a link to another disk
    real = os.path.realpath(out) if out else ""
    own = os.path.abspath(os.path.expanduser("~"))
    way = next((os.path.relpath(p, h) for p, h in ((given, own), (given, home), (real, home))
                if p.startswith(h.rstrip("/") + "/.")), "")
    above, paths, open_ = cwd == home or within(home, cwd), set(), [(home, way)] if way else []
    shut = [p for p in programs(settings) if (p == cwd or within(p, cwd)) and p != real]
    if not above:
        open_ = []
        shut += [p for p in (os.path.join(home, n) for n in KEPT) if cwd == p or within(p, cwd)]
        if not in_own(cwd, real) and any(within(cwd, os.path.join(home, n)) for n in KEPT):
            shut.append(cwd)
    for p in shut:
        at = next((x for x in (real, given) if x.startswith(p + "/")), "")
        if at:
            open_.append((p, os.path.relpath(at, p)))
        else:
            paths.add(p)
    rules = [spelled(p) for p in sorted(paths)] + ([] if way or not above else ["~/.*"])
    for at, rest in open_:
        for name in rest.split("/"):
            rules += all_but(at, name, dots=at == home)
            at = os.path.join(at, name)
    texts = [spelled(cwd) + "/CLAUDE.md", spelled(cwd) + "/**/CLAUDE.md"]
    return ["Edit(%s)" % p for p in [r + "/**" for r in rules] + texts if "\n" not in p]


def within(real, folder):
    return real.startswith(os.path.realpath(folder).rstrip("/") + "/")


def in_own(cwd, out):
    """Whether the run works in a folder below ~/.hpc-hub that is there for the agent: its own one (the backup scan),
    or the copy of the project a run's watcher made for it (multirun/bin/watch.sh: ~/.hpc-hub/runs/<run>/fix/<job>,
    beside its own folder agent-out). Nothing else of ~/.hpc-hub is."""
    run, name = os.path.split(out)
    copies = os.path.join(run, "fix")
    is_run = os.path.dirname(run) == os.path.realpath(os.path.expanduser("~/.hpc-hub/runs"))
    return bool(out) and (cwd == out or within(cwd, out) or is_run and name == "agent-out" and within(cwd, copies))


def codex_text(name):
    try:
        with open(os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"), name),
                  encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:  # quiet: no such settings
        return ""


def held(cwd):
    """For the agents that take no rules as Claude's (home_rules): whether nothing in the folder may change, as it is
    your home folder, one above it, or one of your settings or programs; and every path that is yours to run."""
    home = os.path.realpath(os.path.expanduser("~"))
    try:
        mine = yours()
        settings = dict(mine, hooks=hooks_of(mine))
    except Stop:  # quiet: these agents don't read Claude's settings
        settings = {"hooks": {}}
    run = programs(settings, codex_text("config.toml") + " " + codex_text("hooks.json"))
    kept = [q for n in KEPT for p in [os.path.join(home, n)] for q in (p, os.path.realpath(p))]
    own = in_own(cwd, os.path.realpath(os.environ["OUT"]) if os.environ.get("OUT") else "")
    whole = cwd == home or within(home, cwd) or cwd in run or any(
        cwd == p or within(p, cwd) or within(cwd, p) and not own for p in kept)
    return whole, sorted(set(run))


def temporaries():
    """Where /tmp and TMPDIR really are. /tmp is a link on a Mac, and on a cluster that has it on another disk."""
    slash = os.path.realpath("/tmp")
    return slash, os.path.realpath(os.environ.get("TMPDIR") or slash)


def loose(run, folder):
    """The links in run that lie right in this folder. A folder further down is kept as a whole, with the links in it.
    But where an agent may write in the folder itself, nothing keeps a link in it: Codex 0.172 refuses a rule for one
    ("crosses writable symlink"). So such a folder isn't opened, and for a project folder that means no start. To
    loosen this once a Codex can keep a link, return [] here (the rule for the link is then made as for a folder), and
    take the link's own folder out of what the trial looks at (looked_at)."""
    return [p for p in run if os.path.dirname(p) == folder and os.path.islink(p)]


def looked_at(run):
    """What the trial asks for each path of a program: whether the folder where a link lies can be written, as asking it
    of the link would ask where it leads (your project, /tmp). A device (a history file that is /dev/null) changes
    nothing by being written."""
    asked = [os.path.dirname(p) if os.path.islink(p) else p for p in run]
    return sorted({p for p in asked if os.path.isdir(p) or os.path.isfile(p) or not os.path.exists(p)})


def instead(entry, open_=""):
    """What to do about an entry of PATH. open_: a folder in which nothing can be kept."""
    real = os.path.realpath(entry)
    if not os.path.exists(real):
        return "%s leads nowhere: take it out of your PATH" % entry
    return "Take %s out of your PATH" % entry if open_ and within(real, open_) else \
        "In your PATH, write %s instead" % real


def too_many(path):
    """Are there more links on this way than a computer follows? In a circle there are."""
    try:
        os.stat(path)
    except OSError as e:
        return e.errno == errno.ELOOP
    return False


def circle():
    """What is wrong with the first entry of PATH, up to the folder of sh, that has too many links on the way to its
    sh, "" when there is none. Codex finds no program behind one: its search ends there with an error, where a shell's
    goes on."""
    for entry in os.environ.get("PATH", "").split(":"):
        sh = os.path.join(entry, "sh")
        if entry and too_many(sh):
            real = os.path.realpath(entry)
            if not os.path.exists(real):
                return instead(entry)
            if not too_many(os.path.join(real, "sh")):
                return "%s goes over too many links: in your PATH, write %s instead" % (entry, real)
            if os.path.exists(os.path.realpath(sh)):
                return "%s goes over too many links: take %s out of your PATH" % (sh, entry)
            return "%s leads nowhere: remove it, or take %s out of your PATH" % (sh, entry)
        if os.path.exists(sh):
            return ""
    return ""


def pick(why):
    return Stop("%s. For an agent that nobody watches, pick a project folder" % why)


def codex_program(command):
    """The program of the Codex command in your settings: its arguments aren't used here."""
    try:
        first = re.sub(r"^\$(HOME|\{HOME\})/", "~/", (shlex.split(command) or [""])[0])
    except ValueError:  # quiet: a quote left open: no program can be read from it
        first = ""
    if "codex" not in os.path.basename(first) or re.search(r"[=$`]|^~(?!/)", first):
        return "codex"
    return os.path.expanduser(first)


def codex(cwd, command, more):
    """Start Codex where the folder is held: it reads all you can read and writes its answers' folder ($OUT) and
    temporary files; the project too when only some paths in it are yours to run. One command tries that first.
    A permissions profile names whole paths only, so no folder of your home can be opened for work: a new .codex or
    CLAUDE.md in it could not be kept out. None of your Codex settings but the model count."""
    whole, run = held(cwd)
    home = os.path.realpath(os.path.expanduser("~"))
    out = os.path.realpath(os.environ["OUT"]) if os.environ.get("OUT") else ""
    outs = sorted({out, os.path.abspath(os.environ["OUT"])}) if out else []  # the prompt's spelling too
    if out and (out == home or within(home, out)):
        raise pick("its answers would go to %s, which holds your home folder" % out)
    conf = codex_text("config.toml")
    own = CODEX_PROVIDER.search(conf)
    if own:
        raise pick("your Codex settings have %s, and none of them count in %s" % (own.group(1), cwd))
    for name in names_in("/etc/codex"):
        with open(os.path.join("/etc/codex", name), encoding="utf-8", errors="replace") as f:
            if name.endswith(".toml") and "sandbox_mode" in f.read():
                raise pick("the cluster's /etc/codex settings set sandbox_mode")

    stuck = [] if whole else loose(run, cwd)
    if stuck:
        entry = entry_of(stuck[0])
        raise Stop("%s is a link in the folder where the agent works, and Codex can't keep a link there as it is, so "
                   "another program could run in its place later. %s" % (
                       named(stuck[0]), instead(entry) if entry else
                       "Use the path it leads to in your settings: %s" % os.path.realpath(stuck[0])))

    def temporary(p):
        shut = [home] + ([cwd] if whole else [])
        return os.path.isdir(p) and p not in run and not loose(run, p) and not any(
            p == q or within(q, p) or within(p, q) for q in shut)
    slash, temp = temporaries()
    files, opened = {":root": "read"}, [] if whole else [cwd]
    if temporary(slash):
        files[":slash_tmp"] = "write"
        opened.append(slash)
    if temporary(temp):
        files[temp] = "write"
        opened.append(temp)
    else:
        os.environ["TMPDIR"] = "/tmp" if slash in opened else out or "/tmp"
    # the topmost folder on the way: one further down could be put elsewhere with the folder it is in
    ways = [(p, max([at for at in opened if within(p, at)] or [""], key=len)) for p in run]
    every = looked_at(run)
    run = sorted({os.path.join(at, os.path.relpath(p, at).split("/")[0]) for p, at in ways if at})
    if not whole:
        files[":workspace_roots"] = {".": "write"}
    files.update({p: "write" for p in outs})
    files.update({p: "read" for p in run})
    odd = sorted(p for p in files if re.search(r"[*?\[\]{}]", p))
    if odd:
        raise pick("Codex takes a character in the name of %s as a pattern, so its sandbox can't be told to keep it or "
                   "to open it" % odd[0])
    text = lambda v: json.dumps(v, ensure_ascii=False)  # noqa: E731 - TOML takes JSON's strings
    table = lambda d: "{%s}" % ",".join(  # noqa: E731
        "%s=%s" % (text(k), table(v) if isinstance(v, dict) else text(v)) for k, v in d.items())
    name = "hpchub_" + os.urandom(6).hex()
    profile = ["-c", "permissions.%s={filesystem=%s,network={enabled=false}}" % (name, table(files))]
    program = codex_program(command)
    open_ = [out] if out else []
    shut = [home] + ([cwd] if whole else []) + run + every
    try:
        tried = subprocess.run([program, "sandbox"] + profile + ["-P", name, "--", "sh", "-c", CODEX_LOOK, "sh",
                                str(len(open_))] + open_ + shut, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise Stop("%s can't be started (%s)" % (program, e))
    if tried.stdout.strip() != "closed":
        left = re.search(r"^open: (.+)", tried.stdout, re.M)
        if not left and circle():
            raise Stop("Codex can't find its programs, as %s" % circle())
        why = "" if left else " (%s)" % (tried.stderr.strip().splitlines() or ["no reason given"])[-1][:300]
        raise pick("the sandbox of this Codex does not keep %s as it is on this node%s" % (
            named(left.group(1)) if left else cwd, why))
    where = " and ".join(([out] if out else []) + (["the temporary folder"] if {slash, temp} & set(opened) else [])
                         + ([] if whole else [cwd])) or "no folder"
    sys.stderr.write("HPC Hub: %s holds what later runs read or run, and nobody watches this one. So Codex changes "
                     "files only in %s%s, and of your Codex settings only the model counts: its commands have no "
                     "network, and your MCP servers, rules and hooks are off.%s\n" % (
                         cwd, where, "" if whole else ", but not in " + ", ".join(p for p in run if within(p, cwd)),
                         " To let it change your files, pick a project folder." if whole else ""))
    sys.stderr.flush()
    top = CODEX_TABLE.split(conf, maxsplit=1)[0]
    model = re.search(r"^model\s*=\s*(\"[\w./:-]+\"|'[\w./:-]+')\s*(#.*)?$", top, re.M)
    args = profile + ["-c", 'default_permissions="%s"' % name, "-c", 'approval_policy="never"']
    args += [a for f in CODEX_OFF for a in ("-c", "features.%s=false" % f)]
    args += ["-c", "model=" + model.group(1)] if model else []
    os.execvp(program, [program, "--no-daemon", "exec", "--skip-git-repo-check", "--ignore-user-config",
                        "--ignore-rules"] + args + more)


def left_out(path, why):
    sys.stderr.write("HPC Hub: %s is not read in this run: %s\n" % (path, why))


def read_text(path, inside, depth=0, seen=None, mine=False):
    """The file's text ("" when there is none), then that of the files it includes with @, each when it really lies in
    the folder `inside`: a cloned project's CLAUDE.md may be a link to, or name, a private file of yours. mine: a file
    in your own ~/.claude, which may be a link to anywhere (dotfiles); what it includes lies there or beside it."""
    seen = set() if seen is None else seen
    real = os.path.realpath(path)
    if not os.path.isfile(path) or real in seen:
        return ""
    seen.add(real)
    if mine and not within(real, inside):
        inside = os.path.dirname(real)
    if not within(real, inside):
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
        if not within(os.path.realpath(p), inside):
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


def instructions(cwd, trash=""):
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
    parts = [(p, read_text(p, inside, seen=seen, mine=inside == home)) for p, inside in found]
    parts = ["Contents of %s:\n\n%s" % (p, text) for p, text in parts if text]
    if trash:
        parts.append("To delete a file of this folder, run %s <path>: it goes to the trash. No other command may "
                     "delete here." % trash)
    if not parts:
        return ""
    return "The user's own instructions, for every project and for this folder. Follow them.\n\n" + "\n\n".join(parts) \
        + "\n"


def trash_on():
    """The Permissions page's switch."""
    perm = yours().get("permissions", {})
    return bool(TRASH) and "Bash(trash:*)" in perm.get("allow", [])


def private(path):
    if not os.path.isdir(path):
        os.makedirs(path, 0o700)
    os.chmod(path, 0o700)


def write(path, text):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(text)


def lines_of(command):
    """Its exit code and what it says, not from the run's folder: git would read that one's settings."""
    try:
        res = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                             timeout=20, cwd="/")
    except (OSError, subprocess.SubprocessError):  # quiet: can't be asked here
        return None
    return (res.returncode, res.stdout + res.stderr)


def this_cluster():
    found = re.search(r"^ClusterName\s*=\s*(\S+)", (lines_of(["scontrol", "show", "config"]) or (1, ""))[1], re.M)
    return found.group(1) if found else None


def pids():
    """Which set of process ids this is: a container, or another machine of the same name, has its own."""
    try:
        return " ".join(open("/proc/sys/kernel/random/boot_id").read().split() + [os.readlink("/proc/self/ns/pid")])
    except OSError:  # quiet: no /proc: told by the job or the days
        return None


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
    here = pids()
    if here and owner.get("host") == socket.gethostname() and owner.get("pids") == here:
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


# each key of a hook, and whether its value is one Claude takes
KNOWN = {"type": lambda v: v in HOOK_TEXTS, "command": lambda v: isinstance(v, str) and v.strip(),
         "prompt": lambda v: isinstance(v, str) and v.strip(), "timeout": lambda v: v > 0,  # a number: checked()
         "url": lambda v: isinstance(v, str) and re.match(r"https?://[\w.-]+(:\d+)?(/\S*)?$", v),
         "async": lambda v: isinstance(v, bool), "statusMessage": lambda v: isinstance(v, str)}


def safe(settings):
    """What can be handed over to a Claude that can't be asked: only shapes known to be fine, as one that isn't costs
    the whole file, your deny rules too. Stop when a hook or the sign-in has another."""
    keep = SIGN_IN + ("model", "disableAllHooks", "sandbox")  # Claude ends itself for a bad sandbox
    out = {k: settings[k] for k in keep if k in settings and k not in ("proxyAuthHelper", "modelOverrides")}
    if out.get("forceLoginMethod", "console") not in ("console", "claudeai"):
        raise Stop("forceLoginMethod")
    if not all(isinstance(v, str) for v in out.get("env", {}).values()):
        raise Stop("env, where a value isn't text")
    out["permissions"] = {k: settings["permissions"][k] for k in ("deny", "ask")}
    out["hooks"] = {}
    for event, entries in settings["hooks"].items():
        for e in entries:
            if set(e) - {"matcher", "hooks"} or not all(
                    k in KNOWN and KNOWN[k](v) for h in e["hooks"] for k, v in h.items()):
                raise Stop("a hook in hooks.%s" % event)
        out["hooks"][event] = entries
    return out


def make(cwd, pid, may_trash=True):
    settings = settings_for(cwd)
    runs = os.path.expanduser(RUNS)
    private(os.path.dirname(runs))
    private(runs)
    for n in os.listdir(runs):
        if not in_use(os.path.join(runs, n)):
            shutil.rmtree(os.path.join(runs, n), ignore_errors=True)
    folder = tempfile.mkdtemp(dir=runs)
    trash = os.path.join(folder, "trash")
    if may_trash and trash_on() and re.match(r"[\w./-]+$", trash):  # a rule can't hold another path
        write(trash, TRASH)
        os.chmod(trash, 0o500)
    else:
        trash = ""
    text = instructions(cwd, trash)
    put = lambda name, data: write(os.path.join(folder, name), json.dumps(data))  # noqa: E731
    put("owner.json", {"host": socket.gethostname(), "pid": pid, "job": os.environ.get("SLURM_JOB_ID", ""),
                       "cluster": os.environ.get("SLURM_CLUSTER_NAME", ""), "pids": pids() or ""})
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
    try:
        put("safe.json", safe(settings))
    except Stop as e:
        write(os.path.join(folder, "unsafe"), "%s\n" % e)
    if text:
        write(os.path.join(folder, "instructions.md"), text)
    return folder


def main(argv):
    try:
        if argv[1:] == ["sign-in"]:
            mine = load(os.path.join(config_dir(), "settings.json"))  # no tools there, so no rule or hook to miss
            print(json.dumps({k: mine[k] for k in SIGN_IN if k in mine
                              and isinstance(mine[k], dict if k == "env" else str if k in TEXTS else object)}))
        elif argv[1:2] == ["free"]:
            cwd = os.path.realpath(os.getcwd())
            whole, run = held(cwd)
            here = [cwd] if whole else [p for p in run if within(p, cwd)]
            entry = entry_of(here[0]) if here and not whole else ""
            if entry and argv[2:]:
                raise Stop("nothing keeps %s from changing %s, and later runs would run what is there. %s" % (
                    argv[2], named(here[0]), instead(entry, cwd)))
            if here and argv[2:]:
                raise pick("nothing keeps %s from changing what later runs read or run (your dot files, the programs "
                           "in your PATH) in %s" % (argv[2], named(here[0])))
            if not here and not argv[2:] and any(p == t or within(p, t) for p in run for t in temporaries()):
                print(CODEX_NO_TEMP)
            return 1 if here else 0
        elif argv[1:2] == ["codex"]:
            codex(os.path.realpath(os.getcwd()), argv[2], argv[3:])
        else:
            pid = argv[2] if len(argv) > 2 and argv[2].isdigit() else str(os.getppid())
            print(make(os.path.realpath(os.getcwd()), pid, "no-trash" not in argv))
    except (Stop, OSError, ValueError, RecursionError) as e:
        sys.stderr.write("HPC Hub did not start the agent: %s.\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
