"""Read each AI agent's own local usage/quota records on a cluster without spending any API quota."""

import json
import shlex

from ..core.ssh import SshMaster
from ..core.text import t
from .catalog import BY_ID

# Runs on the cluster (python3 3.6+). Reads only non-secret local records written by Claude Code, Codex,
# Antigravity (agy), and Cursor. Never reads credential files or spends any API/model quota.
# argv "fresh" (a click on Usage): Claude's numbers are asked of Claude Code (`claude -p /usage`) and Codex's
# numbers are asked of Codex (`codex app-server` account/rateLimits/read), both local metadata queries that run no
# model and spend no tokens; the running chats are never touched.
SCRIPT = r'''
import calendar, glob, json, os, re, shutil, signal, subprocess, sys, threading, time
def aged(paths):  # (mtime, path), oldest first; one gone since it was listed (or a link to nothing) is left out
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:  # quiet: gone since glob listed it, or a link to nothing: not a chat to show
            pass
    return sorted(out)

now = time.time()
FRESH = "fresh" in sys.argv[1:]
# the desktop waits 20 s for this whole script (34 s when fresh); stay well inside it
deadline = now + (26 if FRESH else 14)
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

def small_json(path, cap=1048576):
    """A json file's content, or None when it is missing, bad, or bigger than cap bytes."""
    try:
        if os.path.getsize(path) > cap:
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None

def file_nonempty(path):
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 2
    except OSError:
        return False

def claude_cached(path, cap=4194304):
    """Only the cachedUsageUtilization value of Claude Code's config json, never the rest (account, history).
    The file can be tens of MB: a bigger one than cap is skipped."""
    try:
        if os.path.getsize(path) > cap:
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return None
    dec = json.JSONDecoder()
    for m in re.finditer(r'"cachedUsageUtilization"\s*:\s*', txt):
        try:
            val = dec.raw_decode(txt, m.end())[0]
        except ValueError:
            continue
        if isinstance(val, dict) and isinstance(val.get("utilization"), dict):
            return val
    return None

def run_bounded(argv, secs, env=None):
    """(returncode, stdout) of a command cut off after secs with all its children, or None."""
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         universal_newlines=True, start_new_session=True, env=env)
    try:
        out = p.communicate(timeout=secs)[0]
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (AttributeError, OSError):
            p.kill()
        # wait for it alone: a child that slipped out of its group may still hold the output open
        p.wait()
        p.stdout.close()
        return None
    return p.returncode, out

def newest_files(root, suffix, max_entries):
    """(mtime, path) of the newest-named files under root, looking at most max_entries folder entries:
    Codex keeps rollouts in dated folders (sessions/2026/12/15) and dated names, so names sort by time."""
    found = []
    seen = 0
    stack = [root]
    while stack and seen < max_entries:
        folder = stack.pop()
        try:
            names = sorted(os.listdir(folder), reverse=True)
        except OSError:
            continue
        subs = []
        for name in names:
            seen += 1
            if seen > max_entries:
                break
            path = os.path.join(folder, name)
            if name.endswith(suffix):
                try:
                    found.append((os.path.getmtime(path), path))
                except OSError:
                    pass
            elif os.path.isdir(path):
                subs.append(path)
        stack.extend(reversed(subs))
    return found

def add_limits(limits, windows, seen_labels):
    """Claude Code's usage rows (cachedUsageUtilization.utilization.limits, or /usage's usage_report), in its order."""
    if not isinstance(limits, list):
        return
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

def add_claude_cached(path, windows, seen_labels):
    """Read only cachedUsageUtilization from Claude Code's config json (never auth/account keys)."""
    if not os.path.isfile(path):
        return 0
    try:
        mtime = int(os.path.getmtime(path))
    except OSError:
        return 0
    cu = claude_cached(path)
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
    add_limits(util.get("limits"), windows, seen_labels)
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

def claude_bin():
    for p in (shutil.which("claude"), os.path.join(home, ".local", "bin", "claude"),
              os.path.join(home, ".claude", "local", "claude")):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None

def claude_now(windows, seen_labels):
    """Claude Code's /usage, asked now by a separate `claude -p /usage`: a local command (no model, no tokens) in
    its own process, never typed into the running chat, without the person's settings, hooks or MCP servers.
    Claude Code also writes the answer to its config json, so later reads see it too. Its time, or 0."""
    exe = claude_bin()
    secs = min(12, deadline - time.time() - 8)  # leave the other agents their time
    if not exe or secs < 3:
        return 0
    got = run_bounded([exe, "-p", "/usage", "--output-format", "stream-json", "--verbose",
                       "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""],
                      secs, dict(os.environ, DISABLE_AUTOUPDATER="1"))
    if not got or got[0] != 0:
        return 0
    for raw in got[1].splitlines():
        if '"usage_report"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        rep = d.get("usage_report") if isinstance(d, dict) else None
        rl = rep.get("rate_limits") if isinstance(rep, dict) else None
        add_limits(rl.get("limits") if isinstance(rl, dict) else None, windows, seen_labels)
        if windows:
            return int(time.time())
    return 0

# 1. Claude Code (~/.claude.json + ~/.claude)
def read_claude():
    claude_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
    claude_jsons = [os.path.join(claude_dir, ".claude.json"), os.path.join(home, ".claude.json")]
    if not (os.path.isdir(claude_dir) or any(os.path.isfile(p) for p in claude_jsons)):
        return
    windows = []
    as_of = 0
    plan = ""
    seen_labels = set()
    if FRESH:
        as_of = claude_now(windows, seen_labels)
    if not windows:
        # both may be there (CLAUDE_CONFIG_DIR set in one shell, not in another): the one fetched last is current
        for jp in claude_jsons:
            got_w, got_seen = [], set()
            got_ts = add_claude_cached(jp, got_w, got_seen)
            if got_ts > as_of:
                as_of, windows, seen_labels = got_ts, got_w, got_seen
    if not windows and os.path.isdir(claude_dir):
        files = list(reversed(aged(glob.glob(os.path.join(claude_dir, "projects", "*", "*.jsonl")))))[:16]
        for when, path in files:
            mtime = int(when)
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
    signed_in = (bool(os.environ.get("ANTHROPIC_API_KEY"))
                 or file_nonempty(os.path.join(claude_dir, ".credentials.json")))
    if not windows and not signed_in:
        return
    agents.append({"id": "claude", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

# 2. Codex / ChatGPT ($CODEX_HOME or ~/.codex)
def codex_bin():
    for p in (shutil.which("codex"), os.path.join(home, ".local", "bin", "codex")):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None

def parse_codex_limits(rl):
    if not isinstance(rl, dict):
        return [], ""
    found = []
    for slot in ("secondary", "primary"):
        info = rl.get(slot)
        if not isinstance(info, dict):
            continue
        used = info.get("used_percent")
        if used is None:
            used = info.get("usedPercent")
        left = pct_left(used)
        if left is None:
            continue
        mins = int(info.get("window_minutes") or info.get("windowDurationMins") or 0)
        if mins >= 10000:
            label = ("week", 0)
        elif mins >= 240:
            label = ("hours", int(round(mins / 60.0)))
        elif mins > 0:
            label = ("minutes", mins)
        else:
            label = ("week", 0) if slot == "secondary" else ("hours", 5)
        rs = parse_ts(info.get("resets_at") or info.get("resetsAt"))
        found.append(window(label[0], label[1], "", left, rs))
    plan = str(rl.get("plan_type") or rl.get("planType") or "").strip()
    return found, plan

def codex_now():
    """Ask Codex CLI's app-server for current account rate limits (no model, no tokens) so browser/other-machine
    ChatGPT usage updates immediately on Refresh instead of showing stale local rollout logs."""
    exe = codex_bin()
    secs = min(8, deadline - time.time() - 5)  # leave time for the remaining agents
    if not exe or secs < 2:
        return [], "", 0
    try:
        p = subprocess.Popen(
            [exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            universal_newlines=True, start_new_session=os.name == "posix",
        )
    except OSError:
        return [], "", 0

    def kill_proc():
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (AttributeError, OSError):
            try:
                p.kill()
            except OSError:
                pass  # quiet: it has already exited

    def read_id(want):
        while True:
            raw = p.stdout.readline()
            if not raw:
                return None
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == want:
                return msg

    timer = threading.Timer(secs, kill_proc)
    timer.daemon = True
    timer.start()
    try:
        p.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"clientInfo": {"name": "hpc-hub", "title": "HPC Hub", "version": "1.0"}},
        }) + "\n")
        p.stdin.flush()
        init = read_id(1)
        if not isinstance(init, dict) or "error" in init:
            return [], "", 0
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "initialized", "params": {}}) + "\n")
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}}) + "\n")
        p.stdin.flush()
        ans = read_id(2)
        res = ans.get("result") if isinstance(ans, dict) else None
        if not isinstance(res, dict):
            return [], "", 0
        rl = res.get("rateLimits") or res.get("rate_limits")
        if not isinstance(rl, dict):
            by_id = res.get("rateLimitsByLimitId") or res.get("rate_limits_by_limit_id")
            if isinstance(by_id, dict):
                rl = by_id.get("codex") or next((v for v in by_id.values() if isinstance(v, dict)), None)
        found, plan = parse_codex_limits(rl)
        return (found, plan, int(time.time())) if found else ([], "", 0)
    except (OSError, ValueError):
        return [], "", 0
    finally:
        timer.cancel()
        kill_proc()
        for pipe in (p.stdin, p.stdout):
            try:
                pipe.close()
            except OSError:
                pass  # quiet: a pipe to a killed process may fail to flush
        try:
            p.wait()
        except OSError:
            pass  # quiet: already reaped

def read_codex():
    codex_dir = os.environ.get("CODEX_HOME") or os.path.join(home, ".codex")
    if not os.path.isdir(codex_dir):
        return
    windows = []
    as_of = 0
    plan = ""
    if FRESH:
        windows, plan, as_of = codex_now()
    # bounded on NFS/GPFS: about 200 folder entries listed, the 3 newest files' tails, 8 MiB read in all
    fallback = None
    candidates = []
    if not windows:
        for sub in ("sessions", "archived_sessions"):
            candidates += newest_files(os.path.join(codex_dir, sub), ".jsonl", 100)
        candidates.sort(reverse=True)
    budget = 8388608
    for mtime_f, path in candidates[:3]:
        mtime = int(mtime_f)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        for limit in (262144, 4194304):
            limit = min(limit, budget)
            if limit <= 0:
                break
            budget -= min(size, limit)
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
                found, pt = parse_codex_limits(rl)
                if not found:
                    continue
                ts = parse_ts(d.get("timestamp")) or mtime
                lid = str(rl.get("limit_id") or rl.get("limitId") or "").strip().lower()
                if lid in ("", "codex"):
                    plan = pt or plan
                    as_of = ts
                    windows = found
                    break
                if fallback is None:
                    fallback = (found, pt, ts)
            if windows or size <= limit:
                break
        if windows:
            break
    if not windows and fallback is not None:
        windows, plan, as_of = fallback
    signed_in = (bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("CODEX_API_KEY"))
                 or file_nonempty(os.path.join(codex_dir, "auth.json")))
    if not windows and not signed_in:
        return
    agents.append({"id": "codex", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

# 3. Antigravity (~/.gemini/antigravity-cli + `agy usage --json`)
def read_agy():
    agy_dir = os.path.join(home, ".gemini", "antigravity-cli")
    if not os.path.isdir(agy_dir):
        return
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
        for when, path in reversed(aged(glob.glob(os.path.join(agy_dir, "cache", "*.json")) +
                                        glob.glob(os.path.join(agy_dir, "*.json")))):
            bn = os.path.basename(path).lower()
            if any(s in bn for s in ("auth", "token", "cred", "secret", "key")):
                continue
            d = small_json(path)
            if not isinstance(d, dict):
                continue
            buckets = d.get("buckets") or d.get("quotas") or d.get("quota") or d.get("windows")
            if isinstance(buckets, list):
                as_of = max(as_of, int(when))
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
    agy_got = None
    agy_code = 1
    if not windows and not untouched and agy_bin:
        try:
            # at most 5 s, and only while this script has time left: never past the desktop's wait
            agy_got = run_bounded([agy_bin, "usage", "--json"], 5) if deadline - time.time() > 6 else None
            agy_code, out = agy_got if agy_got else (1, "")
            out = (out or "").strip()
            if agy_code == 0 and out:
                d = json.loads(out.splitlines()[-1])
                cmd = d.get("command") if isinstance(d, dict) else None
                data = cmd.get("data") if isinstance(cmd, dict) else None
                groups = data.get("groups") if isinstance(data, dict) else None
                for g in groups if isinstance(groups, list) else []:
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
                    buckets = g.get("buckets")
                    for b in buckets if isinstance(buckets, list) else []:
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
    if not windows and not untouched and (not agy_bin or (agy_got is not None and agy_code != 0)):
        return
    agents.append({"id": "agy", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": untouched})

# 4. Cursor (~/.cursor)
def cursor_signed_in(cursor_dir):
    if os.environ.get("CURSOR_API_KEY"):
        return True
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    for p in (os.path.join(xdg, "cursor", "auth.json"), os.path.join(cursor_dir, "auth.json")):
        d = small_json(p, 65536)
        if not isinstance(d, dict) or d.get("signedOut"):
            continue
        if any(bool(d.get(k)) for k in ("accessToken", "refreshToken", "apiKey", "token", "storedIn")):
            return True
    return False

def read_cursor():
    cursor_dir = os.environ.get("CURSOR_DATA_DIR") or os.path.join(home, ".cursor")
    if not os.path.isdir(cursor_dir) or not cursor_signed_in(cursor_dir):
        return
    windows = []
    as_of = 0
    plan = ""
    for fn in ("agent-cli-state.json", "cli-config.json"):
        p = os.path.join(cursor_dir, fn)
        if not os.path.isfile(p):
            continue
        d = small_json(p)
        if isinstance(d, dict):
            tier = d.get("plan") or d.get("tier") or d.get("membershipType")
            if isinstance(tier, str) and tier.strip():
                plan = tier.strip()
    agents.append({"id": "cursor", "plan": plan, "as_of": as_of,
                   "windows": windows, "untouched": []})

for reader in (read_claude, read_codex, read_agy, read_cursor):
    try:
        reader()
    except Exception:
        pass  # one agent's odd records never blank the other agents' cards

print(json.dumps({"agents": agents}))
'''


def read(ssh: SshMaster, fresh: bool = False) -> dict:
    """Read local usage/quota records for installed AI agents on the cluster. fresh (a click on Usage): Claude's
    numbers come from Claude Code's `/usage` and Codex's from `codex app-server` (`account/rateLimits/read`),
    asked live in separate processes without spending any tokens."""
    res = ssh.read(f"python3 -I -c {shlex.quote(SCRIPT)}" + (" fresh" if fresh else ""), timeout=34 if fresh else 20)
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
