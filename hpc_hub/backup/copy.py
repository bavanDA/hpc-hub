"""The trial run, the copy and its check, as Slurm jobs from fixed templates. rsync only gets flags from
check_flags: nothing that deletes or follows links, a newer file in project is never overwritten, and a
replaced one goes to .hpc-hub-replaced/<date>/ first."""

import json
import re
import shlex
from dataclasses import asdict

from ..compute import slurm_args
from ..compute.job_text import duration_text
from ..core import applog
from ..core.config import ComputeProfile
from ..core.text import t
from .listfilter import LOST
from .model import Progress, Result
from .plan import FROM_SCRATCH
from .scan import ID, ROOT, UNASKED, _b64, check_id, folder, job_cancel_line, job_profile, remote_source

JOB_PREFIX = "hpc-hub-backup-copy-"
COPY_MINUTES = 12 * 60
DRY_MINUTES = 60
RESUBMITS = 5
CHECKSUM_UP_TO = 500 * 1024 ** 3  # above this the check compares size and date instead of every byte
SPACE_MARGIN = 0.95
STATES = ("filtering", "trying", "tried", "copying", "verifying", "resubmitted", "done", "failed", "cancelled")
ENDS = STATES[-3:]
SETTLE = 60  # seconds in which Slurm may not list a new job yet, or another machine not show what a job wrote last

CHANGES = "--out-format=%i %n"  # what would change, and its name alone (-i adds where a link points)
DIFFER = ("differ.out", "differ-home.out")

ALLOWED = {"-r", "-l", "-p", "-t", "-n", "-i", "-H", "--sparse", "--update", "--backup", "--partial", "--from0",
           "--stats", "--itemize-changes", "--checksum", "--info=progress2,stats2", CHANGES}
ALLOWED_PREFIX = ("--backup-dir=", "--partial-dir=", "--files-from=", "--log-file=")
FORBIDDEN = ("--delete", "--del", "--remove-source-files", "--remove-sent-files", "-L", "--copy-links",
             "--copy-dirlinks", "-k", "--copy-unsafe-links", "--inplace", "--append", "-a", "--archive",
             "-o", "-g", "--chown", "--chmod")


def check_flags(argv: list[str]) -> list[str]:
    """argv's options are on the allow list, or ValueError. Only the last two words may be paths."""
    for a in argv[1:-2]:
        if a in FORBIDDEN or any(a.startswith(f + "=") for f in FORBIDDEN if f.startswith("--")) or \
                a.startswith("--delete"):
            raise ValueError(f"rsync option not allowed: {a}")
        if a not in ALLOWED and not a.startswith(ALLOWED_PREFIX):
            raise ValueError(f"rsync option not allowed: {a}")
    return argv


def rsync_argv(kind: str, list_file: str, src: str, dest: str, *, hardlinks: bool = False,
               checksum: bool = False, stamp: str = "") -> list[str]:
    """kind: dry (what would happen), copy, check (what still differs)."""
    base = ["rsync", "-r", "-l", "-p", "-t", "--from0", f"--files-from={list_file}"]
    if hardlinks:
        base.append("-H")
    if kind == "dry":
        argv = base + ["-n", "--stats", "--itemize-changes", "--update"]
    elif kind == "copy":
        argv = base + ["--sparse", "--update", "--backup", f"--backup-dir={dest}/.hpc-hub-replaced/{stamp}",
                       "--partial", "--partial-dir=.hpc-hub-partial", "--info=progress2,stats2"]
        if checksum:
            argv.append("--checksum")
    elif kind == "check":  # --update: a newer file in project is yours, not a difference
        argv = base + ["-n", CHANGES, "--update"] + (["--checksum"] if checksum else [])
    else:
        raise ValueError(kind)
    return check_flags(argv + [f"{src}/", f"{dest}/"])


def _words(argv: list[str]) -> str:
    """argv for the job script: "$VAR" words stay shell variables, the rest is quoted."""
    out = []
    for a in argv:
        out.append(a if '"$' in a else shlex.quote(a))
    return " ".join(out)


