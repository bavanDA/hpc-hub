"""Runs on the cluster (python3 3.6+) for HPC Hub's scripts, before and after an agent that nobody watches. The agent
has one folder of its own for its answer and what it proposes. HPC Hub's own files (the script, its state, logs,
prompts, the files as they were) lie elsewhere, where no agent writes; what the agent leaves comes over through here.

From the agent's folder only plain files are taken: opened without following a link, one name each, up to a size.
A file of yours is written only in a folder that is still the same one as before the run, as a new file beside it that
is then renamed over it: a link that stands there is replaced, never written through.

python3 -I answers.py take <agent's folder> <name> <file> [bytes]   the agent's file as HPC Hub's file; exit 1: none
python3 -I answers.py mark <folder> <file>                          keeps which folder it is
python3 -I answers.py give <that file> <file> <name>                HPC Hub's file into that folder; exit 1: not done
python3 -I answers.py before <HPC Hub's folder> <root> <file> <its path below root>   a code ask: the file as it is
python3 -I answers.py after <HPC Hub's folder> <agent's folder>     its answer and proposals are taken; files the agent
                                    changed in place become proposals and are put back. notes: what couldn't be
python3 -I answers.py then <HPC Hub's folder>   the agent was asked to stop and still runs: how the files stand now.
                                    What changes from here on may be yours: after leaves it, and names it in left"""

import base64
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys

MB = 1024 * 1024
MOST = 20 * MB  # of one file, of all that is proposed, and of the texts from before: HPC Hub fetches both back
FILES, DEEPEST = 2000, 60
AT = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY  # a folder one may pass through but not list counts too


class No(Exception):
    """Why something isn't taken or put back."""


def opened(path):
    """A folder, by a path no agent can change."""
    return os.open(path, AT | os.O_NOFOLLOW)


def way(folder, rel, make=False):
    """(the folder the last part of rel is in, its name), from an open folder, never through a link."""
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts) or "\0" in rel or len(parts) > DEEPEST:
        raise No("its path isn't one below the folder")
    at = os.dup(folder)
    for p in parts[:-1]:
        try:
            if make:
                try:
                    os.mkdir(p, 0o777, dir_fd=at)
                except FileExistsError:  # quiet: that is what is wanted; a link there fails below
                    pass
            down = os.open(p, AT | os.O_NOFOLLOW, dir_fd=at)
        finally:
            os.close(at)
        at = down
    return at, parts[-1]


def look(at, name):
    try:
        return os.lstat(name, dir_fd=at)
    except OSError:  # quiet: nothing there
        return None


def plain(at, name, one_name=True):
    """The plain file, open for reading. A pipe or device is never waited for."""
    try:
        f = os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=at), "rb")
    except OSError as e:
        there = look(at, name)  # once: a process the agent left may take it away in between
        raise No("it isn't a plain file" if there and not stat.S_ISREG(there.st_mode) else e.strerror)
    st = os.fstat(f.fileno())
    if not stat.S_ISREG(st.st_mode) or one_name and st.st_nlink != 1:
        f.close()
        raise No("it isn't a plain file" if not stat.S_ISREG(st.st_mode) else "it has another name elsewhere")
    return f


