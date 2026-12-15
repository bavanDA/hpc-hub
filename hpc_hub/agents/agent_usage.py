"""Read each AI agent's own local usage/quota records on a cluster without spending any API quota."""

import json
import shlex

from ..core.ssh import SshMaster

# Runs on the cluster (python3 3.6+). Reads only non-secret local records written by Claude Code, Codex,
# Antigravity (agy), and Cursor. Never makes network calls or reads credential files.
SCRIPT = r'''
import glob, json, os, re, time

now = time.time()
home = os.path.expanduser("~")
agents = []

def pct_left(used):
    try:
        return max(0, min(100, int(round(100.0 - float(used)))))
    except (TypeError, ValueError):
        return None

def parse_ts(val):
    if isinstance(val, (int, float)):
        return int(val / 1000) if val > 1e12 else int(val)
    if isinstance(val, str) and val:
        s = val.strip()
        if s.isdigit():
            n = int(s)
            return int(n / 1000) if n > 1e12 else n
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", s)
        if m:
            import calendar
            return int(calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0)))
    return 0

def tail_lines(path, max_bytes=262144):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []

# 1. Claude Code (~/.claude)
claude_dir = os.path.join(home, ".claude")
if os.path.isdir(claude_dir):
    windows = []
    as_of = 0
    plan = ""
    seen_labels = set()
    files = sorted(glob.glob(os.path.join(claude_dir, "projects", "*", "*.jsonl")),
                   key=os.path.getmtime, reverse=True)[:16]
    for path in files:
        mtime = int(os.path.getmtime(path))
        for raw in reversed(tail_lines(path)):
            if not any(k in raw for k in (
                "rate_limits", "rateLimits", "quotaLimits", "five_hour", "seven_day", "% used", "% left"
            )):
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            # Structured rate_limits / rateLimits dict (five_hour, seven_day, seven_day_opus, seven_day_sonnet, fable)
            rl = d.get("rate_limits") or d.get("rateLimits")
            if isinstance(rl, dict):
                mapping = (
                    ("seven_day", "Weekly"),
                    ("seven_day_opus", "Weekly · Opus"),
                    ("seven_day_fable", "Weekly · Fable"),
                    ("fable", "Weekly · Fable"),
                    ("seven_day_sonnet", "Weekly · Sonnet"),
                    ("five_hour", "5-hour"),
                )
                for key, label in mapping:
                    info = rl.get(key)
                    if isinstance(info, dict) and label not in seen_labels:
                        u = info.get("utilization")
                        if u is None:
                            u = info.get("used_percent")
                        left = pct_left(u * 100 if isinstance(u, (int, float)) and u <= 1.0 else u)
                        if left is not None:
                            rs = parse_ts(info.get("resets_at") or info.get("resetsAt"))
                            windows.append({"label": label, "left": left, "resets_at": rs,
                                            "reset_since": bool(rs and rs <= now)})
                            seen_labels.add(label)
                            as_of = max(as_of, mtime)
            # Explicit quotaLimits rejection snapshot
            ql = d.get("quotaLimits")
            if isinstance(ql, dict) and ql.get("status") == "rejected":
                rt = str(ql.get("rateLimitType") or "")
                label = "5-hour" if "five" in rt else "Weekly"
                if label not in seen_labels:
                    rs = parse_ts(ql.get("resetsAt") or ql.get("resets_at"))
                    windows.append({"label": label, "left": 0, "resets_at": rs,
                                    "reset_since": bool(rs and rs <= now)})
                    seen_labels.add(label)
                    as_of = max(as_of, mtime)
            # /usage local-command-stdout text if captured in transcript
            msg = d.get("message")
            txt = msg.get("content") if isinstance(msg, dict) and isinstance(msg.get("content"), str) else ""
            if "local-command-stdout" in txt and ("% used" in txt or "% left" in txt):
                pat = r"(Current session|Current week(?:\s*\([^)]+\))?)[^\n]*?(\d{1,3})%\s*(used|left)"
                for m in re.finditer(pat, txt, re.I):
                    kind, num, unit = m.group(1), int(m.group(2)), m.group(3).lower()
                    if "session" in kind.lower():
                        label = "5-hour"
                    elif "(" in kind:
                        label = "Weekly · " + kind.split("(", 1)[1].rstrip(")")
                    else:
                        label = "Weekly"
                    if label not in seen_labels:
                        left = num if unit == "left" else max(0, 100 - num)
                        windows.append({"label": label, "left": left, "resets_at": 0, "reset_since": False})
                        seen_labels.add(label)
                        as_of = max(as_of, mtime)
        if windows:
            break
    agents.append({"id": "claude", "name": "Claude", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

# 2. Codex / ChatGPT (~/.codex)
codex_dir = os.path.join(home, ".codex")
if os.path.isdir(codex_dir):
    windows = []
    as_of = 0
    plan = ""
    files = sorted(glob.glob(os.path.join(codex_dir, "sessions", "*", "*", "*", "rollout-*.jsonl")),
                   key=os.path.getmtime, reverse=True)[:10]
    for path in files:
        mtime = int(os.path.getmtime(path))
        for raw in reversed(tail_lines(path)):
            if '"rate_limits"' not in raw:
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            p = d.get("payload") if isinstance(d, dict) else None
            rl = p.get("rate_limits") if isinstance(p, dict) else None
            if not isinstance(rl, dict):
                continue
            pt = str(rl.get("plan_type") or "").strip()
            if pt:
                plan = pt.capitalize() + " plan"
            as_of = parse_ts(d.get("timestamp")) or mtime
            for slot in ("secondary", "primary"):
                info = rl.get(slot)
                if not isinstance(info, dict):
                    continue
                left = pct_left(info.get("used_percent"))
                if left is None:
                    continue
                mins = int(info.get("window_minutes") or 0)
                if mins >= 10000:
                    label = "Weekly"
                elif mins >= 240:
                    label = f"{round(mins / 60)}-hour"
                elif mins > 0:
                    label = f"{mins}-min"
                else:
                    label = "Weekly" if slot == "secondary" else "5-hour"
                rs = parse_ts(info.get("resets_at"))
                windows.append({"label": label, "left": left, "resets_at": rs,
                                "reset_since": bool(rs and rs <= now)})
            if windows:
                break
        if windows:
            break
    agents.append({"id": "codex", "name": "Codex", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

# 3. Antigravity (~/.gemini/antigravity-cli)
agy_dir = os.path.join(home, ".gemini", "antigravity-cli")
if os.path.isdir(agy_dir):
    windows = []
    untouched = []
    as_of = 0
    plan = ""
    # Check any cached quota json in cache/ or root (non-secret)
    for path in sorted(glob.glob(os.path.join(agy_dir, "cache", "*.json")) +
                       glob.glob(os.path.join(agy_dir, "*.json")), key=os.path.getmtime, reverse=True):
        bn = os.path.basename(path).lower()
        if any(s in bn for s in ("auth", "token", "cred", "secret", "key")):
            continue
        try:
            d = json.load(open(path, encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        buckets = d.get("buckets") or d.get("quotas") or d.get("quota") or d.get("windows")
        if isinstance(buckets, list):
            as_of = max(as_of, int(os.path.getmtime(path)))
            for b in buckets:
                if not isinstance(b, dict):
                    continue
                label = str(b.get("label") or b.get("name") or "").strip()
                frac = b.get("remainingFraction")
                if frac is None:
                    frac = b.get("remaining_fraction")
                if label and isinstance(frac, (int, float)):
                    left = max(0, min(100, int(round(frac * 100 if frac <= 1.0 else frac))))
                    rs = parse_ts(b.get("resetTime") or b.get("reset_time") or b.get("resets_at"))
                    if left == 100 and not rs:
                        untouched.append(label)
                    else:
                        windows.append({"label": label, "left": left, "resets_at": rs,
                                        "reset_since": bool(rs and rs <= now)})
    agents.append({"id": "agy", "name": "Antigravity", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": untouched})

# 4. Cursor (~/.cursor)
cursor_dir = os.path.join(home, ".cursor")
if os.path.isdir(cursor_dir):
    windows = []
    as_of = 0
    plan = ""
    for fn in ("agent-cli-state.json", "cli-config.json"):
        p = os.path.join(cursor_dir, fn)
        if not os.path.isfile(p):
            continue
        try:
            d = json.load(open(p, encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            tier = d.get("plan") or d.get("tier") or d.get("membershipType")
            if isinstance(tier, str) and tier.strip():
                plan = tier.strip().capitalize() + " plan"
    agents.append({"id": "cursor", "name": "Cursor", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

print(json.dumps({"agents": agents}))
'''


def read(ssh: SshMaster) -> dict:
    """Read local usage/quota records for installed AI agents on the cluster."""
    res = ssh.read(f"python3 -c {shlex.quote(SCRIPT)}", timeout=20)
    if res.returncode != 0 or not (res.stdout or "").strip():
        return {"agents": []}
    try:
        data = json.loads(res.stdout.strip().splitlines()[-1])
        return data if isinstance(data, dict) and isinstance(data.get("agents"), list) else {"agents": []}
    except (ValueError, IndexError):
        return {"agents": []}