def _differ(check: list[str], to: str) -> str:
    """The job's lines that put what rsync would still send into the file to."""
    return (f'  run {_words(check[:-2])} $NOATIME {_words(check[-2:])} > {to} 2> check.err; RC=$?\n'
            # listfilter.py knows whether that matters: all of scratch may be gone after it was copied
            '  case $RC in 0|23|24) ;; *) { head -n 1 check.err; echo "code $RC"; } | head -n 1 > check.why;; esac')


def script(mode: str, scan_id: str, scratch: str, dest: str, home_dest: str, plan_hash: str, profile: ComputeProfile,
           *, cluster_id: str = "", hardlinks: bool = False, total_bytes: int = 0, unseen: str = "",
           unread: int = 0) -> str:
    """The batch script; mode: dry (the trial run) or copy (copy, then check). unseen, unread: what the scan didn't see
    of scratch (model.Result). The files on its list are copied all the same, but nothing is said of all of scratch."""
    if mode not in ("dry", "copy"):
        raise ValueError(mode)
    checksum = total_bytes <= CHECKSUM_UP_TO
    minutes = DRY_MINUTES if mode == "dry" else COPY_MINUTES
    head = ["#!/bin/bash -l", f"#SBATCH --job-name={JOB_PREFIX}{mode}-{scan_id}", f"#SBATCH --output={mode}.out"]
    if mode == "copy":
        head.append("#SBATCH --signal=B:USR1@300")  # five minutes before the time limit: go on in a new job
    head += slurm_args.sbatch_lines(job_profile(profile, cluster_id, minutes))
    lines = head + [
        "",
        "set -u",
        f"DIR={folder(scan_id)}",
        f"S={shlex.quote(scratch.rstrip('/'))}",
        f"DEST={shlex.quote(dest.rstrip('/'))}",
        f"HOME_DEST={shlex.quote(home_dest.rstrip('/'))}",
        f"HASH={shlex.quote(plan_hash)}",
        'cd "$DIR" || exit 1',
        'state() { echo "$1" > copy.state.tmp && mv -f copy.state.tmp copy.state; }',
        *([_keep(scan_id)] if mode == "copy" else []),
        'fail() { printf %s "$1" > copy.why; ' + (  # the job's output, for the Jobs page
            'keep failed "$1"; state failed; case "$1" in '
            f'*"{LOST}"*) echo "The copy did not finish. $1 Look at what is in project before you delete anything in '
            'scratch.";; *) echo "The copy did not finish. $1 Copy again before you delete anything in scratch.";; '
            'esac; ' if mode == "copy" else "state failed; ") + 'exit 1; }',
        JS,
        ": > list.why",
        'why() { if [ -s list.why ]; then cat list.why; else echo "$1"; fi; }',  # listfilter.py's own reason
        # the destination: a from-scratch folder, never inside scratch
        f'case "$DEST" in */{FROM_SCRATCH}) ;; *) fail "Copies only go to a from-scratch folder."; esac',
        f'[ -z "$HOME_DEST" ] || case "$HOME_DEST" in */{FROM_SCRATCH}) ;; *) fail "Copies only go to a '
        f'from-scratch folder."; esac',
        'RS=$(readlink -f "$S"); RS=${RS:-$S}',  # nothing: the folder around it is gone too
        'for d in "$DEST" $HOME_DEST; do mkdir -p "$d" || fail "Can not make $d."',
        '  case "$(readlink -f "$d")/" in "$RS"/*) fail "The copy can not go inside scratch.";; esac; done',
        *(['[ -f dry.json ] && [ "$(js dry.json hash)" = "$HASH" ] || fail "Try it first."'] if mode == "copy"
          else []),
        "state filtering",
        'python3 -I listfilter.py "$S" "$DIR" "$(date +%s)" "$DEST" "$HOME_DEST" ' + mode + ' || '
        'fail "$(why "Could not make the file list.")"',
        '[ "$(js filter.json hash)" = "$HASH" ] || fail "The plan changed. Try it first again."',
        'NEED=$(js filter.json bytes)',
        'free_bytes() { df -Pk "$1" | awk \'NR == 2 {print $4 * 1024}\'; }',
        'FREE=$(free_bytes "$DEST")',
        f'[ -n "$FREE" ] && [ "$NEED" -gt "$(awk -v f="$FREE" \'BEGIN {{printf "%d", f * {SPACE_MARGIN}}}\')" ] && '
        'fail "Not enough space. The copy needs $((NEED / 1073741824)) GB and the destination has '
        '$((FREE / 1073741824)) GB free."',
        "rsync --help 2>&1 | grep -q -- --open-noatime && NOATIME=--open-noatime || NOATIME=",
    ]
    lists = [("copy.list0", '"$DEST"'), ("copy-home.list0", '"$HOME_DEST"')]
    if mode == "dry":
        lines.append("state trying")
        lines.append(": > dry.out")
        for lst, d in lists:
            argv = rsync_argv("dry", lst, '"$S"', d, hardlinks=hardlinks)
            lines.append(f'[ -s {lst} ] && [ -n {d} ] && {{ {_words(argv[:-2])} $NOATIME {_words(argv[-2:])} '
                         '>> dry.out 2>> dry.err; case $? in 0|23|24) ;; '  # 23, 24: filter.json tells which files
                         '*) fail "The trial run did not finish.";; esac; }')
        lines += [
            'python3 -I -c \'import json, sys, re\n'
            'out = open("dry.out", errors="replace").read()\n'
            'new = sum(1 for l in out.splitlines() if l.startswith(">f+"))\n'
            'changed = sum(1 for l in out.splitlines() if l.startswith(">f") and not l.startswith(">f+"))\n'
            'f = json.load(open("filter.json"))\n'
            # rsync calls a file in the place of a link new, and lists links apart
            'json.dump({"hash": sys.argv[1], "files": f["files"], "bytes": f["bytes"], "new": new - f["over_link"], '
            '"will_replace": changed + f["replaces"], "busy": f["busy"], "busy_count": f["busy_count"], '
            '"first_time": f["first_time"], "gone_count": f["gone_count"], "unread": f["unread"], '
            '"unread_count": f["unread_count"]}, open("dry.json", "w"))\' '
            '"$HASH"',
            "state tried",
            "",
        ]
        return "\n".join(lines)
    # the job's number: two people can copy into the same folder in the same second
    stamp = '`date +%F-%H%M%S`-${SLURM_JOB_ID:-$$}'
    # `...` and not $(...) from the traps on, also in keep: with bash 5.2.21 a time limit or a cancel that comes while
    # it reads a $(...) is not heard, and the copy is not taken up again (place.REPLACE_SH)
    lines += [
        'N=${HPCHUB_RESUBMIT:-0}',
        'PID=""',
        # bash hears a signal while it waits, not while a program runs in front
        'run() { "$@" & PID=$!; wait "$PID"; local rc=$?; PID=""; return $rc; }',
        f'resubmit() {{ [ -n "$PID" ] && kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null; '
        f'if [ "$N" -lt {RESUBMITS} ]; then sbatch --parsable --export=ALL,HPCHUB_RESUBMIT=$((N + 1)) copy.sbatch '
        f'> copy.job_id && echo $((N + 1)) > resubmits && state resubmitted; '
        f'else fail "The copy needs more time than {RESUBMITS} jobs. Start it again later."; fi; exit 0; }}',
        "trap resubmit USR1",
        "trap '[ -n \"$PID\" ] && kill \"$PID\" 2>/dev/null; keep stopped \"\"; state cancelled; exit 1' TERM",
        f"STAMP={stamp}",
        # Before rsync: two of its processes make this folder when they need it, and where both do at once, one gives up
        # and what it had to replace stays as it was, a link without a word. This copy's is for you alone, as it holds
        # older files; the one around it is as open as from-scratch, where a group may copy together. It stays when
        # nothing was replaced: these jobs take nothing away, and nothing reads or counts it. Where it can't be made,
        # rsync says so itself, once it has something to replace
        'replaced() { local all="$1/.hpc-hub-replaced" open; '
        '{ [ -d "$all" ] || { open=`stat -c %a "$1"`; mkdir -m "$open" "$all"; }; '
        'mkdir -p -m 700 "$all/$STAMP"; } 2>/dev/null; }',
        "state copying",
        ": > copy.err",
    ]
    for lst, d in lists:
        argv = rsync_argv("copy", lst, '"$S"', d, hardlinks=hardlinks, stamp="$STAMP")
        argv = [a.replace("$STAMP", '"$STAMP"') if a.startswith("--backup-dir=") else a for a in argv]
        lines += [
            f'if [ -s {lst} ] && [ -n {d} ]; then',
            f'  replaced {d}',
            f'  run {_words(argv[:-2])} $NOATIME {_words(argv[-2:])} > copy.progress 2>> copy.err',
            '  case $? in 0|23|24) ;; *) SAID=`grep -m 1 -iE "No space left|quota exceeded" copy.err || '
            'tail -n 3 copy.err`; fail "The copy stopped. rsync said: $SAID";; esac',
            "fi",
        ]
    lines += ["state verifying", ": > check.why"]
    for i, (lst, d) in enumerate(lists):  # each list has its own destination, also the second time
        check = rsync_argv("check", lst, '"$S"', d, hardlinks=hardlinks, checksum=checksum)
        lines += [f": > {DIFFER[i]}", f'if [ -s {lst} ] && [ -n {d} ]; then', _differ(check, DIFFER[i]), "fi"]
    unchecked = '{ SAID=`why "Could not check the copy."`; fail "$SAID"; }'
    lines.append(f'run python3 -I listfilter.py check "$S" "$DIR" "$DEST" "$HOME_DEST" || {unchecked}')
    lines.append(": > check.why")
    for i, (lst, d) in enumerate(lists):
        differs = lst.replace("copy", "mismatch", 1)
        again = rsync_argv("copy", differs, '"$S"', d, hardlinks=hardlinks, checksum=True, stamp="$STAMP")
        again = [a.replace("$STAMP", '"$STAMP"') if a.startswith("--backup-dir=") else a for a in again]
        recheck = rsync_argv("check", differs, '"$S"', d, hardlinks=hardlinks, checksum=True)
        lines += [
            f": > {DIFFER[i]}",
            f"if [ -s {differs} ] && [ -n {d} ]; then",
            f'  replaced {d}',
            f'  run {_words(again[:-2])} $NOATIME {_words(again[-2:])} > /dev/null 2>> copy.err',
            _differ(recheck, DIFFER[i]),
            "fi",
        ]
    lines += [
        f'VERIFIED={"checksum" if checksum else "quick"}',
        'run python3 -I listfilter.py result "$S" "$DIR" "$DEST" "$HOME_DEST" "$VERIFIED" '
        f'{shlex.quote(unseen)} {int(unread)} || {unchecked}',
        "trap '' TERM",  # all is copied and checked: a Stop that comes now doesn't make a stopped copy of it
        'FIRST=`js filter.json first_time`',
        *(f'{name}=`js result.json {key}`' for name, key in (
            ("COPIED", "copied_files"), ("BYTES", "bytes"), ("BUSY", "busy_count"), ("GONE", "gone_count"),
            ("WRONG", "mismatches"), ("DATED", "by_date_count"), ("EMPTY", "scratch_empty"))),
        # an empty one would count as none left
        '[ -n "$COPIED" ] && [ -n "$BYTES" ] && [ -n "$BUSY" ] && [ -n "$GONE" ] && [ -n "$WRONG" ] || '
        f'{unchecked}',
        'TODAY=`date "+%F %H:%M"`',
        'LEFT=$((BUSY + GONE + WRONG))',
        f"MORE={shlex.quote(_not_seen(unseen, int(unread)))}",
        'FILES=files; [ "$COPIED" != 1 ] || FILES=file',
        'if [ "$LEFT$COPIED" = 00 ]; then SAID="There were no files to copy."; elif [ "$LEFT" = 0 ] && '
        '[ -n "$MORE" ]; then SAID="Copied $COPIED $FILES."; elif [ "$LEFT$COPIED" = 01 ]; then '
        'SAID="The file is in project."; elif [ "$LEFT" = 0 ]; then '
        'SAID="All $COPIED files are in project."; else SAID="Copied $COPIED of '
        '$((COPIED + LEFT)) files. Open Backup in HPC Hub, look at the others and copy again before you delete '
        'anything in scratch."; fi; SAID="$SAID${MORE:+ $MORE}"',
        "{",
        '  echo "## $TODAY from $S"',
        '  echo',
        '  echo "Copied $COPIED $FILES, $((BYTES / 1048576)) MB, from '
        'scratch by HPC Hub. Checked: $VERIFIED. Nothing in scratch was changed or deleted."',
        '  [ "$VERIFIED" = quick ] || [ "${DATED:-0}" = 0 ] || echo "Checked by size and date only: $DATED files '
        'that are newer here or were no longer in scratch."',
        '  [ "$VERIFIED" != quick ] || [ "${DATED:-0}" = 0 ] || echo "Newer here or no longer in scratch at the '
        'check: $DATED files."',
        '  [ "${GONE:-0}" = 0 ] || echo "Not copied: $GONE files that are no longer in scratch."',
        '  [ "$LEFT" = 0 ] && [ -z "$MORE" ] || echo "$SAID"',
        '  [ "$EMPTY" != True ] || echo "These files had been copied before. None of them '
        'were in scratch any more at this check."',
        '  [ "${FIRST:-0}" = 0 ] || echo "First copied now: $FIRST files whose names begin with # or ;"',
        "  python3 -I -c 'import json\n"
        "for r in json.load(open(\"rules.json\"))[\"rules\"]:\n"
        "    if not r[\"keep\"]:\n"
        "        print(\"- Left out:\", r[\"folder\"], r.get(\"class\") or r.get(\"glob\"))'",
        "  echo",
        '} >> "$DEST/BACKUP-NOTES.md"',
        'echo "$SAID"',
        'keep done ""',
        "state done",
        "",
    ]
    return "\n".join(lines)