def read(at, name, most, one_name=True):
    with plain(at, name, one_name) as f:
        data = f.read(most + 1)
    if len(data) > most:
        raise No("it is over %d MB" % (most // MB) if most >= MB else "it is over %d bytes" % most)
    return data


def beside():
    return ".hpchub-" + os.urandom(8).hex()


def make_room(at, name):
    """A folder that stands where a file goes is kept under another name, which is given back."""
    st = look(at, name)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return ""
    kept = "%s.%s" % (name[:200], os.urandom(4).hex())
    os.rename(name, kept, src_dir_fd=at, dst_dir_fd=at)
    return kept


def seen(st):
    """What a look at a file said, to tell whether it is still the same file with the same text."""
    return None if st is None else [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_mode]


def put(at, name, source, mode=0o600, was=None, now=()):
    """The file, written beside and renamed over what stands there. source: open for reading; was: its group, times and
    attributes (access lists among them); now: what seen() said of what stands there, when nothing else may be
    replaced. The name a folder that stood there has now, or ""."""
    was, new = was or {}, beside()
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=at)
    try:
        with os.fdopen(fd, "wb") as f:
            for block in iter(lambda: source.read(MB), b""):
                f.write(block)
            f.flush()
            shared = True
            if "gid" in was and os.fstat(fd).st_gid != was["gid"]:
                try:
                    os.fchown(fd, -1, was["gid"])
                except OSError:  # quiet: not a group of yours any more: then the one it has now gets no rights
                    shared = False
            os.fchmod(fd, mode if shared else mode & ~0o2070)
            for key, value in was.get("attrs", {}).items():
                try:
                    if shared or key.startswith("user."):
                        os.setxattr(fd, key, base64.b64decode(value))
                except OSError:  # quiet: this disk keeps it another way
                    pass
            if "times" in was:
                os.utime(fd, ns=tuple(was["times"]))
        if now != () and seen(look(at, name)) != now:
            raise No("it was changed again in this moment")
        kept = make_room(at, name)
        os.rename(new, name, src_dir_fd=at, dst_dir_fd=at)
    except BaseException:
        os.unlink(new, dir_fd=at)
        raise
    return kept


def mark(path):
    st = os.stat(path)
    return {"path": os.path.realpath(path), "dev": st.st_dev, "ino": st.st_ino}


def same(marked):
    """That folder, open; No when another one, or a link to another one, stands at its path now."""
    try:
        at = opened(marked["path"])
    except OSError:
        raise No("its folder isn't there any more")
    st = os.fstat(at)
    if (st.st_dev, st.st_ino) != (marked["dev"], marked["ino"]):
        os.close(at)
        raise No("its folder isn't the one it was")
    return at


def write(hub, rel, data):
    at, name = way(hub, rel, make=True)
    try:
        put(at, name, io.BytesIO(data))
    finally:
        os.close(at)


def git(root, *args, given=b""):
    """git's output in the folder, or None. Only commands that never open a file you work on (ls-files, ls-tree,
    cat-file, check-attr, rev-parse, config): for one that does, like status, git starts the programs its settings name
    (filters). after() asks for the same settings as before too."""
    try:
        res = subprocess.run(["git", "-c", "core.fsmonitor=false"] + list(args), input=given,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, preexec_fn=lambda: os.fchdir(root),
                             env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
                                      GIT_NO_REPLACE_OBJECTS="1"))
    except OSError:  # quiet: no git: not a repository to it
        return None
    return res.stdout if res.returncode == 0 else None


def git_settings(root):
    """What git goes by there (the files its settings name too), as one sum."""
    got = git(root, "config", "--list", "-z")
    return hashlib.sha256(got).hexdigest() if got is not None else ""


def paths(got):
    return [os.fsdecode(x) for x in (got or b"").split(b"\0") if x]


def head(root):
    return os.fsdecode((git(root, "rev-parse", "-q", "--verify", "HEAD") or b"").strip())


def untracked(root):
    return paths(git(root, "ls-files", "-o", "--exclude-standard", "-z"))


def blob(size, sha):
    """The sum git names a file's text by, with its size already in it."""
    return hashlib.new("sha1" if len(sha) == 40 else "sha256", b"blob %d\0" % size)


def is_blob(f, size, sha):
    total = blob(size, sha)
    for block in iter(lambda: f.read(MB), b""):
        total.update(block)
    return total.hexdigest() == sha


ENTRY = re.compile(rb"(\d+) ([0-9a-f]+) (\d)\t([^\0]+)\0  ctime: \d+:\d+\n  mtime: (\d+):(\d+)\n"
                   rb"  dev: \d+\tino: (\d+)\n  uid: \d+\tgid: \d+\n  size: (\d+)\tflags: \w+\n")


def committed(root):
    """{path: (its mode, its sum)} in the last commit."""
    out = {}
    for line in (git(root, "ls-tree", "-r", "-z", "--full-tree", "HEAD") or b"").split(b"\0"):
        info, _, path = line.partition(b"\t")
        if path and info.split()[1] == b"blob":
            out[os.fsdecode(path)] = (info.split()[0].decode(), info.split()[2].decode())
    return out


def ignored(root):
    """What .gitignore leaves out: files, and whole folders (with / at the end)."""
    got = git(root, "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z") or b""
    # a folder with nothing but such files in it is named too, though a new file there isn't left out
    whole = b"".join(x + b"\0" for x in got.split(b"\0") if x.endswith(b"/"))
    folders = set(paths(git(root, "check-ignore", "-z", "--stdin", given=whole))) if whole else set()
    return sorted(folders) + [p for p in paths(got) if not p.endswith("/") and not below(p, folders)]


