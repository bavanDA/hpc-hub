"""Continue on an ended ChatGPT (Codex) tab (2026-11-25, the owner: "where is the continue button"): the Codex chat
the tab had, found on the cluster also after its session and its job ended, so codex resume picks it up.

Codex picks a new chat's id itself and saves it as ~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl, the
first line a session_meta record {id, cwd, timestamp}. tools.agent_start names the tab hpchub-codex-<job>-<tag>:
- tag = the chat id's first 8 characters when it resumed a chat. Codex's ids start with the time (UUIDv7), so
  chats started within a minute of each other share them: the one written during the tab's job is it.
- tag = HHMMSS, this computer's clock when it started a new one. The chat is the one Codex started then: the first
  after that moment (on a day the job ran, from sacct) and within minutes of it, best in the folder the tab's title
  names. A chat started later is some later tab's, also in the same folder."""

import json
import posixpath
import re
import shlex
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo

from ..core.ssh import SshMaster
from ..core.text import t
from . import chat_view

# host: a server without Slurm; a new chat's tab ends in its start and 4 random hex digits (tmux.stamp), an older
# one's in its start alone, a resumed chat's in the chat id's start
TAB = re.compile(r"^hpchub-codex-(?:(\d+)-|host-)?([0-9a-f]{8}|\d{6})(?:[0-9a-f]{4})?$")
SKEW = 120  # seconds this computer's clock and the cluster's may differ
STARTUP = 300  # Codex starts its chat within this long of the tab (a cold start, an update and a restart)
HALF_HOUR = 1800  # seconds
NONE = "backend.chat.codexSavedNone"

# Runs on the cluster (python3 3.6+). argv: tag, job id ("" for none), "recent" to
# leave out chats not written to lately when the job's start is unknown. Prints one JSON object: the job's start and
# end (epoch seconds, from sacct; 0 when unknown), the cluster's clock, and the rollouts that may be the tab's.
SCRIPT = r'''
import calendar, glob, json, os, re, subprocess, sys, time
tag, job, recent = sys.argv[1], sys.argv[2], sys.argv[3:] == ["recent"]
now = int(time.time())
start = end = 0
if job:
    try:
        env = dict(os.environ, SLURM_TIME_FORMAT="%s")
        out = subprocess.check_output(["sacct", "-j", job, "-X", "-n", "-P", "-o", "Start,End"], env=env,
                                      stderr=subprocess.DEVNULL, timeout=20).decode("utf-8", "replace").split()
        if out:
            parts = (out[0].split("|") + ["", ""])[:2]
            start = int(parts[0]) if parts[0].isdigit() else 0
            end = int(parts[1]) if parts[1].isdigit() else 0
    except (OSError, subprocess.SubprocessError, ValueError):  # quiet: no job, no sacct or it hung: start unknown
        pass
root = os.path.realpath(os.path.expanduser("~/.codex/sessions"))
hexed = len(tag) == 8
since = start - 86400 if start else now - 4 * 86400 if recent else 0  # unknown: all, for look to be sure
found = []
try:
    os.listdir(root)
except FileNotFoundError:  # quiet: no chat was ever saved here
    pass
except OSError as e:  # it can't be read now, which doesn't say that there is no chat
    sys.exit("%s: %s" % (e.filename, e.strerror))
for path in glob.glob(os.path.join(root, "*", "*", "*", "rollout-*.jsonl")):
    name = os.path.basename(path)
    m = re.match(r"rollout-(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)-([0-9a-fA-F-]{36})\.jsonl$", name)
    if not m or not os.path.realpath(path).startswith(root + os.sep):
        continue
    cid = m.group(2).lower()
    try:
        mtime = int(os.path.getmtime(path))
    except OSError:  # quiet: gone while looked at
        continue
    if (hexed and not cid.startswith(tag)) or (not hexed and mtime < since):
        continue
    meta = {}
    try:
        with open(path, "rb") as f:
            line = json.loads(f.readline(8 << 20).decode("utf-8", "replace"))
        if isinstance(line, dict) and line.get("type") == "session_meta" and isinstance(line.get("payload"), dict):
            meta = line["payload"]
    except (OSError, ValueError):  # quiet: no first line yet: its name says when
        pass
    try:
        ts = calendar.timegm(time.strptime(str(meta.get("timestamp", ""))[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:  # quiet: a name with local time, read next
        ts = int(time.mktime(time.strptime(m.group(1), "%Y-%m-%dT%H-%M-%S")))  # the name has local time
    cwd = meta.get("cwd") if isinstance(meta.get("cwd"), str) else ""
    shown = path  # as ~/.codex/sessions/..., also when home is a link (root is where it leads)
    for home in (os.path.expanduser("~"), os.path.realpath(os.path.expanduser("~"))):
        if path.startswith(home + os.sep):
            shown = "~" + path[len(home):]
            break
    found.append({"id": str(meta.get("id") or cid), "ts": ts, "mtime": mtime, "cwd": cwd, "path": shown})
print(json.dumps({"start": start, "end": end, "now": now, "chats": found}))
'''


@dataclass
class Rollout:
    id: str
    ts: int  # when Codex started the chat
    mtime: int  # when it last wrote to it
    cwd: str
    path: str = ""  # the file, ~/.codex/sessions/..., for the Chat view (agents/chat_codex.py)


def parse_tab(session: str) -> tuple[str, str]:
    """(job id, tag) of a ChatGPT tab HPC Hub started; ValueError for any other tab."""
    m = TAB.match(session)
    if not m:
        raise ValueError(t("backend.chat.notOurCodexChat"))
    return m.group(1) or "", m.group(2)