def _not_seen(unseen: str, unread: int) -> str:
    """What a copy's job says of files that were never on its list."""
    said = []
    if unseen == "old":
        said.append("The check listed only files that are deleted soon, so other files in scratch were not copied.")
    elif unseen:
        said.append("The check did not see all of scratch, so there can be files that were not copied. Check scratch "
                    "again before you delete anything there.")
    if unread:
        said.append(f"Folders or files in scratch that the check did not read, so they were not copied: {unread}. "
                    "Look at them before you delete anything in scratch.")
    return " ".join(said)


JS = ("js() { python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], \"\"))' "
      '"$1" "$2"; }')


def _keep(scan_id: str) -> str:
    """keep STATE WHY: what is known of this copy, beside the scans, where a trial run or a new check takes nothing of
    it away: its id, state (started, done, failed, stopped), time, the plan's horizon and scope, why, its result. The
    last copy is the one that started last: one that ends later writes nothing over it."""
    return ('keep() { local w at horizon scope why; '
            'w=`head -c 20 ../last-copy 2>/dev/null`; [ "$1" = started ] || [ ${#w} -lt 20 ] || '
            f'[ "$w" = {check_id(scan_id)} ] || return 0; at=`date +%s`; '
            'horizon=`js rules.json horizon 2>/dev/null`; scope=`js rules.json scope 2>/dev/null`; '
            'why=`printf %s "$2" | tr -d "\\036\\037"`; '
            f'{{ printf "%s\\037" {scan_id} "$1" "$at" "$horizon" "$scope" "$why"; '
            '[ "$1" != done ] || cat result.json; } > ../last-copy.$$ && '
            'mv -f ../last-copy.$$ ../last-copy; }')