def below(path, folders):
    parts = path.split("/")
    return any("/".join(parts[:i]) + "/" in folders for i in range(1, len(parts)))


def in_another_form(root, names):
    """Those of the files that git changes on the way to and from the commit, by a program or an attribute."""
    got = git(root, "check-attr", "-z", "--stdin", "filter", "ident", "working-tree-encoding",
              given=b"".join(os.fsencode(p) + b"\0" for p in names)) or b""
    if b"\0" in got:
        items = [os.fsdecode(x) for x in got.split(b"\0")[:-1]]
        rows = zip(items[::3], items[2::3])
    else:  # a git before 1.8.5: "path: attribute: value" lines
        rows = [(x.split(": ")[0], x.split(": ")[-1]) for x in os.fsdecode(got).splitlines()]
    return {path for path, value in rows if value not in ("unspecified", "unset")}


def clean_files(hub, root):
    """{path: what it was} of the files that are as in the last commit: read from git's own list, which has each file's
    size and times, so no file is given to git. Those whose text git keeps in another form (a filter, line ends) are
    copied to kept/ in HPC Hub's folder, as they can't be made again from the commit without that program."""
    last = committed(root)
    folder = os.fsdecode((git(root, "rev-parse", "--git-dir") or b"").strip(b"\n"))
    try:
        written = os.stat(os.path.join(folder, "index"), dir_fd=root).st_mtime_ns
    except OSError:  # quiet: no list yet: then no file of it either
        return {}
    files, sure = {}, set()
    for mode, sha, _, path, sec, ns, ino, size in ENTRY.findall(git(root, "ls-files", "-s", "--debug", "-z") or b""):
        path = os.fsdecode(path)
        st = look(root, path)
        if last.get(path) != (mode.decode(), sha.decode()) or st is None or not (
                stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            continue
        files[path] = {"sha": sha.decode(), "seen": seen(st), "gid": st.st_gid}
        if stat.S_ISLNK(st.st_mode):
            files[path]["to"] = os.readlink(path, dir_fd=root)
        now = divmod(st.st_mtime_ns, 10 ** 9)
        if (now[0], int(ino), int(size)) == (int(sec), st.st_ino & 0xffffffff, st.st_size & 0xffffffff) \
                and int(ns) in (0, now[1]) and st.st_mtime_ns < written:
            sure.add(path)
    if not files:
        return {}
    shas = "".join(f["sha"] + "\n" for f in files.values()).encode()
    sizes = [x.split()[-1] for x in (git(root, "cat-file", "--batch-check", given=shas) or b"").splitlines()]
    formed = in_another_form(root, files)
    out, room = {}, 5 * MOST
    for (path, was), size in zip(files.items(), sizes):
        if "to" in was and not is_blob(io.BytesIO(os.fsencode(was["to"])), len(os.fsencode(was["to"])), was["sha"]):
            continue
        own = str(was["seen"][0]).encode() == size and path not in formed
        if "to" not in was and not (own and path in sure):
            try:
                with plain(root, path, one_name=False) as f:
                    if own or path not in sure:  # its times say nothing: its text does
                        if not is_blob(f, was["seen"][0], was["sha"]):
                            continue  # yours, not committed yet
                    elif was["seen"][0] <= min(MOST, room):
                        write(hub, "kept/%d" % len(out), f.read())
                        was["kept"] = len(out)
                        room -= was["seen"][0]
                    else:
                        was["kept"] = -1
            except (No, OSError):  # quiet: not one that can be read: left alone
                continue
        out[path] = was
    return out


def attributes(fd):
    out = {}
    for key in os.listxattr(fd) if hasattr(os, "listxattr") else []:
        if key.startswith("user.") or key in ("system.posix_acl_access", "system.nfs4_acl"):
            out[key] = base64.b64encode(os.getxattr(fd, key)).decode()
    return out


def before(hub_path, root_path, path, rel):
    hub, root = opened(hub_path), os.open(root_path, AT)
    is_git = (git(root, "rev-parse", "--is-inside-work-tree") or b"").strip() == b"true"
    kept = {"root": mark(root_path), "rel": rel, "git": is_git, "links": [], "file": None,
            "settings": git_settings(root) if is_git else "", "head": head(root) if is_git else "",
            "files": clean_files(hub, root) if is_git else {}, "untracked": untracked(root) if is_git else [],
            "ignored": ignored(root) if is_git else [], "listed": paths(git(root, "ls-files", "-z")) if is_git else []}
    for _ in range(40):  # the file may be a link to it, or to another link
        if not os.path.islink(path):
            break
        folder, to = mark(os.path.dirname(path)), os.readlink(path)
        kept["links"].append({"in": folder, "name": os.path.basename(path), "to": to})
        path = os.path.join(folder["path"], to)
    if os.path.isfile(path):
        folder = mark(os.path.dirname(path))
        name = os.path.basename(path)
        at = same(folder)
        with plain(at, name, one_name=False) as f:
            st = os.fstat(f.fileno())
            kept["file"] = {"in": folder, "name": name, "mode": stat.S_IMODE(st.st_mode), "ino": st.st_ino,
                            "gid": st.st_gid, "times": [st.st_atime_ns, st.st_mtime_ns], "size": st.st_size,
                            "attrs": attributes(f.fileno()),
                            # one over the limit isn't fetched back: snapshot/ is
                            "kept": ("snapshot/" if st.st_size <= MOST else "large/") + rel}
            to, name = way(hub, kept["file"]["kept"], make=True)
            put(to, name, f)
    write(hub, "before.json", json.dumps(kept).encode())


def alike(f, g):
    while True:
        a, b = f.read(MB), g.read(MB)
        if a != b:
            return False
        if not a:
            return True


class After:
    def __init__(self, hub_path, out_path):
        self.hub, self.out, self.out_path = opened(hub_path), None, out_path
        with os.fdopen(os.open("before.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.hub), "rb") as f:
            self.was = json.loads(f.read().decode())
        self.notes, self.back, self.have, self.room = [], [], set(), MOST
        self.stays, self.more, self.real = [], 0, {"": True}
        file = self.was["file"]  # the texts from before have as much room again
        self.before = MOST - (file["size"] if file and file["size"] <= MOST else 0)
        self.then, self.later = None, []
        if look(self.hub, "then.json"):
            try:
                self.then = json.loads(read(self.hub, "then.json", 10 * MOST).decode())
            except (No, ValueError):  # quiet: it isn't known how they stood: then each counts as changed since
                self.then = {}

    def note(self, text):
        self.more += len(self.notes) >= 50
        if len(self.notes) < 50:
            self.notes.append(text)

    def keep(self, rel, at, name, one_name=False):
        """The text that stands there, kept for the person to look at. What seen() said of the file it was read from:
        only while it is still that one may something else take its place. No, OSError: it couldn't be kept."""
        with plain(at, name, one_name) as f:
            now, data = seen(os.fstat(f.fileno())), f.read(self.room + 1)
        if len(data) > self.room:
            raise No("the texts to keep are over %d MB" % (MOST // MB))
        if rel in self.have:  # it proposed a text for this file too
            folder, base = way(self.hub, "proposed/" + rel)
            if read(folder, base, MOST) != data:
                write(self.hub, "changed/" + rel, data)
                self.note("The agent also changed %s itself, to another text than it proposed. That one is kept on "
                          "the cluster, in this ask's folder below ~/.hpc-hub/asks: changed/%s" % (rel, rel))
            return now
        if len(self.have) >= FILES:
            raise No("there are over %d files" % FILES)
        write(self.hub, "proposed/" + rel, data)
        self.room -= len(data)
        self.have.add(rel)
        return now

    def propose(self, rel, at, name):
        try:
            self.keep(rel, at, name, one_name=True)
        except (No, OSError) as e:
            self.note("What the agent proposed for %s is left out: %s." % (rel, e))

    def left(self, rel, why):
        self.stays.append("HPC Hub could not put %s back, so it is as the agent left it: %s." % (rel, why))

    def since(self, rel, now, was=None, key=None):
        """Did it change after the agent was asked to stop and still ran? Then it is left as it is."""
        return self.then is not None and seen(now) != self.then.get(key or rel, was)

    def stand(self):
        """How the asked file, the links to it and the others stand, where that isn't as before the run."""
        out, file, files = {}, self.was["file"], self.was["files"]
        at = [(self.was["rel"], file)] if file else []
        for key, x in at + [("/%d" % i, link) for i, link in enumerate(self.was["links"])]:
            try:
                out[key] = seen(look(same(x["in"]), x["name"]))
            except No:  # quiet: its folder is gone
                out[key] = None
        if self.was["git"]:
            root = same(self.was["root"])
            if git_settings(root) == self.was["settings"]:
                for rel in list(files) + [rel for rel, _ in self.fresh(root, committed(root))]:
                    now = seen(self.there(root, rel))
                    if rel != self.was["rel"] and now != files.get(rel, {}).get("seen"):
                        out[rel] = now
        write(self.hub, "then.json", json.dumps(out).encode())

    def its_folder(self):
        """Its answer and proposals. Without them the files are still put back."""
        try:
            self.out = opened(self.out_path)
        except OSError:
            self.note("The agent's answer is left out: its own folder isn't a folder any more.")
            return
        self.answer()
        self.proposed()

    def answer(self):
        if look(self.out, "answer.md") is None:
            return
        try:
            data = read(self.out, "answer.md", MOST // 4)
            if data.strip():
                write(self.hub, "answer.md", data)
                self.room -= len(data)
        except (No, OSError) as e:
            self.note("The agent's answer.md is left out: %s." % e)

    def proposed(self):
        def walk(at, way_there, depth):
            try:
                fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=at)
                try:
                    names = sorted(os.listdir(fd))
                finally:
                    os.close(fd)
            except OSError as e:
                self.note("What the agent proposed in %s is left out: %s." % (way_there or "proposed", e.strerror))
                return
            for n in names:
                rel, st = way_there + n, look(at, n)
                if st is None:
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    self.propose(rel, at, n)
                    continue
                if depth >= DEEPEST or len(self.notes) >= 50:
                    self.note("What the agent proposed in %s/ is left out." % rel)
                    continue
                try:
                    down = os.open(n, AT | os.O_NOFOLLOW, dir_fd=at)
                except OSError as e:
                    self.note("What the agent proposed in %s/ is left out: %s." % (rel, e.strerror))
                    continue
                try:
                    walk(down, rel + "/", depth + 1)
                finally:
                    os.close(down)
        st = look(self.out, "proposed")
        if st is None:
            return
        try:
            top = os.open("proposed", AT | os.O_NOFOLLOW, dir_fd=self.out)
        except OSError:
            self.note("What the agent proposed is left out: proposed isn't a folder.")
            return
        walk(top, "", 0)
        os.close(top)

    def put_back(self, at, name, source, mode, was, rel, now):
        kept = put(at, name, source, mode, was, now)
        if kept:
            self.note("A folder stood in the place of %s: it is now %s." % (rel, kept))
        self.back.append(rel)

    def folder_of(self, rel, marked):
        """The asked file's folder. Where the agent moved it away: that place again, below the root as it was."""
        try:
            return same(marked)
        except No:
            root = self.was["root"]
            if os.path.normpath(os.path.join(root["path"], os.path.dirname(rel))) != marked["path"]:
                raise
            return way(same(root), rel, make=True)[0]

    def asked(self):
        """The asked file and the links that lead to it, as they were."""
        rel, file = self.was["rel"], self.was["file"]
        if file:
            try:
                at = self.folder_of(rel, file["in"])
                snap, base = way(self.hub, file["kept"])
                with plain(snap, base) as old:
                    now, fits = look(at, file["name"]), False
                    was = seen(now)
                    if now is not None and stat.S_ISREG(now.st_mode):
                        with plain(at, file["name"], one_name=False) as f:
                            st = os.fstat(f.fileno())
                            fits = alike(f, old) and (st.st_ino == file["ino"] or st.st_nlink == 1)
                    if not fits and self.since(rel, now):
                        self.later.append(rel)
                    elif not fits:
                        if now is not None and stat.S_ISREG(now.st_mode):
                            was = self.keep(rel, at, file["name"])
                        old.seek(0)
                        self.put_back(at, file["name"], old, file["mode"], file, rel, was)
            except (No, OSError) as e:
                self.left(rel, "%s. Its text from before is on the cluster, in this ask's folder below "
                          "~/.hpc-hub/asks: %s" % (e, file["kept"]))
        for i, link in enumerate(self.was["links"]):
            try:
                at = same(link["in"])
                now = look(at, link["name"])
                if now is not None and stat.S_ISLNK(now.st_mode) and os.readlink(link["name"], dir_fd=at) == link["to"]:
                    continue
                if self.since(link["name"], now, key="/%d" % i):
                    self.later.append(link["name"])
                    continue
                was = seen(now)
                if now is not None and stat.S_ISREG(now.st_mode):
                    was = self.keep(rel, at, link["name"])
                self.link(at, link["name"], link["to"], link["name"], was)
            except (No, OSError) as e:
                self.left("the link " + link["name"], e)

    def link(self, at, name, to, rel, now):
        new = beside()
        os.symlink(to, new, dir_fd=at)
        try:
            if seen(look(at, name)) != now:
                raise No("it was changed again in this moment")
            kept = make_room(at, name)
            os.rename(new, name, src_dir_fd=at, dst_dir_fd=at)
        except BaseException:
            os.unlink(new, dir_fd=at)
            raise
        if kept:
            self.note("A folder stood in the place of %s: it is now %s." % (rel, kept))
        if rel not in self.back:
            self.back.append(rel)

    def fresh(self, root, last):
        """(file, is it in git's list) of those that weren't there before."""
        listed, hidden = paths(git(root, "ls-files", "-z")), set(self.was["ignored"])
        known = set(self.was["listed"]) | set(self.was["untracked"]) | hidden | {self.was["rel"]}
        return [(rel, rel in listed) for rel in untracked(root) + [f for f in listed if f not in last]
                if rel not in known and not rel.startswith(".hpc-hub/") and not below(rel, hidden)]

    def others(self):
        """Other files in a git repository, only ones that were clean before (so the last commit is what they were)."""
        if not self.was["git"]:
            return
        try:
            root = same(self.was["root"])
        except No as e:
            self.note("HPC Hub did not look for files the agent changed: %s." % e)
            return
        if git_settings(root) != self.was["settings"]:
            self.note("git's settings for this folder changed during the run, so HPC Hub did not ask git which files "
                      "the agent changed. Look at them yourself before you use git there.")
            return
        last = committed(root)
        for rel, listed in self.fresh(root, last):  # first: one may stand in another's way
            self.step(self.new, root, rel, listed)
        for rel, was in self.was["files"].items():
            if rel != self.was["rel"] and seen(self.there(root, rel)) != was["seen"]:
                self.step(self.undo, root, rel, was, last.get(rel))
        if not self.stays:  # else they may be all there is of a file
            for rel, was in self.was["files"].items():
                if was.get("kept", -1) >= 0:
                    folder, name = way(self.hub, "kept/%d" % was["kept"])
                    os.unlink(name, dir_fd=folder)
                    os.close(folder)

    def step(self, what, root, rel, *more):
        try:
            what(root, rel, *more)
        except (No, OSError) as e:
            if what == self.new:
                self.stays.append("The agent made %s, and it is still there: %s." % (rel, e))
            else:
                self.left(rel, e)

    def there(self, root, rel):
        """A look at the file, nothing when a folder on the way to it is a link by now."""
        folder = rel.rpartition("/")[0]
        if folder not in self.real:
            st = self.there(root, folder)
            self.real[folder] = st is not None and stat.S_ISDIR(st.st_mode)
        return look(root, rel) if self.real[folder] else None

    def new(self, root, rel, listed):
        """A file that wasn't there before. One the agent gave to git (git add) is shown too, and stays."""
        if rel.endswith("/"):
            self.note("The agent made another repository, %s: it is still there." % rel)
            return
        at, name = way(root, rel)
        now = look(at, name)
        if not listed and self.since(rel, now):
            self.later.append(rel)
            return
        was = self.keep(rel, at, name) if now is not None and stat.S_ISREG(now.st_mode) else seen(now)
        if now is None or listed:
            return
        if seen(look(at, name)) != was:
            raise No("it was changed again in this moment")
        os.unlink(name, dir_fd=at)
        self.back.append(rel)

    def undo(self, root, rel, was, entry):
        """A file that was as in the last commit, by what was kept of it before."""
        now = self.there(root, rel)
        is_file = now is not None and stat.S_ISREG(now.st_mode)
        if entry is None or entry[1] != was["sha"]:  # a commit or a pull during the run, by you or the agent
            if entry is None and now is None:
                return
            if entry and is_file:
                at, name = way(root, rel)
                with plain(at, name, one_name=False) as f:
                    if is_blob(f, now.st_size, entry[1]):
                        return
            raise No("the last commit has another version of it than before the run")
        if "to" in was:
            if now is not None and stat.S_ISLNK(now.st_mode) and os.readlink(rel, dir_fd=root) == was["to"]:
                return
            if self.since(rel, now, was["seen"]):
                self.later.append(rel)
                return
            at, name = way(root, rel, make=True)
            self.link(at, name, was["to"], rel, self.keep(rel, at, name) if is_file else seen(now))
            return
        size, mode, old = was["seen"][0], stat.S_IMODE(was["seen"][4]), None
        if was.get("kept", 0) >= 0:
            if "kept" in was:
                folder, base = way(self.hub, "kept/%d" % was["kept"])
                old = read(folder, base, MOST)
            else:
                old = git(root, "cat-file", "blob", was["sha"])
                if old is None or not is_blob(io.BytesIO(old), len(old), was["sha"]):
                    raise No("git could not say what it was")
        later = self.since(rel, now, was["seen"])
        at, name = way(root, rel, make=not later) if is_file or not later else (None, "")
        same_text = attrs = None
        if is_file:
            with plain(at, name, one_name=False) as f:
                same_text = old is not None and now.st_size == size and alike(f, io.BytesIO(old))
                if now.st_mode == was["seen"][4]:
                    attrs = attributes(f.fileno())
            if same_text and now.st_mode == was["seen"][4] and (now.st_ino == was["seen"][3] or now.st_nlink == 1):
                return  # written again, with the same text
        if not same_text and size > self.before:
            raise No("the texts to keep are over %d MB" % (MOST // MB))
        now = self.keep(rel, at, name) if is_file and not same_text and not later else seen(now)
        if old is None:
            raise No("git's filter makes another text of it, and it was too large to keep as it was")
        if not same_text:
            write(self.hub, "snapshot/" + rel, old)
            self.before -= size
        if later:
            self.later.append(rel)
            return
        self.put_back(at, name, io.BytesIO(old), mode, {"gid": was["gid"], "attrs": attrs or {}}, rel, now)

    def run(self):
        for step in (self.its_folder, self.others, self.asked):  # a link the agent made goes first
            try:
                step()
            except (No, OSError, ValueError, RecursionError) as e:
                self.note("HPC Hub could not finish what it does after the agent: %s." % e)
        texts = lambda lines: "".join(  # noqa: E731
            x.replace("\n", " ") + "\n" for x in lines).encode("utf-8", "surrogateescape")
        if self.back:
            write(self.hub, "put_back", texts(self.back))
        if self.later:
            write(self.hub, "left", texts(self.later))
        notes = self.stays[:200] + self.notes
        more = self.more + len(self.stays[200:])
        if more:
            notes.append("%d more like these." % more)
        if notes:
            write(self.hub, "notes", texts(notes))


def take(out, name, to, most=MOST):
    """The agent's file as HPC Hub's own."""
    folder, base = os.path.split(to)
    try:
        at, last = way(opened(out), name)
    except OSError:  # quiet: the folder it would be in isn't one: nothing left there
        return 1
    if look(at, last) is None:
        return 1
    put(opened(os.path.realpath(folder)), base, io.BytesIO(read(at, last, int(most))))
    return 0


def give(marked, source, name):
    with open(marked) as f:
        at = same(json.load(f))
    with open(source, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        if size > MOST:  # a log: its end
            f.seek(size - MOST)
        put(at, name, f)
    return 0


def main(argv):
    try:
        if argv[1] == "take":
            return take(*argv[2:])
        if argv[1] == "mark":
            folder, name = os.path.split(argv[3])
            put(opened(os.path.realpath(folder)), name, io.BytesIO(json.dumps(mark(argv[2])).encode()))
        elif argv[1] == "give":
            return give(*argv[2:])
        elif argv[1] == "before":
            before(*argv[2:])
        elif argv[1] == "then":
            After(argv[2], "").stand()
        else:
            After(*argv[2:]).run()
    except (No, OSError, ValueError) as e:
        sys.stderr.write("HPC Hub: %s: %s.\n" % (" ".join(argv[1:2] + argv[3:4]), e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
