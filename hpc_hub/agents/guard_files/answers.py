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
                                    changed in place become proposals and are put back. notes: what couldn't be"""

import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import sys

MB = 1024 * 1024
MOST = 20 * MB  # of one file, and of all that is proposed: what HPC Hub fetches back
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
        raise No("it isn't a plain file" if look(at, name) and not stat.S_ISREG(look(at, name).st_mode)
                 else e.strerror)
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


def put(at, name, source, mode=0o600, was=None):
    """The file, written beside and renamed over what stands there. source: open for reading; was: its times and
    attributes (access lists among them). The name a folder that stood there has now, or ""."""
    new = beside()
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=at)
    try:
        with os.fdopen(fd, "wb") as f:
            for block in iter(lambda: source.read(MB), b""):
                f.write(block)
            f.flush()
            os.fchmod(fd, mode)
            for key, value in (was or {}).get("attrs", {}).items():
                try:
                    os.setxattr(fd, key, base64.b64decode(value))
                except OSError:  # quiet: this disk keeps it another way
                    pass
            if was:
                os.utime(fd, ns=tuple(was["times"]))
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


def git(root, *args):
    """git's output in the folder, or None. Its settings can't change on the way: after() asks for the same ones."""
    try:
        res = subprocess.run(["git", "-c", "core.fsmonitor=false"] + list(args), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, preexec_fn=lambda: os.fchdir(root),
                             env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except OSError:  # quiet: no git: not a repository to it
        return None
    return res.stdout if res.returncode == 0 else None


def git_settings(root):
    """What git goes by there (the files its settings name too), as one sum."""
    got = git(root, "config", "--list", "-z")
    return hashlib.sha256(got).hexdigest() if got is not None else ""


def changed(root):
    """{path: its two letters} of what differs from the last commit. Not in submodules: git would read their own
    settings, which lie where the agent works."""
    got = git(root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=all", "-z")
    out, items = {}, iter([os.fsdecode(x) for x in (got or b"").split(b"\0")])
    for item in items:
        if len(item) > 3:
            out[item[3:]] = item[:2]
            if item[0] in "RC":  # the name it had comes next
                old = next(items, "")
                if old and item[0] == "R":
                    out[old] = "D "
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
            "settings": git_settings(root) if is_git else "", "dirty": sorted(changed(root)) if is_git else []}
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
                            "times": [st.st_atime_ns, st.st_mtime_ns], "attrs": attributes(f.fileno())}
            to, name = way(hub, "snapshot/" + rel, make=True)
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
        self.hub, self.out = opened(hub_path), opened(out_path)
        with os.fdopen(os.open("before.json", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.hub), "rb") as f:
            self.was = json.loads(f.read().decode())
        self.notes, self.back, self.have, self.room = [], [], set(), MOST

    def note(self, text):
        if len(self.notes) < 50:
            self.notes.append(text)

    def propose(self, rel, at, name, one_name=True):
        """The agent's text for that file, for the person to look at. False: it couldn't be kept."""
        if rel in self.have:
            return True
        try:
            if len(self.have) >= FILES:
                raise No("there are over %d files" % FILES)
            data = read(at, name, self.room, one_name)
            write(self.hub, "proposed/" + rel, data)
        except (No, OSError) as e:
            self.note("What the agent proposed for %s is left out: %s." % (rel, e))
            return False
        self.room -= len(data)
        self.have.add(rel)
        return True

    def answer(self):
        if look(self.out, "answer.md") is None:
            return
        try:
            data = read(self.out, "answer.md", MOST // 4)
        except (No, OSError) as e:
            self.note("The agent's answer.md is left out: %s." % e)
            return
        if data.strip():
            write(self.hub, "answer.md", data)
            self.room -= len(data)

    def proposed(self):
        def walk(at, way_there, depth):
            fd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=at)
            try:
                names = sorted(os.listdir(fd))
            finally:
                os.close(fd)
            for n in names:
                rel, st = way_there + n, look(at, n)
                if st is None:
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    self.propose(rel, at, n)
                    continue
                if depth >= DEEPEST or len(self.notes) >= 50:
                    self.note("What the agent proposed in %s is left out." % rel)
                    continue
                try:
                    down = os.open(n, AT | os.O_NOFOLLOW, dir_fd=at)
                except OSError as e:
                    self.note("What the agent proposed in %s is left out: %s." % (rel, e.strerror))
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

    def put_back(self, at, name, source, mode, was, rel):
        kept = put(at, name, source, mode, was)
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
                snap, base = way(self.hub, "snapshot/" + rel)
                with plain(snap, base) as old:
                    now, st = look(at, file["name"]), None
                    if now is not None and stat.S_ISREG(now.st_mode):
                        with plain(at, file["name"], one_name=False) as f:
                            st = os.fstat(f.fileno())
                            fits = alike(f, old) and (st.st_ino == file["ino"] or st.st_nlink == 1)
                        if fits:
                            old = None
                        else:
                            self.propose(rel, at, file["name"], one_name=False)
                    if old:
                        old.seek(0)
                        self.put_back(at, file["name"], old, file["mode"], file, rel)
            except (No, OSError) as e:
                self.note("HPC Hub could not put %s back as it was: %s. Its text from before: %s" % (
                    rel, e, "snapshot/" + rel))
        for link in self.was["links"]:
            try:
                at = same(link["in"])
                now = look(at, link["name"])
                if now is not None and stat.S_ISLNK(now.st_mode) and os.readlink(link["name"], dir_fd=at) == link["to"]:
                    continue
                if now is not None and stat.S_ISREG(now.st_mode):
                    self.propose(rel, at, link["name"], one_name=False)
                self.link(at, link["name"], link["to"], link["name"])
            except (No, OSError) as e:
                self.note("HPC Hub could not put the link %s back: %s." % (link["name"], e))

    def link(self, at, name, to, rel):
        new = beside()
        os.symlink(to, new, dir_fd=at)
        try:
            kept = make_room(at, name)
            os.rename(new, name, src_dir_fd=at, dst_dir_fd=at)
        except BaseException:
            os.unlink(new, dir_fd=at)
            raise
        if kept:
            self.note("A folder stood in the place of %s: it is now %s." % (rel, kept))
        if rel not in self.back:
            self.back.append(rel)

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
        now = changed(root)
        skip = set(self.was["dirty"]) | {self.was["rel"]}
        new = [f for f in sorted(now) if f not in skip and not f.startswith(".hpc-hub/")]
        for rel in sorted(new, key=lambda f: now[f] != "??"):  # new ones go first: one may stand in another's way
            try:
                self.undo(root, rel, now[rel])
            except (No, OSError) as e:
                self.note("HPC Hub could not put %s back as it was: %s." % (rel, e))

    def undo(self, root, rel, code):
        if rel.endswith("/"):
            self.note("The agent made another repository, %s: it is still there." % rel)
            return
        at, name = way(root, rel, make=code != "??")
        now = look(at, name)
        kept = now is None or not stat.S_ISREG(now.st_mode) or self.propose(rel, at, name, one_name=False)
        if code == "??":
            if now is not None and kept:
                os.unlink(name, dir_fd=at)
                self.back.append(rel)
            return
        entry = (git(root, "ls-tree", "-z", "HEAD", "--", rel) or b"").split(b"\t")[0].split()
        old = git(root, "cat-file", "blob", os.fsdecode(entry[2])) if len(entry) == 3 and entry[1] == b"blob" else None
        if old is None:
            return
        if entry[0] == b"120000":
            self.link(at, name, os.fsdecode(old), rel)
            return
        if len(old) <= MOST:
            write(self.hub, "snapshot/" + rel, old)
        mask = os.umask(0)
        os.umask(mask)
        mode = stat.S_IMODE(now.st_mode) & 0o777 if now is not None and stat.S_ISREG(now.st_mode) else 0o666 & ~mask
        mode = mode | (mode & 0o444) >> 2 if entry[0] == b"100755" else mode & ~0o111
        self.put_back(at, name, io.BytesIO(old), mode, None, rel)

    def run(self):
        for step in (self.answer, self.proposed, self.others, self.asked):  # a link the agent made goes first
            try:
                step()
            except (No, OSError, ValueError, RecursionError) as e:
                self.note("HPC Hub could not finish what it does after the agent: %s." % e)
        texts = lambda lines: "".join(  # noqa: E731
            x.replace("\n", " ") + "\n" for x in lines).encode("utf-8", "surrogateescape")
        if self.back:
            write(self.hub, "put_back", texts(self.back))
        if self.notes:
            write(self.hub, "notes", texts(self.notes))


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
        else:
            After(*argv[2:]).run()
    except (No, OSError, ValueError) as e:
        sys.stderr.write("HPC Hub: %s: %s.\n" % (" ".join(argv[1:2] + argv[3:4]), e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