# in the copy's folder. queued, gone, or unknown: Slurm can't be asked, or the job is so new that it may not list it yet
ASKED = ("asked() { i=$(cat copy.job_id 2>/dev/null); "
         "a=$(( $(date +%s) - $(date -r copy.job_id +%s 2>/dev/null || echo 0) )); "
         'if [ -z "$i" ] || q=$(timeout 10 squeue -h -j "$i" -o %T 2>&1); then '
         '[ -z "$q" ] || { echo queued; return; }; '
         'else case "$q" in *"nvalid job id"*) ;; *) echo unknown; return;; esac; fi; '
         f'[ "$a" -ge {SETTLE} ] && echo gone || echo unknown; }}')
# the folder's files are the copy's only while no trial run came after it
IS_COPY = '[ "$(ls -1t copy.job_id dry.job_id 2>/dev/null | head -n 1)" = copy.job_id ]'


def last_command() -> str:
    """The last copy: what was kept of it, whether its job is in the queue, what the job said itself, and its result.
    A copy of an earlier version, which kept nothing, counts when it started after that."""
    return (f'cd "$HOME"/{ROOT} 2>/dev/null || exit 0; {JS}; {ASKED}; q=; '
            'f=$(ls -1t last-copy */copy.sbatch 2>/dev/null | while read -r f; do [ "$f" != last-copy ] || break; '
            'grep -q last-copy "$f" || { echo "$f"; break; }; done); '
            'if [ -n "$f" ]; then d=${f%/*}; printf "%s\\037" "$d" started "$(date -r "$f" +%s)" '
            '"$(js "$d/rules.json" horizon 2>/dev/null)" "$(js "$d/rules.json" scope 2>/dev/null)" ""; '
            'elif [ -f last-copy ]; then d=$(head -c 20 last-copy); cat last-copy; else exit 0; fi; printf "\\036"; '
            f'if cd "./$d" 2>/dev/null; then asked; if {IS_COPY}; then '
            f'printf "\\036"; {PROGRESS_FILES}; printf "\\036"; cat result.json 2>/dev/null; fi; fi; true')


