"""The copy job's file lists for rsync --files-from, made on the cluster from files.list0 and the plan's rules, and
the check of what arrived. Files changed in the last 30 minutes wait: a job is probably still writing them.
Standard library and old Python 3 only. python3 -I listfilter.py SCRATCH DIR NOW DEST HOME_DEST, then after the copy
check SCRATCH DIR DEST HOME_DEST, and after the second one result SCRATCH DIR DEST HOME_DEST VERIFIED"""

import errno
import fnmatch
import json
import os
import re
import stat
import sys

SEP = "\x1f"
BUSY_SECONDS = 1800
DEPTH = 3
NOTES = "BACKUP-NOTES.md"
LISTED = 500  # names of a kind in a result; its count beside it is of all


def folder_of(path):
    """Same as summarize.folder_of: the first DEPTH levels; a repository's .git goes with the repository."""
    parts = path.split("/")[:-1]
    if ".git" in parts:
        parts = parts[:parts.index(".git")]
    return "/".join(parts[:DEPTH]) or "."


def rule_for(rules, folder, cls, name):
    """A pattern for this folder and name first, then the rule for this kind of file in it."""
    for r in rules:
        if r.get("glob") and r["folder"] == folder and fnmatch.fnmatchcase(name, r["glob"]):
            return r
    for r in rules:
        if not r.get("glob") and r["folder"] == folder and r.get("class") == cls:
            return r
    return None


def records(path):
    with open(path, "rb") as fh:
        data = fh.read()
    for rec in data.split(b"\0"):
        if rec:
            f = os.fsdecode(rec).split(SEP, 5)
            if len(f) == 6:
                yield f


def picked(out):
    """What the scan found and the plan keeps: {project, home: [(path, size, mtime)]}."""
    with open(os.path.join(out, "rules.json")) as fh:
        plan = json.load(fh)
    rules, horizon, scope = plan["rules"], plan["horizon"], plan["scope"]
    chosen = {"project": [], "home": []}
    newest = {}  # rule index -> [(mtime, path, size, to)] left out, of which the newest n go anyway
    for cls, size, left, mtime, kind, path in records(os.path.join(out, "files.list0")):
        if scope == "at_risk" and (left == "" or int(left) > horizon):
            continue
        r = rule_for(rules, folder_of(path), cls, os.path.basename(path))
        if r is None:
            continue
        if r["keep"]:
            chosen[r.get("to", "project")].append((path, int(size), int(mtime)))
        elif r.get("except_newest"):
            newest.setdefault(rules.index(r), []).append((int(mtime), path, int(size), r.get("to", "project")))
    for i, files in newest.items():
        for mtime, path, size, to in sorted(files, reverse=True)[:rules[i]["except_newest"]]:
            chosen[to].append((path, size, mtime))
    return chosen


def write_names(path, names):
    """A list for rsync --files-from --from0. / before each: rsync passes over a name that begins with # or ; and
    drops that /. With ./ it would also give the from-scratch folder itself scratch's mode."""
    with open(path, "wb") as fh:
        for name in names:
            fh.write(b"/" + os.fsencode(name) + b"\0")


def read_names(path):
    with open(path, "rb") as fh:
        return [os.fsdecode(n[1:] if n.startswith(b"/") else n) for n in fh.read().split(b"\0") if n]


def look(path):
    """(lstat, ""), or (None, "") when it isn't there, or (None, why) when nobody can say: a closed folder, a disk that
    doesn't answer."""
    try:
        return os.lstat(path), ""
    except OSError as e:
        return None, "" if e.errno in (errno.ENOENT, errno.ENOTDIR) else f"{e.strerror} ({e.errno})"


def stop(out, why):
    """End the job as failed; its script says why."""
    with open(os.path.join(out, "list.why"), "w") as fh:
        fh.write(why)
    sys.exit(1)


