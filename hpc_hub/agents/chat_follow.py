"""Which of a folder's chats goes on in a Claude tab. The tab's tmux name has the first 8 characters of the chat it
started with; /clear, /resume and /branch then go on in another file, and other tabs write to the same folder.

- While Claude runs, it says so itself: ~/.claude/sessions/<pid>.json has the chat (sessionId) and the tmux session
  and pane it runs in, written anew at each change (seen in Claude Code 2.1.292 to 2.1.355).
- Once it ended: a chat begun by /clear names the one before it ("derived-from", via "clear"), and the one before was
  last written then. A chat written again later was taken up again, so it goes on itself.
- An older Claude says neither: the first chat begun after you sent /clear, for as long as the view asks (ago)."""

# Python for the scripts that run on the cluster (3.6+), which define root (~/.claude/projects, its real path).
NOW_IN = r'''
import calendar, glob, json, os, re, time
def f_name(p):
    return os.path.basename(p)[:-len(".jsonl")]
def f_time(p):
    try:
        return os.path.getmtime(p)
    except OSError:  # quiet: gone since it was listed
        return 0
def f_begun(p):
    """When a chat began (0: it doesn't say), and the chats /clear left for it, the latest first."""
    at, left = 0, []
    try:
        with open(p, "rb") as f:
            rows = [f.readline(1 << 20) for _ in range(30)]
    except OSError:  # quiet: gone since it was listed
        rows = []
    for raw in rows:
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:  # quiet: a line still being written, or a very long one
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") == "derived-from" and isinstance(d.get("sessions"), list):
            left = [str(x.get("id")) for x in d["sessions"] if isinstance(x, dict) and x.get("via") == "clear"]
        if not at and isinstance(d.get("timestamp"), str):
            try:
                at = calendar.timegm(time.strptime(d["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
            except ValueError:  # quiet: not a time
                pass
    return at, left
def f_running(session):
    """The chat of the Claude in this tmux session ("" when none says so), and those of the other sessions."""
    mine, others = [], set()
    for p in glob.glob(os.path.expanduser("~/.claude/sessions/*.json")):
        try:
            with open(p) as f:
                d = json.load(f)
        except (OSError, ValueError):  # quiet: gone, or being written
            continue
        if not isinstance(d, dict) or d.get("kind") != "interactive":
            continue
        name, _, pane = str(d.get("tmux") or "").rpartition(":")
        m, chat = re.match(r"@(\d+)\.%(\d+)$", pane), str(d.get("sessionId"))
        if not m or not re.match(r"[0-9a-fA-F-]{36}$", chat):
            continue
        if name == session:  # the agents of a Claude have panes after its own; one that was killed is still listed
            begun = d.get("startedAt")
            mine.append((int(m.group(1)), -int(m.group(2)), begun if isinstance(begun, (int, float)) else 0, chat))
        else:
            others.add(chat)
    return (max(mine)[3] if mine else ""), others
def now_in(session, path, ago=0):
    """The file of the chat that goes on in the tab, from the one it had (path, "" for none)."""
    chat, others = f_running(session) if session else ("", set())
    if chat:
        found = [p for p in glob.glob(os.path.join(root, "*", chat + ".jsonl"))
                 if os.path.realpath(p).startswith(root + os.sep)]
        return max(found, key=f_time) if found else path
    seen = set()
    while path and path not in seen:
        seen.add(path)
        last, nexts = f_time(path) - 30, []
        near = [p for p in glob.glob(os.path.join(os.path.dirname(path), "*.jsonl"))
                if p not in seen and f_name(p) not in others and os.path.realpath(p).startswith(root + os.sep)]
        for p in near:
            if f_time(p) >= last:
                at, left = f_begun(p)
                if left[:1] == [f_name(path)] and at >= last:
                    nexts.append((at, p))
        if nexts:
            path = max(nexts)[1]
        elif ago and len(seen) == 1:
            since = time.time() - ago - 2
            if f_begun(path)[0] < since:
                begun = [(f_begun(p), p) for p in near if f_time(p) >= since]
                begun = [(at, p) for (at, left), p in begun if at >= since and not left]
                path = min(begun)[1] if begun else path
            break
    return path
'''