def parse_last(text: str) -> dict:
    """{copy_id, started and ended (seconds since 1970, 0 when not known), running, horizon, everything, progress,
    result}, or {} when there was no copy. One that ended without a word comes as failed."""
    if not text.strip():
        return {}
    kept, job, said, own = (text.split("\x1e") + ["", "", ""])[:4]
    parts = kept.split("\x1f", 6)
    if len(parts) != 7 or not ID.fullmatch(parts[0]) or parts[1] not in ("started", "done", "failed", "stopped"):
        raise RuntimeError(t("backend.backup.lastUnreadable"))
    copy_id, state, at, horizon, scope, why, result = parts
    job, running, ended = job.strip(), False, state in ("done", "failed")
    if state == "started":  # what the job said, when it could not write it beside the scans
        p = parse_progress(said)
        if p.state == "done" and own.strip():
            result = own
        elif job in ("queued", "unknown") and p.state not in ENDS:
            running = True
        elif p.state not in ("failed", "cancelled"):
            p = no_word()
    else:
        p = Progress(state="cancelled" if state == "stopped" else state)
        p.detail, p.again = why if state == "failed" else detail(p), LOST not in why
    when = int(at) if at.isdigit() else 0
    return {"copy_id": copy_id, "started": 0 if ended else when, "ended": when if ended else 0, "running": running,
            "horizon": int(horizon) if horizon.isdigit() else 0, "everything": scope == "everything",
            "progress": asdict(p), "result": asdict(parse_result(result))}


