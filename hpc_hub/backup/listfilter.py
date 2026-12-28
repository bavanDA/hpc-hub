"""The copy job's file lists for rsync --files-from, made on the cluster from files.list0 and the plan's rules, and
the check of what arrived. Files changed in the last 30 minutes wait: a job is probably still writing them.
Standard library and old Python 3 only. python3 -I listfilter.py SCRATCH DIR NOW DEST HOME_DEST MODE, then after the
copy check SCRATCH DIR DEST HOME_DEST, and after the second one result SCRATCH DIR DEST HOME_DEST VERIFIED"""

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
SAID = 3  # names in the reason of a job that stopped
LOST = "copying again cannot bring them back"  # in a reason: copy.py looks for it, so the app says what helps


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
    return split(out)[0]


def split(out):
    """What the scan found and the plan keeps: {project, home: [(path, size, mtime, kind)]}; and of what it doesn't,
    how many files and bytes go in how many days. What can be installed again isn't counted there."""
    with open(os.path.join(out, "rules.json")) as fh:
        plan = json.load(fh)
    rules, horizon, scope = plan["rules"], plan["horizon"], plan["scope"]
    chosen = {"project": [], "home": []}
    newest = {}  # rule index -> [(mtime, path, size, to, kind, left)] left out, of which the newest n go anyway
    days = {}

    def stays(left, size):
        if left != "":
            d = days.setdefault(max(int(left), 0), [0, 0])
            d[0] += 1
            d[1] += int(size)
    for cls, size, left, mtime, kind, path in records(os.path.join(out, "files.list0")):
        if scope == "at_risk" and (left == "" or int(left) > horizon):
            if cls != "regen":
                stays(left, size)
            continue
        r = rule_for(rules, folder_of(path), cls, os.path.basename(path))
        if r is None:
            if cls != "regen":
                stays(left, size)
            continue
        if r["keep"]:
            chosen[r.get("to", "project")].append((path, int(size), int(mtime), kind))
        elif r.get("except_newest"):
            newest.setdefault(rules.index(r), []).append((int(mtime), path, int(size), r.get("to", "project"), kind,
                                                             left))
        elif r.get("class") != "regen":
            stays(left, size)
    for i, files in newest.items():
        files.sort(reverse=True)
        n = rules[i]["except_newest"]
        for mtime, path, size, to, kind, _ in files[:n]:
            chosen[to].append((path, size, mtime, kind))
        for f in files[n:]:
            stays(f[5], f[2])
    return chosen, [{"days": d, "files": v[0], "bytes": v[1]} for d, v in sorted(days.items())]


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
    with open(os.path.join(out, "list.why"), "w", encoding="utf-8", errors="replace") as fh:
        fh.write(why)
    sys.exit(1)


def names_of(lost):
    """How many files aren't in project, and the first names, each fit for one line."""
    names = ["".join(c if c.isprintable() else "?" for c in name) for name in lost[:SAID]]
    more = f" and {len(lost) - SAID} more" if len(lost) > SAID else ""
    return f"Files that are not in project: {len(lost)}. Names: {', '.join(names)}{more}."


def stop_without(scratch, out, here, lost):
    """End the job when scratch can't be opened, or when none of the scan's files are there (here) and some (lost, their
    names) aren't in project either: that is a disk that isn't there or was emptied, not a copy that is done."""
    st, why = look(os.path.join(scratch, "."))
    if why:
        stop(out, f"{scratch} can not be opened now: {why}. Try again later.")
    if lost and st is None:
        stop(out, f"{scratch} can not be opened now: it is not there. {names_of(lost)}")
    if lost and not here:
        stop(out, f"None of the files that the scan found are in {scratch} now. {names_of(lost)} "
                  f"If scratch was emptied, {LOST}. Check scratch again.")