def folder_of(title: str) -> str:
    """The folder name a tab's title gives ("ChatGPT · thesis"): "" when it names none to compare with."""
    name = re.sub(r"^ChatGPT\s*·\s*", "", title or "").strip()
    return "" if name in ("", "~") else name


def _same_folder(r: Rollout, folder: str) -> bool:
    return bool(folder) and posixpath.basename(r.cwd.rstrip("/")) == folder


def moments(hhmmss: str, start: int, end: int, tz: tzinfo | None = None) -> list[int]:
    """Every moment from start to end (epoch seconds) this computer's clock (tz; None: its own zone) read hhmmss:
    the tab started at one of them, on a day its job ran."""
    h, m, s = int(hhmmss[:2]), int(hhmmss[2:4]), int(hhmmss[4:])
    if h > 23 or m > 59 or s > 59:
        return []
    first = datetime.fromtimestamp(start - SKEW, tz)
    at = first.replace(hour=h, minute=m, second=s, microsecond=0)
    if at < first:
        at += timedelta(days=1)
    out = []
    while at.timestamp() <= end + SKEW and len(out) < 400:
        out.append(int(at.timestamp()))
        at += timedelta(days=1)
    return out


def pick(tag: str, chats: list[Rollout], start: int, end: int, folder: str = "",
         tz: tzinfo | None = None) -> Rollout | None:
    """The tab's chat among the rollouts the script found; None when none is it. start/end: the tab's job (or the
    days before now when sacct has no job)."""
    if len(tag) == 8:  # resumed: Codex kept writing to that chat while the job ran
        ours = [c for c in chats if c.id.startswith(tag)]
        if not ours:
            return None
        return min(ours, key=lambda c: (start and c.mtime < start - SKEW, not _same_folder(c, folder), -c.mtime))
    starts = moments(tag, start, end, tz)
    best: tuple | None = None
    for c in chats:
        began = [t for t in starts if t - SKEW <= c.ts <= end + SKEW]
        if not began:
            continue
        gap = max(0, c.ts - max(began))
        if gap > STARTUP:  # long after the tab began: some later tab's, even in the same folder
            continue
        key = (not _same_folder(c, folder), gap)
        if best is None or key < best[0]:
            best = (key, c)
    return best[1] if best else None


def _other_zone(tag: str, chats: list[Rollout], start: int, end: int, folder: str) -> bool:
    """Whether one of them may be the tab's, had a computer in another time zone started it: nearly all
    zones differ by whole half hours, so the minutes and seconds within one still fit. Only a chat begun right after
    the tab counts: with more, a later tab's chat would often be taken for this one's."""
    if not moments(tag, start, start + 86400, timezone.utc):
        return False
    past = (int(tag[2:4]) * 60 + int(tag[4:])) % HALF_HOUR
    return any(start - SKEW <= c.ts <= end + SKEW and (c.ts - past + 10) % HALF_HOUR <= 70
               and (not folder or _same_folder(c, folder)) for c in chats)


def find(ssh: SshMaster, session: str, title: str = "", tz: tzinfo | None = None) -> Rollout | None:
    """The tab's chat, as look finds it. Chat asks again every few seconds, so older chats aren't read for it."""
    return look(ssh, session, title, tz, recent=True)[0]


def look(ssh: SshMaster, session: str, title: str = "", tz: tzinfo | None = None,
         recent: bool = False) -> tuple[Rollout | None, bool]:
    """The chat of a ChatGPT tab (running or ended), or None while Codex has saved none for it. title: the tab's,
    which names its folder. And whether None is sure: without the job's start only the last days are searched, so
    a chat begun before them, at the time of day the tab was, may be its own; so may one that a computer in another time
    zone began."""
    job, tag = parse_tab(session)
    res = ssh.run(f"python3 -I -c {shlex.quote(SCRIPT)} {shlex.quote(tag)} {shlex.quote(job)}"
                  + (" recent" if recent else ""), timeout=60)
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(res.stderr.strip().splitlines()[-1] if res.stderr.strip() else t("backend.chat.notFound"))
    now = int(data.get("now") or 0)
    start, end = int(data.get("start") or 0), int(data.get("end") or 0)
    known = bool(start)
    if not start:  # no job, or sacct no longer knows it: the days before now
        start, end = now - 3 * 86400, now
    elif not end:  # the job still runs (the tab ended, the job didn't)
        end = now
    chats = [Rollout(str(c.get("id", "")), int(c.get("ts") or 0), int(c.get("mtime") or 0), str(c.get("cwd") or ""),
                     str(c.get("path") or ""))
             for c in data.get("chats") or [] if isinstance(c, dict) and c.get("id")]
    found = pick(tag, chats, start, end, folder_of(title), tz)
    if len(tag) == 8 or found:
        return found, True
    sure = known or not any(moments(tag, c.ts - STARTUP, c.ts, tz) for c in chats)
    return None, sure and not _other_zone(tag, chats, start, end, folder_of(title))


def where(ssh: SshMaster, session: str, title: str = "", tz: tzinfo | None = None) -> dict:
    """{chat_id, folder} of an ended ChatGPT tab, for codex resume in the same folder. title: the tab's, which
    names its folder."""
    found, sure = look(ssh, session, title, tz)
    if not found and not sure:
        raise chat_view.NotSure(t("backend.chat.codexNotSure"))
    if not found:
        raise chat_view.NotSaved(t(NONE))
    return {"chat_id": found.id, "folder": found.cwd}