def start_command(scan_id: str, mode: str, job: str, rules: str = "") -> str:
    """Write the job and its filter (and for the trial run the rules) into the scan's folder, then submit it. The copy
    gets the filter too: the trial run may be one of an earlier version."""
    d = folder(scan_id)
    # HPC Hub makes no links or pipes in there: one under a name written to below goes first
    steps = [f"cd {d}", r"find . -mindepth 1 -maxdepth 1 \( -type l -o -type p -o -type f -links +1 \) -delete",
             f"printf %s {shlex.quote(_b64(remote_source('listfilter')))} | base64 -d > listfilter.py"]
    if mode == "dry":
        steps += [f"printf %s {shlex.quote(_b64(rules))} | base64 -d > rules.json",
                  "rm -f dry.json"]
    steps += [f"printf %s {shlex.quote(_b64(job))} | base64 -d > {mode}.sbatch",
              "rm -f result.json copy.why resubmits", f"echo {'trying' if mode == 'dry' else 'copying'} > copy.state",
              *([JS, _keep(scan_id), 'keep started ""'] if mode == "copy" else []),  # not submitted when it can't
              f"sbatch --parsable {mode}.sbatch | tee {'dry' if mode == 'dry' else 'copy'}.job_id"]
    if mode == "copy":
        steps.append('{ [ -s copy.job_id ] || { keep failed "The cluster did not take the job."; '
                     "echo failed > copy.state; false; }; }")
    return " && ".join(steps)