class Seen:
    """What the jobs of this scan knew of a file last, where it isn't just what the scan saw: {path: (size, mtime,
    kind, wrong)} in seen.list0. A file that went is looked for in project as it was then. wrong: the state (kind,
    size, date) of the file in project that isn't scratch's. A job saw that they differ, or it let the file wait or
    couldn't read it while the two had the same size and date. As long as that one is there, the file never came."""

    UNKNOWN = (-1, 1 << 62, "f", "")  # nothing in project is taken for it

    def __init__(self, out):
        self.file, self.last = os.path.join(out, "seen.list0"), {}
        if os.path.exists(self.file):
            with open(self.file, "rb") as fh:
                for rec in fh.read().split(b"\0")[:-1]:
                    size, mtime, kind, wrong, path = os.fsdecode(rec).split(SEP, 4)
                    self.last[path] = (int(size), int(mtime), kind, wrong)
        elif os.path.exists(os.path.join(out, "busy.list0")):  # an earlier version kept only the names that waited
            self.last = {path: self.UNKNOWN for path in read_names(os.path.join(out, "busy.list0"))}

    def save(self):
        with open(self.file + ".tmp", "wb") as fh:
            for path, (size, mtime, kind, wrong) in self.last.items():
                fh.write(os.fsencode(SEP.join((str(size), str(mtime), kind, wrong, path))) + b"\0")
        os.replace(self.file + ".tmp", self.file)  # in one step: the job can end at any moment

    def of(self, path, scanned):
        return self.last.get(path) or tuple(scanned) + ("",)

    def note(self, path, scanned, st, b, doubt=False, differs=False, checked=False):
        """st, b: scratch's lstat and project's now, None when it can't be had. scanned: (size, mtime, kind).
        doubt: the same size and date in project don't tell. differs: project's isn't it. checked: what was wrong
        before is known to be fine."""
        before = self.of(path, scanned)
        if st is None:
            now = before[:3]
        elif stat.S_ISLNK(st.st_mode) or stat.S_ISREG(st.st_mode):
            now = (st.st_size, int(st.st_mtime), "l" if stat.S_ISLNK(st.st_mode) else scanned[2].replace("l", "f"))
        else:  # a folder or such, which isn't copied
            return
        wrong = differs or (doubt and alike(b, *now)) or (not checked and before[3] == state_of(b))
        entry = now + (state_of(b) if wrong else "",)
        if entry != tuple(scanned) + ("",):
            self.last[path] = entry
        else:
            self.last.pop(path, None)


def state_of(b):
    return f"{stat.S_IFMT(b.st_mode)}:{b.st_size}:{int(b.st_mtime)}" if b else ""


def alike(b, size, mtime, kind):
    """Whether b, project's lstat, is of this kind, size and date."""
    return b is not None and (stat.S_ISLNK if kind == "l" else stat.S_ISREG)(b.st_mode) and \
        (b.st_size, int(b.st_mtime)) == (size, mtime)


def arrived(there, path, size, mtime, kind, wrong=""):
    """Whether project has a file that went from scratch, as it was last seen there or newer."""
    b = look(os.path.join(there, path))[0] if there else None
    if b is None or not (stat.S_ISLNK(b.st_mode) if kind == "l" else stat.S_ISREG(b.st_mode)):
        return False
    return state_of(b) != wrong and (int(b.st_mtime) > mtime or alike(b, size, mtime, kind))


def gives_way(a, b, differs):
    """What rsync puts in the place of something in project that its list of changed files doesn't tell, from the two
    lstats: (a file in the place of a link, any of these)."""
    if b is None or stat.S_ISDIR(b.st_mode):
        return False, False
    if stat.S_ISREG(a.st_mode):
        return stat.S_ISLNK(b.st_mode), stat.S_ISLNK(b.st_mode)
    return False, stat.S_ISLNK(a.st_mode) and differs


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