def stop_without(scratch, out, any_there):
    """All of the files are gone at once: that is a disk that isn't there, not a copy that is done."""
    if not os.path.isdir(scratch):
        stop(out, f"{scratch} can not be opened now, so nothing is known about its files. Try again later.")
    if not any_there:
        stop(out, f"None of the files that the scan found are in {scratch} now. Check scratch again.")


def some(kind, found):
    """found as a result has it: the first names, and how many there are."""
    return {kind: found[:LISTED], f"{kind}_count": len(found)}


def copied_before(scratch, dest):
    """Whether dest's notes tell of an earlier copy from this scratch."""
    try:
        with open(os.path.join(dest, NOTES), "rb") as fh:
            return any(line.rstrip(b"\n").endswith(b" from " + os.fsencode(scratch)) for line in fh)
    except OSError:  # quiet: no notes, no earlier copy
        return False


def main(scratch, out, now, dest="", home=""):
    chosen = picked(out)
    with open(os.path.join(out, "rules.json")) as fh:
        plan_hash = json.load(fh)["hash"]
    totals = {"files": 0, "bytes": 0}
    busy, gone, unread, first_time = [], [], [], 0
    before = bool(dest) and copied_before(scratch, dest)
    for to, name, there in (("project", "copy.list0", dest), ("home", "copy-home.list0", home)):
        names = []
        for path, size, _ in sorted(chosen[to]):
            st, why = look(os.path.join(scratch, path))
            if why:  # it stays in the list: it may open until the copy, and else rsync says why too
                unread.append({"path": path, "why": why})
            elif st is None:
                gone.append(path)
                continue
            elif now - st.st_mtime < BUSY_SECONDS:
                busy.append(path)
                continue
            names.append(path)
            totals["files"] += 1
            totals["bytes"] += size
            if before and there and path[0] in "#;" and look(os.path.join(there, path)) == (None, ""):
                first_time += 1
        write_names(os.path.join(out, name), names)
    if gone:
        stop_without(scratch, out, totals["files"] or busy)
    write_names(os.path.join(out, "busy.list0"), busy)
    with open(os.path.join(out, "filter.json"), "w") as fh:
        json.dump(dict(totals, hash=plan_hash, first_time=first_time, **some("busy", busy), **some("gone", gone),
                       **some("unread", unread)), fh)


def same(src, dst, a, b):
    """Whether b, dst's lstat, is a's file as rsync --update leaves it: a newer file in project is yours."""
    if b is None or stat.S_IFMT(a.st_mode) != stat.S_IFMT(b.st_mode):
        return False
    if stat.S_ISLNK(a.st_mode):
        try:
            return os.readlink(src) == os.readlink(dst)
        except OSError:  # quiet: it changed just now, so it is looked at again or counted
            return False
    if int(b.st_mtime) > int(a.st_mtime):
        return True
    return a.st_size == b.st_size and int(a.st_mtime) == int(b.st_mtime)


def plain(name):
    """A name as rsync prints it, with \\#ooo for a byte it doesn't print, as it is."""
    return os.fsdecode(re.sub(br"\\#([0-7]{3})", lambda m: bytes([int(m.group(1), 8)]), os.fsencode(name)))


def lines_of(path):
    try:
        with open(path, "rb") as fh:
            return [os.fsdecode(line) for line in fh.read().split(b"\n")]
    except OSError:  # quiet: nothing was said there
        return []


def differing(path):
    """The names in what rsync printed with CHANGES: a file or a link that it would send."""
    return {plain(line.split(" ", 1)[1]) for line in lines_of(path) if re.match(r"(>f|<f|cL|>L)\S* ", line)}


def failures(path, roots):
    """{name: why} of what rsync could not do."""
    found = {}
    for line in lines_of(path):
        m = re.search(r'"(.+)"[^"]*: (.+)$', line) if "failed" in line else None
        if not m:
            continue
        full = plain(m.group(1))
        if "mkstemp" in line:  # the name it has while it is written: .name.XXXXXX
            full = re.sub(r"/\.([^/]+)\.[A-Za-z0-9]{6}\Z", r"/\1", full)
        root = next((r for r in roots if r and full.startswith(r + "/")), None)
        found.setdefault(full[len(root) + 1:] if root else full, m.group(2))
    return found