def cancel_command(scan_id: str) -> str:
    d = folder(scan_id)
    jobs = "; ".join(job_cancel_line(f"{d}/{mode}.job_id", f"{JOB_PREFIX}{mode}-{scan_id}")
                     + "; [ $? != 124 ] || slow=1" for mode in ("copy", "dry"))
    return (f'slow=; {jobs}; if [ -n "$slow" ]; then echo "hh={UNASKED}"; else '
            # it ended as it was stopped: then it stays what it is
            f'case "$(cat {d}/copy.state 2>/dev/null)" in done|tried|failed) ;; *) '
            f'echo cancelled > {d}/copy.state; u=$(printf "\\037"); '
            f'cd "$HOME"/{ROOT} && r=$(cat last-copy 2>/dev/null) && '
            f'case "$r" in "{scan_id}${{u}}started${{u}}"*) '
            f'printf %s "{scan_id}${{u}}stopped${{r#"{scan_id}${{u}}started"}}" > last-copy.$$ && '
            'mv -f last-copy.$$ last-copy;; esac;; esac; fi')


def plan_command(scan_id: str) -> str:
    """The rules of a copy's plan, the plan its job was made for, and what its file list says (PROGRESS_FILES)."""
    return (f"cd {folder(scan_id)} && cat rules.json && printf '\\037' && grep -m 1 HASH= copy.sbatch && "
            "printf '\\037' && { cat filter.json 2>/dev/null || true; }")


def took_all(text: str, horizon: int) -> bool:
    """From plan_command: was nothing left out of the plan that was copied, but what can be installed again? Not when
    it was made for fewer days than horizon, the check's: files that go after those weren't in it."""
    kept, made, _ = (text.split("\x1f") + ["", ""])[:3]
    rules = json.loads(kept)
    far = rules.get("scope") == "everything" or rules.get("horizon", 0) >= horizon
    return bool(rules["hash"]) and rules["hash"] in made and far and \
        all(r.get("keep") or r.get("class") == "regen" for r in rules["rules"])


def left_out(text: str) -> list[dict] | None:
    """From plan_command: what the copied plan left in scratch, as a summary's deadlines; None when that isn't known (a
    copy of an earlier version, or another plan was tried since)."""
    kept, made, listed = (text.split("\x1f") + ["", ""])[:3]
    plan, found = json.loads(kept)["hash"], json.loads(listed) if listed.strip() else {}
    return found.get("left_out") if plan and plan in made and found.get("hash") == plan else None


PROGRESS_FILES = ("cat copy.state 2>/dev/null; printf '\\037'; "
                  "tail -c 4000 copy.progress 2>/dev/null; printf '\\037'; "
                  "cat filter.json 2>/dev/null; printf '\\037'; "
                  "cat resubmits 2>/dev/null; printf '\\037'; cat copy.why 2>/dev/null")