def main(scratch, out, now, dest="", home="", mode=""):
    chosen, left_out = split(out)
    with open(os.path.join(out, "rules.json")) as fh:
        plan_hash = json.load(fh)["hash"]
    totals = {"files": 0, "bytes": 0}
    busy, gone, unread, closed = [], [], [], []
    lost = []
    first_time = over_link = replaces = 0
    seen = Seen(out)
    before = bool(dest) and copied_before(scratch, dest)
    for to, name, there, found in (("project", "copy.list0", dest, "differ.out"),
                                   ("home", "copy-home.list0", home, "differ-home.out")):
        names = []
        differed = differing(os.path.join(out, found))  # by a job before this one, which may have ended there
        for path, size, mtime, kind in sorted(chosen[to]):
            src, scanned = os.path.join(scratch, path), (size, mtime, kind)
            dst = os.path.join(there, path) if there else ""
            b = look(dst)[0] if there else None
            if path in differed:
                seen.note(path, scanned, None, b, differs=True)
            st, why = look(src)
            if why:  # it stays in the list: it may open until the copy, and else rsync says why too
                unread.append({"path": path, "why": why})
                closed.append((path, scanned, b))
            elif st is None:
                gone.append(path)
                if not arrived(there, path, *seen.of(path, scanned)):
                    lost.append(path)
                continue
            else:
                waits = now - st.st_mtime < BUSY_SECONDS
                differs = not same(src, dst, st, b)
                seen.note(path, scanned, st, b, waits, differs)
                if waits:
                    busy.append(path)
                    continue
                if mode == "dry":
                    link, any_kind = gives_way(st, b, differs)
                    over_link, replaces = over_link + link, replaces + any_kind
            names.append(path)
            totals["files"] += 1
            totals["bytes"] += size
            if before and there and path[0] in "#;" and look(dst) == (None, ""):
                first_time += 1
        write_names(os.path.join(out, name), names)
    here = totals["files"] or busy
    if gone or unread:
        stop_without(scratch, out, here, lost)
    if gone and not here and mode != "copy":  # a copy says that it had been done, a trial run has nothing to try
        stop(out, f"None of the files that the scan found are in {scratch} now. All of them are in project already.")
    for path, scanned, b in closed:
        seen.note(path, scanned, None, b, doubt=True)
    seen.save()
    write_names(os.path.join(out, "busy.list0"), busy)
    with open(os.path.join(out, "filter.json"), "w") as fh:
        json.dump(dict(totals, hash=plan_hash, first_time=first_time, over_link=over_link, replaces=replaces,
                       left_out=left_out, **some("busy", busy), **some("gone", gone), **some("unread", unread)), fh)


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
        m = re.match(r'[^"]*"(.+)"[^"]*: (.+)$', line) if "failed" in line else None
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


def stop_unchecked(out):
    """rsync's own check ended early, so nothing is known of what it would have found."""
    said = [line for line in lines_of(os.path.join(out, "check.why")) if line]
    if said:
        stop(out, f"Could not check the copy. rsync said: {said[0]}")


def by_date(a, b, link):
    """Whether rsync doesn't read this file to compare it: a newer one in project is yours."""
    return not link and int(b.st_mtime) > int(a.st_mtime)


def check(scratch, out, dest, home):
    """What isn't in project as it is in scratch, into the lists of a second copy: what rsync's own check printed, and
    what the scan found that didn't arrive. The second doesn't go by rsync's lists, so it also finds a name that rsync
    passed over."""
    chosen, busy = picked(out), set(read_names(os.path.join(out, "busy.list0")))
    seen, dated, size_there, gone, here, lost, closed = 0, 0, 0, [], 0, [], 0
    last, broke_off = Seen(out), bool(lines_of(os.path.join(out, "check.why")))
    for (to, name, printed), there in zip(LISTS, (dest, home)):
        wrong = differing(os.path.join(out, printed))
        for path, size, mtime, kind in chosen[to]:
            src, dst = os.path.join(scratch, path), os.path.join(there, path)
            a, why = look(src)
            closed += bool(why)
            if a is None and not why:
                if path in wrong:  # rsync still found it, and other bytes in project
                    last.note(path, (size, mtime, kind), None, look(dst)[0], differs=True)
                wrong.discard(path)
                if not arrived(there, path, *last.of(path, (size, mtime, kind))):
                    lost.append(path)
                    if path not in busy:
                        gone.append(path)
                elif path not in busy:  # copied before it went
                    seen, dated, size_there = seen + 1, dated + 1, size_there + size
                continue
            here += 1
            b, _ = look(dst)
            differs = path in wrong or not why and not same(src, dst, a, b)
            last.note(path, (size, mtime, kind), a, b, why or path in busy, differs, not broke_off)
            if path in busy:
                continue
            seen += 1
            if why or differs:
                wrong.add(path)
            elif path not in wrong:
                dated += by_date(a, b, kind == "l")
        write_names(os.path.join(out, name), sorted(wrong))
    if lost or closed or broke_off:
        stop_without(scratch, out, here, lost)
    last.save()
    if here:  # else there was nothing to check it against
        stop_unchecked(out)
    write_names(os.path.join(out, "gone.list0"), gone)
    with open(os.path.join(out, "checked.json"), "w") as fh:
        json.dump({"files": seen, "by_date": dated, "bytes": size_there, "scratch_empty": bool(seen and not here)}, fh)


