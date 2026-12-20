"""Runs on the cluster (python3 3.6+) before an agent starts with nobody watching (a schedule, Ask all, a code ask,
a run's watcher): exit 0 when every file the agent loads can be changed by you alone, else 1 with the reason on
stderr. python3 own_folder.py [folder ...]: the current folder is checked, and each folder given must be yours alone.

What an agent loads: its files in the folder and in every folder above it, and in your home (.claude with its
skills, hooks, agents and plugins, .mcp.json, CLAUDE.md, AGENTS.md, .codex, .cursor, .gemini, ...), at any depth;
the same names in every folder below (CLAUDE.md in a subfolder is read when the agent works there); the files their
hooks and MCP servers run; and .git/config with .git/hooks (git runs what they name). Each of those, and every folder
from here up and below, must belong to you, to root, or to the owner of a folder above (who can replace the whole
path anyway), and nobody else may write it: not by its mode (group-writable is fine only for a group that is yours
alone, as on Wulver) and not by an ACL (POSIX, or NFSv4 as GPFS keeps them). A link to nothing, an ACL that can't be
read, a folder that can't be listed, or more files than it can look through in time stop the run too: what can't be
told isn't taken as safe. A folder above that others may write to but whose sticky bit keeps them from replacing
your entries (/tmp) is fine; the agent files in it are still checked."""

import errno
import grp
import json
import os
import pwd
import shlex
import stat
import struct
import subprocess
import sys
import time

NAMES = (".claude", ".mcp.json", "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md", ".codex",
         ".cursor", ".cursorrules", ".agents", ".agent", "GEMINI.md", ".gemini")
HOME_NAMES = NAMES + (".claude.json",)
# kept by the agents but never loaded as instructions or code: chats, history, caches
DATA = {"projects", "sessions", "conversations", "file-history", "todos", "shell-snapshots", "logs", "cache",
        "statsig", "backups", "debug", "telemetry", "paste-cache", "archived_sessions", ".tmp", ".git"}
GIT = (".git/config", ".git/hooks")
LIMIT, SECONDS = 300000, 120  # entries looked at and time taken; past either the run stops (too big to check)

# NFSv4 ACE: type ALLOW; flag INHERIT_ONLY (not this file's), IDENTIFIER_GROUP; masks that change a file or folder
ALLOW, INHERIT_ONLY, IS_GROUP = 0, 0x8, 0x40
WRITE_MASK = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000  # write/add, append/subdir, delete child, delete,
#                                                               write ACL, write owner
# POSIX ACL entry tags (acl_ea_entry in system.posix_acl_access)
P_USER, P_GROUP = 0x02, 0x08


class Bad(Exception):
    pass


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
        self.chained, self.walked = set(), set()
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
                d = os.path.dirname(os.path.realpath(path))
                while not os.path.isdir(d) and os.path.dirname(d) != d:
                    d = os.path.dirname(d)
                self.chain(d)  # the folder its target would go in: only you may create it there
                return
            if e.errno == errno.ENOENT:
                return  # gone since it was listed
            raise Bad("%s can't be checked (%s)" % (path, e.strerror))
        real = os.path.realpath(path) if os.path.islink(path) else path  # walked from real folders: only links
        if not self.only_yours(path, st):
            raise Bad("%s can be changed by someone other than you" % path)
        if real != path:
            self.chain(os.path.dirname(real))  # a link elsewhere: the folders it lies in count too
        if not walk or not stat.S_ISDIR(st.st_mode) or real in self.walked:
            return
        self.walked.add(real)
        try:
            names = sorted(os.listdir(path))
        except OSError as e:
            raise Bad("%s can't be looked through (%s)" % (path, e.strerror))
        for n in names:
            if n not in DATA:
                self.entry(os.path.join(real, n))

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

    def commands_in(self, path, base):
        """Files that hooks and MCP servers in a settings or .mcp.json file run: each word of their command
        that names a file (bash tools/h.sh, ./server.py, ~/bin/x) is checked."""
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):  # quiet: not JSON the agent can use either
            return
        words = []

        def collect(v, key=""):
            if isinstance(v, dict):
                for k, x in v.items():
                    collect(x, k)
            elif isinstance(v, list):
                for x in v:
                    collect(x, key)
            elif isinstance(v, str) and key in ("command", "args"):
                try:
                    words.extend(shlex.split(v) if key == "command" else [v])
                except ValueError:
                    words.extend(v.split())

        collect(data)
        home = os.path.expanduser("~")
        for w in words:
            w = w.replace("${CLAUDE_PROJECT_DIR}", base).replace("$CLAUDE_PROJECT_DIR", base)
            w = os.path.expanduser(w.replace("${HOME}", home).replace("$HOME", home))
            p = w if os.path.isabs(w) else os.path.join(base, w)
            if ("/" in w or os.path.isfile(p)) and os.path.lexists(p):
                self.entry(p, walk=False)
                self.chain(os.path.dirname(os.path.realpath(p)))

    def run(self, cwd, extra=()):
        cwd = os.path.realpath(cwd)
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
            for g in GIT:
                p = os.path.join(d, g)
                if os.path.lexists(p):
                    self.entry(p)
            if os.path.isfile(os.path.join(d, ".git")):  # a worktree's .git is a file naming its repository
                self.entry(os.path.join(d, ".git"))
            up = os.path.dirname(d)
            if up == d:
                break
            d = up
        for n in HOME_NAMES:  # yours, read wherever the agent runs
            p = os.path.join(home, n)
            if os.path.lexists(p):
                self.entry(p, top=True)
        self.below(cwd)
        settings = [os.path.join(cwd, ".mcp.json"), os.path.join(home, ".claude.json")]
        for top in (cwd, home):
            for n in ("settings.json", "settings.local.json"):
                settings.append(os.path.join(top, ".claude", n))
        for p in settings:
            if os.path.isfile(p):
                self.commands_in(p, cwd)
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