def progress_command(scan_id: str, ask: bool = False) -> str:
    """ask: also whether a copy's job is still in the queue, asked before its files are read (see is_gone)."""
    asks = f"{ASKED}; w=; q=; if {IS_COPY}; then w=$(asked); fi; " if ask else ""
    return (f"cd {folder(scan_id)} 2>/dev/null || exit 0; {asks}{PROGRESS_FILES}; "
            + ("printf '\\036%s' \"$w\"; " if ask else "") + "true")


def is_gone(text: str) -> bool:
    """Slurm has the copy's job no more, and the job wrote no end that can be read yet."""
    return text.rpartition("\x1e")[2].strip() == "gone" and parse_progress(text).state not in ENDS


def no_word() -> Progress:
    return Progress(state="failed", detail=t("backend.backup.noWord"))


PROGRESS = re.compile(r"([\d,]+)\s+(\d+)%\s+\S+\s+(\d+):(\d\d):(\d\d)(?:\s+\(xfr#(\d+), (?:ir|to)-chk=(\d+)/(\d+)\))?")


def parse_progress(text: str) -> Progress:
    parts = (text.split("\x1e")[0].split("\x1f") + ["", "", "", "", ""])[:5]
    state = parts[0].strip() or "copying"
    p = Progress(state=state if state in STATES else "failed")
    try:
        f = json.loads(parts[2]) if parts[2].strip() else {}
    except ValueError:  # quiet: caught mid-write; the next look reads it whole
        f = {}
    p.total_bytes, p.files_total = f.get("bytes", 0), f.get("files", 0)
    last = [m for m in PROGRESS.finditer(parts[1].replace("\r", "\n"))]
    if last:
        m = last[-1]
        p.done_bytes = int(m.group(1).replace(",", ""))
        p.eta_s = int(m.group(3)) * 3600 + int(m.group(4)) * 60 + int(m.group(5))
        if m.group(7) and m.group(8):
            p.files_done = int(m.group(8)) - int(m.group(7))
    if p.state == "done":
        p.done_bytes, p.files_done = p.total_bytes, p.files_total
    p.resubmits = int(parts[3].strip()) if parts[3].strip().isdigit() else 0
    p.detail = parts[4].strip() if p.state == "failed" else detail(p)
    p.again = LOST not in p.detail
    return p


def detail(p: Progress) -> str:
    gb = 1024 ** 3
    if p.state in ("filtering", "trying"):
        return t("backend.backup.makingList")
    if p.state == "tried":
        return t("backend.backup.ready")
    if p.state == "copying":
        done = f"{p.done_bytes / gb:.1f}"
        if p.eta_s:
            return t("backend.backup.gbDoneLeft", gb=done, left=duration_text(max(p.eta_s, 60)))
        return t("backend.backup.gbDone", gb=done)
    if p.state == "verifying":
        return t("backend.backup.verifying")
    if p.state == "resubmitted":
        return t("backend.backup.resubmitted")
    if p.state == "done":
        return t("backend.backup.copyEnded")  # not Done: files can be missing, which the result tells
    if p.state == "cancelled":
        return t("backend.backup.copyStopped")
    return ""


def parse_result(text: str) -> Result:
    if not text.strip():  # not written yet
        return Result()
    try:
        d = json.loads(text)
    except ValueError as e:
        applog.note(f"backup: the copy's result.json can't be read: {e}")
        return Result()
    if not isinstance(d, dict):  # 2026-12-06: anything but an object raised AttributeError here
        applog.note(f"backup: the copy's result.json isn't an object but {type(d).__name__}")
        return Result()
    r = Result(**{k: v for k, v in d.items() if k in Result.__dataclass_fields__})
    for kind in ("busy", "failed", "differ", "gone"):  # an older job wrote no counts
        setattr(r, f"{kind}_count", max(getattr(r, f"{kind}_count") or 0, len(getattr(r, kind) or [])))
    return r