def result(scratch, out, dest, home, verified, unseen=None, unread="0"):
    """After the second copy: result.json, from another look at what differed before it. unseen, unread: what the scan
    didn't see of scratch (model.Result); an earlier version's job doesn't say it."""
    whys = failures(os.path.join(out, "copy.err"), (scratch, dest, home))
    still, reasons, gone, late = [], {}, read_names(os.path.join(out, "gone.list0")), []
    dated = closed = 0
    last, broke_off = Seen(out), bool(lines_of(os.path.join(out, "check.why")))
    names = [read_names(os.path.join(out, name)) for _, name, _ in LISTS]
    scanned = {f[0]: f[1:] for to in picked(out).values() for f in to} if any(names) else {}
    for (_, _, printed), there, listed in zip(LISTS, (dest, home), names):
        wrong = differing(os.path.join(out, printed))
        for path in listed:
            src, dst = os.path.join(scratch, path), os.path.join(there, path)
            (a, why), (b, there_why) = look(src), look(dst)
            if a is None and not why:
                if arrived(there, path, *last.of(path, scanned[path])):  # the second copy brought it
                    dated += 1
                else:
                    late.append(path)
                continue
            fine = not why and path not in wrong and same(src, dst, a, b)
            last.note(path, scanned[path], a, b, why, not fine and not why, not broke_off)
            if not fine:
                still.append(path)
                reasons[path] = why_of(path, whys) or why or there_why
                closed += bool(why)
            else:
                dated += by_date(a, b, stat.S_ISLNK(a.st_mode))
    if late or closed or broke_off:
        here = not late or any(look(os.path.join(scratch, p)) != (None, "") for p in scanned)
        stop_without(scratch, out, here, late)
    last.save()
    stop_unchecked(out)
    failed = [{"path": os.path.join(scratch, p), "why": reasons[p]} for p in still if reasons[p]]
    with open(os.path.join(out, "filter.json")) as fh:
        f = json.load(fh)
    with open(os.path.join(out, "checked.json")) as fh:
        checked = json.load(fh)
    seen, empty = checked["files"], checked["scratch_empty"]
    with open(os.path.join(out, "result.json"), "w") as fh:
        json.dump(dict({"copied_files": max(0, seen - len(still) - len(late)),
                        "bytes": checked["bytes"] if empty else f["bytes"], "scratch_empty": empty,
                        "by_date_count": checked["by_date"] + dated,
                        "verified": verified, "mismatches": len(still), "busy": f["busy"],
                        "busy_count": f["busy_count"], "notes_path": os.path.join(dest, NOTES)},
                       **some("failed", failed), **some("differ", [p for p in still if not reasons[p]]),
                       **some("gone", gone + late), **({} if unseen is None else {
                           "unseen": unseen, "unread_count": int(unread)})), fh)


if __name__ == "__main__":
    if sys.argv[1] == "check":
        check(*sys.argv[2:6])
    elif sys.argv[1] == "result":
        result(*sys.argv[2:9])
    else:
        main(sys.argv[1], sys.argv[2], float(sys.argv[3]), *sys.argv[4:7])
