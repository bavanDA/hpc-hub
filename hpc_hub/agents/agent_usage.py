"""Read each AI agent's own local usage/quota records on a cluster without spending any API quota."""

import json
import shlex

from ..core.ssh import SshMaster
from ..core.text import t
from .catalog import BY_ID

# Runs on the cluster (python3 3.6+). Reads only non-secret local records written by Claude Code, Codex,
# Antigravity (agy), and Cursor. Never reads credential files or spends any API/model quota.
SCRIPT = r'''
import calendar, glob, json, os, re, shutil, subprocess, time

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
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?", s)
        if m:
            ts = int(calendar.timegm(tuple(int(x) for x in m.groups()[:6]) + (0, 0, 0)))
            tz = m.group(7) or ""
            if tz and tz != "Z":
                sign = 1 if tz[0] == "+" else -1
                ts -= sign * (int(tz[1:3]) * 3600 + int(tz[-2:]) * 60)
            return ts
    return 0

def window(kind, n, model, left, rs):
    """One limit window. kind week/hours/minutes/named; the desktop turns it into words (en.json)."""
    return {"kind": kind, "n": n, "model": model, "left": left, "resets_at": rs, "reset_since": bool(rs and rs <= now)}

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

def add_claude_cached(path, windows, seen_labels):
    """Read only cachedUsageUtilization from Claude Code's config json (never auth/account keys)."""
    if not os.path.isfile(path):
        return 0
    try:
        mtime = int(os.path.getmtime(path))
        with open(path, encoding="utf-8", errors="replace") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return 0
    if not isinstance(d, dict):
        return 0
    cu = d.get("cachedUsageUtilization")
    if not isinstance(cu, dict):
        return 0
    util = cu.get("utilization")
    if not isinstance(util, dict):
        return 0
    as_of = parse_ts(cu.get("fetchedAtMs") or cu.get("fetched_at_ms") or cu.get("fetchedAt"))
    bd = util.get("seven_day_breakdown")
    if not as_of and isinstance(bd, dict):
        as_of = parse_ts(bd.get("as_of"))
    as_of = as_of or mtime
    limits = util.get("limits")
    if isinstance(limits, list):
        for item in limits:
            if not isinstance(item, dict):
                continue
            grp = str(item.get("group") or item.get("kind") or "").lower()
            if "week" in grp or "seven" in grp:
                kind, n = "week", 0
            elif "5h" in grp or "five" in grp or "session" in grp:
                kind, n = "hours", 5
            else:
                continue
            model = ""
            scope = item.get("scope")
            if isinstance(scope, dict) and isinstance(scope.get("model"), dict):
                model = str(scope["model"].get("display_name") or scope["model"].get("name") or "").strip()
            if not model and "scoped" in str(item.get("kind") or "").lower():
                sk = str(item.get("scope_key") or "").strip()
                if sk:
                    model = sk[:1].upper() + sk[1:]
            label = (kind, n, model)
            if label in seen_labels:
                continue
            pct = item.get("percent")
            if pct is None:
                pct = item.get("percent_precise")
            left = pct_left(pct)
            if left is not None:
                rs = parse_ts(item.get("resets_at") or item.get("resetsAt"))
                windows.append(window(kind, n, model, left, rs))
                seen_labels.add(label)
    mapping = (
        ("seven_day", ("week", 0, "")),
        ("seven_day_opus", ("week", 0, "Opus")),
        ("seven_day_fable", ("week", 0, "Fable")),
        ("fable", ("week", 0, "Fable")),
        ("seven_day_sonnet", ("week", 0, "Sonnet")),
        ("five_hour", ("hours", 5, "")),
    )
    for key, label in mapping:
        info = util.get(key)
        if isinstance(info, dict) and label not in seen_labels:
            u = info.get("utilization")
            if u is None:
                u = info.get("utilization_precise")
            if u is None:
                u = info.get("used_percent")
            left = pct_left(u)
            if left is not None:
                rs = parse_ts(info.get("resets_at") or info.get("resetsAt"))
                windows.append(window(*label, left, rs))
                seen_labels.add(label)
    return as_of if windows else 0

# 1. Claude Code (~/.claude.json + ~/.claude)
claude_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
claude_jsons = [os.path.join(claude_dir, ".claude.json"), os.path.join(home, ".claude.json")]
if os.path.isdir(claude_dir) or any(os.path.isfile(p) for p in claude_jsons):
    windows = []
    as_of = 0
    plan = ""
    seen_labels = set()
    for jp in claude_jsons:
        got_ts = add_claude_cached(jp, windows, seen_labels)
        if got_ts:
            as_of = max(as_of, got_ts)
            break
    if not windows and os.path.isdir(claude_dir):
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
                rl = d.get("rate_limits") or d.get("rateLimits")
                if isinstance(rl, dict):
                    mapping = (
                        ("seven_day", ("week", 0, "")),
                        ("seven_day_opus", ("week", 0, "Opus")),
                        ("seven_day_fable", ("week", 0, "Fable")),
                        ("fable", ("week", 0, "Fable")),
                        ("seven_day_sonnet", ("week", 0, "Sonnet")),
                        ("five_hour", ("hours", 5, "")),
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
                                windows.append(window(*label, left, rs))
                                seen_labels.add(label)
                                as_of = max(as_of, mtime)
                ql = d.get("quotaLimits")
                if isinstance(ql, dict) and ql.get("status") == "rejected":
                    rt = str(ql.get("rateLimitType") or "")
                    label = ("hours", 5, "") if "five" in rt else ("week", 0, "")
                    if label not in seen_labels:
                        rs = parse_ts(ql.get("resetsAt") or ql.get("resets_at"))
                        windows.append(window(*label, 0, rs))
                        seen_labels.add(label)
                        as_of = max(as_of, mtime)
                msg = d.get("message")
                txt = msg.get("content") if isinstance(msg, dict) and isinstance(msg.get("content"), str) else ""
                if "local-command-stdout" in txt and ("% used" in txt or "% left" in txt):
                    pat = r"(Current session|Current week(?:\s*\([^)]+\))?)[^\n]*?(\d{1,3})%\s*(used|left)"
                    for m in re.finditer(pat, txt, re.I):
                        kind, num, unit = m.group(1), int(m.group(2)), m.group(3).lower()
                        if "session" in kind.lower():
                            label = ("hours", 5, "")
                        elif "(" in kind:
                            label = ("week", 0, kind.split("(", 1)[1].rstrip(")").strip())
                        else:
                            label = ("week", 0, "")
                        if label not in seen_labels:
                            left = num if unit == "left" else max(0, 100 - num)
                            windows.append(window(*label, left, 0))
                            seen_labels.add(label)
                            as_of = max(as_of, mtime)
            if windows:
                break
    agents.append({"id": "claude", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

# 2. Codex / ChatGPT ($CODEX_HOME or ~/.codex)
codex_dir = os.environ.get("CODEX_HOME") or os.path.join(home, ".codex")
if os.path.isdir(codex_dir):
    windows = []
    as_of = 0
    plan = ""
    candidates = []
    for sub in ("sessions", "archived_sessions"):
        root_sub = os.path.join(codex_dir, sub)
        if not os.path.isdir(root_sub):
            continue
        for dirpath, _dirs, filenames in os.walk(root_sub):
            for fn in filenames:
                if fn.endswith(".jsonl"):
                    fp = os.path.join(dirpath, fn)
                    try:
                        candidates.append((os.path.getmtime(fp), fp))
                    except OSError:
                        pass
    candidates.sort(reverse=True)
    for mtime_f, path in candidates[:25]:
        mtime = int(mtime_f)
        for limit in (262144, 4194304):
            for raw in reversed(tail_lines(path, max_bytes=limit)):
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
                found = []
                for slot in ("secondary", "primary"):
                    info = rl.get(slot)
                    if not isinstance(info, dict):
                        continue
                    left = pct_left(info.get("used_percent"))
                    if left is None:
                        continue
                    mins = int(info.get("window_minutes") or 0)
                    if mins >= 10000:
                        label = ("week", 0)
                    elif mins >= 240:
                        label = ("hours", int(round(mins / 60.0)))
                    elif mins > 0:
                        label = ("minutes", mins)
                    else:
                        label = ("week", 0) if slot == "secondary" else ("hours", 5)
                    found.append(window(label[0], label[1], "", left, parse_ts(info.get("resets_at"))))
                if found:
                    pt = str(rl.get("plan_type") or "").strip()
                    if pt:
                        plan = pt
                    as_of = parse_ts(d.get("timestamp")) or mtime
                    windows = found
                    break
            if windows or os.path.getsize(path) <= limit:
                break
        if windows:
            break
    agents.append({"id": "codex", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

# 3. Antigravity (~/.gemini/antigravity-cli + `agy usage --json`)
agy_dir = os.path.join(home, ".gemini", "antigravity-cli")
if os.path.isdir(agy_dir):
    agy_bin = next((p for p in (
        shutil.which("agy"),
        os.path.join(home, ".local", "bin", "agy"),
        os.path.join(agy_dir, "bin", "agy"),
    ) if p and os.path.isfile(p) and os.access(p, os.X_OK)), None)
    windows = []
    untouched = []
    as_of = 0
    plan = ""
    if os.path.isdir(agy_dir):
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
                            windows.append(dict(window("named", 0, "", left, rs), label=label))
    if not windows and not untouched and agy_bin:
        try:
            proc = subprocess.run([agy_bin, "usage", "--json"], capture_output=True, text=True, timeout=8)
            out = (proc.stdout or "").strip()
            if proc.returncode == 0 and out:
                d = json.loads(out.splitlines()[-1])
                groups = ((d.get("command") or {}).get("data") or {}).get("groups") or []
                for g in groups:
                    if not isinstance(g, dict):
                        continue
                    gname = str(g.get("name") or "").strip()
                    gl = gname.lower()
                    if "gemini" in gl:
                        model = "Gemini"
                    elif "claude" in gl and "gpt" in gl:
                        model = "Claude & GPT"
                    else:
                        model = re.sub(r"\s+models$", "", gname, flags=re.I).strip()
                    for b in g.get("buckets") or []:
                        if not isinstance(b, dict):
                            continue
                        frac = b.get("remaining_fraction")
                        if frac is None:
                            frac = b.get("remainingFraction")
                        if not isinstance(frac, (int, float)):
                            continue
                        left = max(0, min(100, int(round(frac * 100 if frac <= 1.0 else frac))))
                        rs = parse_ts(b.get("reset_time") or b.get("resetTime") or b.get("resets_at"))
                        win = str(b.get("window") or "").lower()
                        if win in ("weekly", "week", "7d"):
                            kind, n = "week", 0
                        elif re.match(r"^(\d+)h$", win):
                            kind, n = "hours", int(re.match(r"^(\d+)h$", win).group(1))
                        elif re.match(r"^(\d+)m$", win):
                            kind, n = "minutes", int(re.match(r"^(\d+)m$", win).group(1))
                        else:
                            kind, n = "named", 0
                        if left == 100 and not rs:
                            untouched.append({"kind": kind, "n": n, "model": model, "label": str(b.get("name") or "")})
                        else:
                            w = window(kind, n, model, left, rs)
                            if kind == "named":
                                w["label"] = str(b.get("name") or model)
                            windows.append(w)
                if windows or untouched:
                    as_of = int(now)
                    windows.sort(key=lambda x: (0 if x["kind"] == "week" else 1 if x["kind"] == "hours" else 2))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    agents.append({"id": "agy", "plan": plan, "as_of": as_of,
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
                plan = tier.strip()
    agents.append({"id": "cursor", "plan": plan, "as_of": as_of,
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
    except (ValueError, IndexError):
        return {"agents": []}
    if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
        return {"agents": []}
    return {"agents": [_words(a) for a in data["agents"] if isinstance(a, dict) and a.get("id") in BY_ID]}


def _label(w: dict) -> str:
    """A window's name in words: Weekly, Weekly · Opus, 5-hour, 5-hour · Gemini, 30-min, or Antigravity's label."""
    kind, n, model = w.get("kind"), w.get("n") or 0, str(w.get("model") or "")
    if kind == "week":
        return t("backend.agents.usage.weekModel", model=model) if model else t("backend.agents.usage.week")
    if kind == "hours":
        return t("backend.agents.usage.hoursModel", n=n, model=model) if model else t("backend.agents.usage.hours", n=n)
    if kind == "minutes":
        return (t("backend.agents.usage.minutesModel", n=n, model=model)
                if model else t("backend.agents.usage.minutes", n=n))
    return str(w.get("label") or "")


def _words(a: dict) -> dict:
    """One agent's card as the app shows it: its name and plan, and each window's name, in words from en.json."""
    plan = str(a.get("plan") or "").strip()
    return {
        "id": a["id"], "name": BY_ID[a["id"]].name,
        "plan": t("backend.agents.usage.plan", plan=plan[:1].upper() + plan[1:]) if plan else "",
        "as_of": a.get("as_of") or 0,
        "windows": [{"label": _label(w), "left": w.get("left", 0), "resets_at": w.get("resets_at") or 0,
                     "reset_since": bool(w.get("reset_since"))} for w in a.get("windows") or [] if isinstance(w, dict)],
        "untouched": [_label(x) if isinstance(x, dict) else str(x) for x in a.get("untouched") or []],
    }
