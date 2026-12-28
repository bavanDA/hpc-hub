"""Runs on the cluster (python3 3.6+) before an agent starts with nobody watching (a schedule, Ask all, a code ask,
a run's watcher): exit 0 when every file the agent loads can be changed by you alone, else 1 with the reason on
stderr. python3 own_folder.py [folder ...]: the current folder is checked, and each folder given must be yours alone.

What an agent loads: its files in the folder and in every folder above it, and in your home (.claude with its
skills, hooks, agents and plugins, .mcp.json, CLAUDE.md, AGENTS.md, .codex, .cursor, .gemini, ...), at any depth;
the same names in every folder below (CLAUDE.md in a subfolder is read when the agent works there); the files their
hooks, MCP servers and sign-in helpers run (Claude's, Codex's, Cursor's, Gemini's); and git's config and hooks, of the
folder's repository, of repositories in it and of the one a worktree belongs to, with the hooks folder, included files
and programs they name (git runs those). Each of those, and every folder from here up and below, must belong to you,
to root, or to the owner of a folder above (who can replace the whole path anyway), and nobody else may write it: not
by its mode (group-writable is fine only for a group that is yours alone, as on Wulver) and not by an ACL (POSIX, or
NFSv4 as GPFS keeps them). Every link on the way to one counts too. A link to nothing, an ACL that can't be read, a
folder that can't be listed, or more files than it can look through in time stop the run too: what can't be told isn't
taken as safe. A folder above that others may write to but whose sticky bit keeps them from replacing your entries
(/tmp) is fine; the agent files in it are still checked."""

import errno
import grp
import json
import os
import pwd
import re
import shlex
import stat
import struct
import subprocess
import sys
import time

NAMES = (".claude", ".mcp.json", "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md", ".codex",
         ".cursor", ".cursorrules", ".agents", ".agent", "GEMINI.md", ".gemini")
HOME_NAMES = NAMES + (".claude.json",)
# files that name programs: hooks, MCP servers, helpers (any .toml of Codex's too); and their keys
SETTINGS = {"settings.json", "settings.local.json", "hooks.json", "mcp.json", ".mcp.json", "mcp_config.json",
            ".claude.json"}
PROGRAM_KEYS = {"command", "args", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh",
                "otelHeadersHelper", "headersHelper", "proxyAuthHelper"}
# kept by the agents right in their own folder but never loaded as instructions or code: chats, history, caches
DATA = {"projects", "sessions", "conversations", "file-history", "todos", "shell-snapshots", "logs", "cache",
        "statsig", "backups", "debug", "telemetry", "paste-cache", "archived_sessions", ".tmp"}
DATA_IN = set(NAMES) | {"antigravity", "antigravity-cli"}
# git config keys whose value is a program git runs
GIT_PROGRAMS = {"sshcommand", "editor", "pager", "askpass", "fsmonitor", "clean", "smudge", "process", "textconv",
                "command", "cmd", "external", "helper", "program", "driver", "gitproxy", "uploadpack", "receivepack",
                "difffilter"}
GIT_SECTION = re.compile(r'^\s*\[\s*([\w.-]+)(?:\s+"((?:[^"\\]|\\.)*)")?\s*\]')
GIT_KEY = re.compile(r"^\s*([A-Za-z][\w-]*)\s*=\s*(.*?)\s*$")
SHELL_CUT = re.compile(r"[\s;&|()<>`\"'={},]+")
INCLUDED = re.compile(r"(?<![\w`@])@((?:\\.|[^\s`,;)\]\"'<>])+)")  # @file in a CLAUDE.md (headless.py reads those in)
TOML_TEXT = re.compile(r"\"\"\"(.*?)\"\"\"|\'\'\'(.*?)\'\'\'|\"((?:[^\"\\\n]|\\.)*)\"|'([^'\n]*)'", re.S)
TOML_OPEN = re.compile(r'"(?:[^"\\\n]|\\.)*', re.S)
LIMIT, SECONDS = 300000, 120  # entries looked at and time taken; past either the run stops (too big to check)