def why_of(path, whys):
    """What stopped this file: something about itself, or about a folder it is in."""
    while path:
        if path in whys:
            return whys[path]
        path = os.path.dirname(path)
    return ""


LISTS = (("project", "mismatch.list0", "differ.out"), ("home", "mismatch-home.list0", "differ-home.out"))


def check(scratch, out, dest, home):
    """What isn't in project as it is in scratch, into the lists of a second copy: what rsync's own check printed, and
    what the scan found that didn't arrive. The second doesn't go by rsync's lists, so it also finds a name that rsync
    passed over."""
    chosen, busy = picked(out), set(read_names(os.path.join(out, "busy.list0")))
    seen, gone = 0, []
    for (to, name, printed), there in zip(LISTS, (dest, home)):
        wrong = differing(os.path.join(out, printed))
        for path, size, mtime in chosen[to]:
            if path in busy:
                continue
            src, dst = os.path.join(scratch, path), os.path.join(there, path)
            (a, why), (b, _) = look(src), look(dst)
            if a is None and not why:
                wrong.discard(path)
                if b is None or (b.st_size, int(b.st_mtime)) != (size, mtime):
                    gone.append(path)
                else:  # copied as the scan saw it, before it went
                    seen += 1
                continue
            seen += 1
            if why or not same(src, dst, a, b):
                wrong.add(path)
        write_names(os.path.join(out, name), sorted(wrong))
    if gone:
        stop_without(scratch, out, seen or any(look(os.path.join(scratch, p)) != (None, "") for p in busy))
    write_names(os.path.join(out, "gone.list0"), gone)
    with open(os.path.join(out, "checked.json"), "w") as fh:
        json.dump({"files": seen}, fh)


def result(scratch, out, dest, home, verified):
    """After the second copy: result.json, from another look at what differed before it."""
    whys = failures(os.path.join(out, "copy.err"), (scratch, dest, home))
    still, reasons, gone, late = [], {}, read_names(os.path.join(out, "gone.list0")), []
    for (_, name, printed), there in zip(LISTS, (dest, home)):
        wrong = differing(os.path.join(out, printed))
        for path in read_names(os.path.join(out, name)):
            src, dst = os.path.join(scratch, path), os.path.join(there, path)
            (a, why), (b, there_why) = look(src), look(dst)
            if a is None and not why:
                late.append(path)
            elif why or path in wrong or not same(src, dst, a, b):
                still.append(path)
                reasons[path] = why_of(path, whys) or why or there_why
    if late:
        stop_without(scratch, out, True)
    failed = [{"path": os.path.join(scratch, p), "why": reasons[p]} for p in still if reasons[p]]
    with open(os.path.join(out, "filter.json")) as fh:
        f = json.load(fh)
    with open(os.path.join(out, "checked.json")) as fh:
        seen = json.load(fh)["files"]
    with open(os.path.join(out, "result.json"), "w") as fh:
        json.dump(dict({"copied_files": max(0, seen - len(still) - len(late)), "bytes": f["bytes"],
                        "verified": verified, "mismatches": len(still), "busy": f["busy"],
                        "busy_count": f["busy_count"], "notes_path": os.path.join(dest, NOTES)},
                       **some("failed", failed), **some("differ", [p for p in still if not reasons[p]]),
                       **some("gone", gone + late)), fh)


if __name__ == "__main__":
    if sys.argv[1] == "check":
        check(*sys.argv[2:6])
    elif sys.argv[1] == "result":
        result(*sys.argv[2:7])
    else:
        main(sys.argv[1], sys.argv[2], float(sys.argv[3]), *sys.argv[4:6])