# NFSv4 ACE: type ALLOW; flag INHERIT_ONLY (not this file's), IDENTIFIER_GROUP; masks that change a file or folder
ALLOW, INHERIT_ONLY, IS_GROUP = 0, 0x8, 0x40
WRITE_MASK = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000  # write/add, append/subdir, delete child, delete,
#                                                               write ACL, write owner
# POSIX ACL entry tags (acl_ea_entry in system.posix_acl_access)
P_USER, P_GROUP = 0x02, 0x08


class Bad(Exception):
    pass


def toml_texts(text):
    """The quoted texts in a TOML file, as TOML_TEXT.findall gives them. A " without an end is read to there once: each
    \\" up to it has no end either, and findall reads on from every one of them."""
    found, at, no_end = [], 0, 0
    for quote in re.finditer("[\"']", text):
        i = quote.start()
        if i < at or (i < no_end and quote.group() == '"'):
            continue
        m = TOML_TEXT.match(text, i)
        if m:
            found.append(m.groups(""))
            at = m.end()
        elif quote.group() == '"':
            no_end = TOML_OPEN.match(text, i).end()
    return found


class Check:
    def __init__(self, me=None, my_group=None, limit=LIMIT, seconds=SECONDS):
        self.me = os.getuid() if me is None else me
        if my_group is None:
            try:  # with one group per user (its name is yours) group-writable is still only you
                gid = os.getgid()
                my_group = gid if grp.getgrgid(gid).gr_name == pwd.getpwuid(self.me).pw_name else -1
            except KeyError:
                my_group = -1
        self.my_group = my_group
        self.trusted = {self.me, 0}
        self.chained, self.walked, self.read = set(), set(), set()
        self.cwd = os.getcwd()  # run sets it
        self.count, self.limit, self.until = 0, limit, time.time() + seconds

    # who may write ------------------------------------------------------------------------------------------------
    def user_ok(self, uid):
        return uid in self.trusted

    def group_ok(self, gid):
        return gid == self.my_group

    def name_ok(self, who, is_group):
        who = who.split("@")[0]
        try:
            if is_group:
                return self.group_ok(int(who) if who.isdigit() else grp.getgrnam(who).gr_gid)
            return self.user_ok(int(who) if who.isdigit() else pwd.getpwnam(who).pw_uid)
        except KeyError:  # quiet: a name this machine doesn't know: can't tell who that is, so not safe
            return False

    def nfs4_ok(self, blob, st):
        """An NFSv4 ACL (XDR, as system.nfs4_acl gives it): nobody untrusted may change the file."""
        try:
            n, = struct.unpack(">I", blob[:4])
            at = 4
            for _ in range(n):
                kind, flag, mask, size = struct.unpack(">IIII", blob[at:at + 16])
                at += 16
                who = blob[at:at + size].decode("utf-8")
                at += (size + 3) // 4 * 4
                if kind != ALLOW or flag & INHERIT_ONLY or not mask & WRITE_MASK:
                    continue
                if who == "OWNER@":
                    continue
                if who == "GROUP@":
                    ok = self.group_ok(st.st_gid)
                elif who == "EVERYONE@":
                    ok = False
                else:
                    ok = self.name_ok(who, bool(flag & IS_GROUP))
                if not ok:
                    return False
            return True
        except (struct.error, UnicodeDecodeError, ValueError):  # quiet: an ACL that can't be read: not safe
            return False

    def posix_ok(self, blob):
        """A POSIX access ACL: no named user or group outside yours may write (the mask isn't counted on)."""
        try:
            for at in range(4, len(blob) - 7, 8):
                tag, perm, ident = struct.unpack("<HHI", blob[at:at + 8])
                if perm & 2 and ((tag == P_USER and not self.user_ok(ident))
                                 or (tag == P_GROUP and not self.group_ok(ident))):
                    return False
            return True
        except struct.error:  # quiet: an ACL that can't be read: not safe
            return False

    def acl_ok(self, path, st):
        if not hasattr(os, "listxattr"):  # not Linux (a Mac running the tests): ls marks a file with an ACL
            try:
                mode = subprocess.run(["ls", "-ld", path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      universal_newlines=True, timeout=30).stdout.split(" ")[0]
            except (OSError, subprocess.SubprocessError):  # quiet: can't tell: not safe
                return False
            return len(mode) == 10 or (len(mode) == 11 and mode[10] not in "+")
        try:
            names = os.listxattr(path)
        except OSError as e:
            if e.errno in (errno.ENOTSUP, errno.ENOSYS):
                return True  # a file system without extended attributes has no ACLs
            return False
        acls = [n for n in names if "acl" in n.lower()]
        if not acls:
            return True
        read = set()
        for name in ("system.nfs4_acl", "system.posix_acl_access"):
            try:
                blob = os.getxattr(path, name)
            except OSError as e:
                if e.errno in (errno.ENODATA, errno.ENOTSUP) or getattr(errno, "ENOATTR", -1) == e.errno:
                    continue
                return False
            ok = self.nfs4_ok(blob, st) if name == "system.nfs4_acl" else self.posix_ok(blob)
            if not ok:
                return False
            read.add(name)
        # GPFS lists its ACL as system.gpfs_nfs4_acl and gives it as system.nfs4_acl; a default ACL only shapes
        # new files (each is checked itself); any other ACL this can't read stops the run
        known = {"system.posix_acl_default"} | read | ({"system.gpfs_nfs4_acl"} if "system.nfs4_acl" in read else set())
        return not [n for n in acls if n not in known]

    def only_yours(self, path, st):
        mode = st.st_mode
        if not self.user_ok(st.st_uid):
            return False
        if mode & stat.S_IWOTH or (mode & stat.S_IWGRP and not self.group_ok(st.st_gid)):
            return False
        return self.acl_ok(path, st)

    # what to look at ----------------------------------------------------------------------------------------------
    def tick(self, path):
        self.count += 1
        if self.count > self.limit or time.time() > self.until:
            raise Bad("there are more files around %s than HPC Hub can check before the agent starts (pick the "
                      "project's own folder)" % path)

    def entry(self, path, walk=True, top=False):
        """One agent file or folder (a link is followed: what it points to is checked); a folder is looked
        through, apart from the agents' data folders. A link to nothing stops the run when it is an agent file
        itself (top: .claude, CLAUDE.md, ...), or when someone else could create what it points to."""
        self.tick(path)
        try:
            st = os.stat(path)
        except OSError as e:
            if os.path.islink(path):
                if top:
                    raise Bad("%s is a link to nothing, which someone could create later" % path)
                self.missing(path)
                return
            if e.errno == errno.ENOENT:
                return  # gone since it was listed
            raise Bad("%s can't be checked (%s)" % (path, e.strerror))
        real = os.path.realpath(path) if os.path.islink(path) else path  # walked from real folders: only links
        if not self.only_yours(path, st):
            raise Bad("%s can be changed by someone other than you" % path)
        if real != path:
            self.links(path)
            self.chain(os.path.dirname(real))  # a link elsewhere: the folders it lies in count too
        if stat.S_ISREG(st.st_mode) and (os.path.basename(path) in SETTINGS or path.endswith(".toml")):
            self.programs_in(path)
        elif stat.S_ISREG(st.st_mode) and path.endswith(".md"):
            self.included_in(path)
        if not walk or not stat.S_ISDIR(st.st_mode) or real in self.walked:
            return
        self.walked.add(real)
        try:
            names = sorted(os.listdir(path))
        except OSError as e:
            raise Bad("%s can't be looked through (%s)" % (path, e.strerror))
        data = os.path.basename(path) in DATA_IN  # a skill's own "cache" or "logs" folder is looked through
        for n in names:
            if n != ".git" and not (data and n in DATA):
                self.entry(os.path.join(real, n))

    def missing(self, path):
        """Nothing is there yet: the folder it would go in must be one where only you may create it."""
        self.links(path)
        d = os.path.dirname(os.path.realpath(path))
        while not os.path.isdir(d) and os.path.dirname(d) != d:
            d = os.path.dirname(d)
        self.chain(d)

    def links(self, path):
        """Every link on the way to path (a link may lead to another): each is yours, in a folder where only you may
        put another in its place."""
        here, parts, hops = "/", os.path.join(self.cwd, path).split("/"), 0
        while parts:
            part = parts.pop(0)
            if part in ("", "."):
                continue
            if part == "..":
                here = os.path.dirname(here)
                continue
            p = os.path.join(here, part)
            if not os.path.islink(p):
                here = p
                continue
            hops += 1
            if hops > 40:
                raise Bad("%s goes through too many links to check" % path)
            try:
                owner, to = os.lstat(p).st_uid, os.readlink(p)
            except OSError as e:
                raise Bad("%s can't be checked (%s)" % (p, e.strerror))
            if not self.user_ok(owner):
                raise Bad("the link %s can be changed by someone other than you" % p)
            self.chain(here)
            parts = to.split("/") + parts
            if to.startswith("/"):
                here = "/"

    def chain(self, folder):
        """folder and every folder above it: nobody else may replace them (a sticky folder keeps others from
        replacing your entries in it)."""
        d = os.path.realpath(folder)
        while True:
            if d not in self.chained:
                self.chained.add(d)
                self.tick(d)
                try:
                    st = os.stat(d)
                except OSError as e:
                    raise Bad("%s can't be checked (%s)" % (d, e.strerror))
                sticky = st.st_mode & stat.S_ISVTX
                if not sticky and not self.only_yours(d, st):
                    raise Bad("the folder %s can be changed by someone other than you" % d)
            up = os.path.dirname(d)
            if up == d:
                return
            d = up

    def owners_above(self, folder):
        """Whoever owns a folder above can rename it and put another in its place: trusted, as root is."""
        d = os.path.dirname(os.path.realpath(folder))
        while True:
            try:
                self.trusted.add(os.stat(d).st_uid)
            except OSError:  # quiet: a folder above that can't be seen adds no one
                pass
            up = os.path.dirname(d)
            if up == d:
                return
            d = up

    def below(self, top):
        """Every folder under top must be yours alone, and agent files in it are checked (any depth)."""
        for d, dirs, files in os.walk(top, onerror=self.walk_error):
            if d != top and (".git" in dirs or ".git" in files):
                self.git(d)
            dirs[:] = sorted(x for x in dirs if x != ".git" and not x.startswith(".snapshot"))
            for x in list(dirs):
                p = os.path.join(d, x)
                self.tick(p)
                if x in NAMES:
                    dirs.remove(x)
                    self.entry(p, top=True)
                    continue
                try:
                    st = os.lstat(p)
                except OSError:  # quiet: gone since it was listed
                    continue
                if stat.S_ISLNK(st.st_mode):
                    continue  # os.walk doesn't follow it; what it points to isn't an agent file here
                if not self.only_yours(p, st):
                    raise Bad("the folder %s can be changed by someone other than you" % p)
            for x in files:
                if x in NAMES:
                    self.entry(os.path.join(d, x), top=True)

    def walk_error(self, e):
        raise Bad("%s can't be looked through (%s)" % (e.filename, e.strerror))

    # programs that settings and git name ---------------------------------------------------------------------------
    def program(self, word, bases, files_only=False):
        """word, when it names a file (bash tools/h.sh, ./server.py, ~/bin/x): only you may change it."""
        home = os.path.expanduser("~")
        for base in bases:
            w = word.replace("${CLAUDE_PROJECT_DIR}", base).replace("$CLAUDE_PROJECT_DIR", base)
            w = os.path.expanduser(w.replace("${HOME}", home).replace("$HOME", home))
            if "\0" in w:
                continue
            p = w if os.path.isabs(w) else os.path.join(base, w)
            if p.startswith("/dev/") and os.path.exists(p) and stat.S_ISCHR(os.stat(p).st_mode):
                continue  # >/dev/null: a device, not a program
            if os.path.isfile(p) or ("/" in w and not files_only and os.path.lexists(p)):
                self.entry(p, walk=False)
                self.links(p)
                self.chain(os.path.dirname(os.path.realpath(p)))

    def words(self, text):
        """Every word of a shell line that may name a file: as the shell splits it, and also cut at its operators and
        quotes (tools/h.sh; true, bash -c 'tools/h.sh go', tools/h.sh>out), and after a cd in it."""
        try:
            whole = shlex.split(text)
        except ValueError:  # quiet: not a whole shell line: its words as they are
            whole = text.split()
        found = list(whole)
        pieces = [w for x in [text] + whole for w in SHELL_CUT.split(x) if w]
        found += pieces
        pairs = list(zip(whole, whole[1:])) + list(zip(pieces, pieces[1:]))
        folders = [b for a, b in pairs if a in ("cd", "pushd", "-C")]
        found += [os.path.join(d, w) for d in folders for w in whole + pieces if not w.startswith(("/", "~", "$", "-"))]
        return sorted(set(found), key=found.index)

    def included_in(self, path):
        """The files a CLAUDE.md or a rule includes with @, and theirs."""
        real = os.path.realpath(path)
        if real in self.read:
            return
        self.read.add(real)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                names = INCLUDED.findall(f.read(200000).replace("\0", " "))
        except OSError:  # quiet: the agent can't read it either
            return
        for n in names:
            p = os.path.join(os.path.dirname(real), os.path.expanduser(re.sub(r"\\(.)", r"\1", n)))
            p = p if os.path.isfile(p) else p.rstrip(".:!?")
            if os.path.isfile(p):
                self.entry(p, walk=False)
                self.links(p)
                self.chain(os.path.dirname(os.path.realpath(p)))
                self.included_in(p)

    def programs_in(self, path):
        """Files that the hooks, MCP servers and helpers in a settings file run: each word of their commands."""
        if path in self.read:
            return
        self.read.add(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:  # quiet: the agent can't read it either
            return
        holder = os.path.dirname(path)  # the folder .claude, .cursor, ... is in: relative paths start there or here
        while os.path.basename(holder) in NAMES or os.path.basename(os.path.dirname(holder)) in NAMES:
            holder = os.path.dirname(holder)
        bases = sorted({self.cwd, holder, os.path.dirname(path)})
        if path.endswith(".toml"):  # no TOML reader before Python 3.11: every text in it that names a file
            for found in toml_texts(text):
                for part in found:
                    for w in [part] + self.words(part):
                        self.program(w, bases, files_only=True)
            return
        try:
            data = json.loads(text)
        except ValueError:  # quiet: not JSON the agent can use either
            return

        def collect(v, key=""):
            if isinstance(v, dict):
                for k, x in v.items():
                    collect(x, k)
            elif isinstance(v, list):
                for x in v:
                    collect(x, key)
            elif isinstance(v, str) and key in PROGRAM_KEYS:
                for w in ([v] if key == "args" else []) + self.words(v):
                    self.program(w, bases)

        collect(data)

    def git(self, folder):
        """The repository at folder: its config and hooks, and for a worktree (its .git is a file) those of the
        repository it belongs to."""
        g = os.path.join(folder, ".git")
        if not os.path.lexists(g):
            return
        self.links(g)
        dirs = [g]
        if os.path.isfile(g):
            self.entry(g)
            to = self.first_line(g)
            dirs = [os.path.join(folder, to[7:].strip())] if to.startswith("gitdir:") else []
        for d in list(dirs):
            common = self.first_line(os.path.join(d, "commondir"))
            if common:
                dirs.append(os.path.join(d, common))
        for d in dirs:
            if not os.path.isdir(d):
                self.missing(d)
                continue
            self.links(d)
            self.chain(d)
            for n in ("commondir", "hooks"):
                if os.path.lexists(os.path.join(d, n)):
                    self.entry(os.path.join(d, n))
            for n in ("config", "config.worktree"):
                self.git_config(os.path.join(d, n), folder)

    def first_line(self, path):
        try:
            with open(path, encoding="utf-8", errors="surrogateescape") as f:
                return f.readline().rstrip("\n")
        except OSError:  # quiet: none there
            return ""

    def git_config(self, path, folder):
        """One git config file, the files it includes, and the hooks folder and programs it names."""
        if not os.path.lexists(path) or path in self.read:
            return
        self.read.add(path)
        self.entry(path)
        self.links(path)
        self.chain(os.path.dirname(os.path.realpath(path)))
        try:
            with open(path, encoding="utf-8", errors="surrogateescape") as f:
                lines = f.read().replace("\\\n", "").splitlines()
        except OSError as e:
            raise Bad("%s can't be read (%s)" % (path, e.strerror))
        section = ""
        for line in lines:
            m = GIT_SECTION.match(line)
            if m:
                section, line = m.group(1).lower(), line[m.end():]
            m = GIT_KEY.match(line)
            if not m:
                continue
            key, value = m.group(1).lower(), m.group(2)
            if value.startswith('"'):
                value = re.sub(r'\\(.)', r"\1", value[1:].rsplit('"', 1)[0])
            else:
                value = re.split(r"\s[#;]", value)[0].strip()
            if section in ("include", "includeif") and key == "path":
                p = os.path.join(os.path.dirname(path), os.path.expanduser(value))
                if os.path.lexists(p):
                    self.git_config(p, folder)
                else:
                    self.missing(p)
            elif section == "core" and key == "hookspath" and value:
                p = os.path.join(folder, os.path.expanduser(value))
                if os.path.lexists(p):
                    self.entry(p)
                    self.links(p)
                    self.chain(p)
                else:
                    self.missing(p)
            elif key in GIT_PROGRAMS or section in ("alias", "pager"):
                for w in self.words(value.lstrip("!")):
                    self.program(w, [folder])

    def run(self, cwd, extra=()):
        self.cwd = cwd = os.path.realpath(cwd)
        home = os.path.realpath(os.path.expanduser("~"))
        self.owners_above(cwd)
        self.chain(cwd)
        self.chain(home)
        d = cwd
        while True:  # the folder and every folder above it
            for n in NAMES:
                p = os.path.join(d, n)
                if os.path.lexists(p):
                    self.entry(p, top=True)
            self.git(d)
            up = os.path.dirname(d)
            if up == d:
                break
            d = up
        for n in HOME_NAMES:  # yours, read wherever the agent runs
            p = os.path.join(home, n)
            if os.path.lexists(p):
                self.entry(p, top=True)
        for p in (os.path.join(home, ".gitconfig"),
                  os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "git", "config")):
            self.git_config(p, cwd)
        self.below(cwd)
        for folder in extra:
            self.chain(folder)


SAY = ("HPC Hub did not start the agent: %s, and an agent running with nobody watching would follow it. Run it in a "
       "folder whose agent files only you can change (check its owner, permissions and ACLs), or start the agent in "
       "a tab.")


def main(argv):
    try:
        Check().run(os.getcwd(), argv[1:])
    except Bad as e:
        sys.stderr.write(SAY % e + "\n")
        return 1
    except RecursionError:
        sys.stderr.write(SAY % "its folders go too deep to check" + "\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
