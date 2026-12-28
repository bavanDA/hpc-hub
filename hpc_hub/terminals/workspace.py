"""The tabs you have open, kept on the cluster in ~/.hpc-hub/workspace.json, so every computer (and the phone) opens
the same ones, and the sessions that died with their compute node can come back on a new one (2026-12-02, the
owner's mockup "Bring sessions back on a new node").

Each tab is a tmux session: its name, title, color, the node and job it ran in, the folder it worked in, and how it
stands: live (running, as far as the last look saw), ended (it finished by itself while its node ran on) or gone (it
died with its node: the job ended). Which one is decided once, at the first look that misses the session, and kept:
a session that ended by itself stays "ended" after its job ends too. For each job whose sessions died, the job's
size and how it ended come from sacct, so the "Get a node" window can offer the same size.

No secrets go in the file: names, folders, sizes and times only. It is written whole, to a new file first that then
takes the old one's place, so a reader never sees half of it."""

import base64
import json
import re
import shlex
import time

FILE = "~/.hpc-hub/workspace.json"
VERSION = 1
MAX_TABS = 80  # more than anyone keeps open; the file stays small (it goes over ssh in one command)
LIVE, ENDED, GONE = "live", "ended", "gone"
TOGETHER = 3600  # seconds: jobs that ended this close to the last one died "with the last node"
FIELDS = ("session", "kind", "title", "color", "node", "job", "folder")
_JOB = re.compile(r"^\d+(?:_\d+)?$")
_AGENT_JOB = re.compile(r"^hpchub-(?!term-)[a-z0-9]+-(\d+)-[0-9a-z]+$")  # as app/src/components/terminals/nodeJob.ts
_CHAT = re.compile(r"^hpchub-(?!term-)([a-z]+)-(?:\d+-|host-)?([0-9a-f]{8})$")  # as terminals/continueChat.ts sameChat
CONTINUE_AGENTS = ("claude", "codex", "agy", "cursor")  # agents whose chat HPC Hub can find and resume (chat.where)


def empty() -> dict:
    return {"version": VERSION, "updated": 0, "by": "", "tabs": [], "jobs": {}}


def agent_of(session: str) -> str:
    """claude / codex / term / ... from our hpchub-<kind>-... names; "" for any other session."""
    m = re.match(r"hpchub-([a-z]+)-", session)
    return m.group(1) if m else ""


def chat_of(session: str) -> str:
    """The chat an agent's tab shows ("claude/3f2a9c1e"), from the chat id's start its name ends in: the same chat
    started again has another job in its name, not another chat. "" when the name has none (a shell, a ChatGPT chat
    named by its start time)."""
    m = _CHAT.match(session)
    return f"{m.group(1)}/{m.group(2)}" if m else ""


def one_per_chat(tabs: list[dict]) -> list[dict]:
    """A chat that runs again stands once: its ended tabs go, and of ended ones only the last stays. 2026-12-09 report:
    a chat continued from the agent's list of chats left its ended tab, so Sessions showed the same one two or three
    times. Two that both run are two sessions, and stay."""
    best: dict[str, dict] = {}
    for tab in tabs:
        chat = chat_of(tab["session"])
        if not chat:
            continue
        kept = best.get(chat)
        if kept is None or (tab["state"] == LIVE, tab["ended"]) >= (kept["state"] == LIVE, kept["ended"]):
            best[chat] = tab
    return [x for x in tabs if x["state"] == LIVE or best.get(chat_of(x["session"]), x) is x]


def job_in_name(session: str) -> str:
    """The job an agent's tab names (hpchub-<agent>-<job>-<tag>); "" for others."""
    m = _AGENT_JOB.match(session)
    return m.group(1) if m else ""


def _clean_tab(raw: dict) -> dict | None:
    """One tab as the file keeps it, from the app's or the file's own (anything else in it is dropped)."""
    if not isinstance(raw, dict):
        return None
    session = str(raw.get("session") or "").strip()
    if not session or len(session) > 200 or "\n" in session:
        return None
    tab = {k: str(raw.get(k) or "")[:500] for k in FIELDS}
    tab["session"] = session
    tab["kind"] = "screen" if tab["kind"] == "screen" else "tmux"
    tab["job"] = tab["job"] if _JOB.fullmatch(tab["job"]) else job_in_name(session)
    state = raw.get("state")
    tab["state"] = state if state in (LIVE, ENDED, GONE) else LIVE
    try:
        tab["ended"] = int(raw.get("ended") or 0)
    except (TypeError, ValueError):  # quiet: only when it ended, shown as unknown
        tab["ended"] = 0
    return tab


def normal(data: object) -> dict:
    """The file's content checked: what isn't ours (an older or broken file) becomes an empty workspace."""
    if not isinstance(data, dict):
        return empty()
    out = empty()
    out["updated"] = data.get("updated") if isinstance(data.get("updated"), int) else 0
    out["by"] = str(data.get("by") or "")[:40]
    seen: set[str] = set()
    tabs = data.get("tabs")
    for raw in tabs if isinstance(tabs, list) else []:
        tab = _clean_tab(raw)
        if tab and tab["session"] not in seen:
            seen.add(tab["session"])
            out["tabs"].append(tab)
    out["tabs"] = out["tabs"][:MAX_TABS]
    jobs = data.get("jobs")
    if isinstance(jobs, dict):
        out["jobs"] = {str(k): v for k, v in jobs.items() if _JOB.fullmatch(str(k)) and isinstance(v, dict)}
    return out


def parse(text: str) -> dict:
    """The file's text as a workspace. ValueError when it can't be read: the caller keeps a copy before anything
    writes over it (api/methods/workspace.py). 2026-12-07: a torn file became empty, and the next change saved only
    the new tab."""
    if not text.strip():  # no workspace saved yet
        return empty()
    data = json.loads(text)
    tabs = data.get("tabs") if isinstance(data, dict) else None
    if tabs is not None and not isinstance(tabs, list):  # a number, true, an object: unreadable, kept
        raise ValueError(f"its tabs are a {type(tabs).__name__}, not a list")
    return normal(data)


READ_LINE = f"cat {FILE} 2>/dev/null || true"


def load(ssh) -> dict:
    """The workspace on the cluster; an empty one when there is none yet. ValueError when it can't be read."""
    res = ssh.read(READ_LINE, timeout=30)
    return parse(res.stdout or "")


def write_line(data: dict) -> str:
    """The shell line that writes the workspace: into a new file in the same folder, which then takes the old one's
    place (mv within a folder is atomic), only you can read it."""
    blob = base64.b64encode(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()).decode()
    return ("mkdir -p ~/.hpc-hub && chmod 700 ~/.hpc-hub && umask 077 && "
            "tmp=$(mktemp ~/.hpc-hub/.workspace.json.XXXXXX) && "
            f"{{ printf %s {shlex.quote(blob)} | base64 -d > \"$tmp\" && mv -f \"$tmp\" {FILE}; }} "
            "|| { rm -f \"$tmp\"; exit 1; }")


def save(ssh, data: dict) -> None:
    data = {**normal(data), "updated": int(time.time())}
    data["jobs"] = {j: v for j, v in data["jobs"].items() if any(t["job"] == j for t in data["tabs"])}
    res = ssh.on_login(write_line(data), timeout=30)
    if res.returncode != 0:
        raise OSError(res.stderr.strip() or "could not write the workspace")


def change(data: dict, add: list[dict], remove: list[str], by: str = "") -> dict:
    """The app's tabs opened (or renamed) and closed since it last said. A tab added with replaces=<session> takes
    that one's place (a session that came back on a new node), and so does a chat that runs again (one_per_chat). A
    tab that is open again is live."""
    out = normal(data)
    tabs = out["tabs"]
    for raw in add:
        tab = _clean_tab({**raw, "state": LIVE, "ended": 0})
        if not tab:
            continue
        at = next((i for i, t in enumerate(tabs) if t["session"] == tab["session"]), None)
        if at is not None:  # known: its title, color or node changed
            old = tabs[at]
            tabs[at] = {**old, **{k: tab[k] for k in ("title", "color", "kind") if tab[k]},
                        "node": tab["node"] or old["node"], "job": tab["job"] or old["job"],
                        "folder": tab["folder"] or old["folder"]}
            continue
        chat = chat_of(tab["session"])
        old = next((i for i, t in enumerate(tabs) if t["session"] == raw.get("replaces")), None)
        if old is None and chat:
            old = next((i for i, t in enumerate(tabs) if t["state"] != LIVE and chat_of(t["session"]) == chat), None)
        if old is not None:
            tab["folder"] = tab["folder"] or tabs[old]["folder"]
            tabs[old] = tab
        else:
            tabs.append(tab)
    drop = set(remove)
    out["tabs"] = one_per_chat([t for t in tabs if t["session"] not in drop])[-MAX_TABS:]
    if by:
        out["by"] = by
    return out


def classify(data: dict, alive: dict[str, dict], read: list[str], running: dict[str, str] | None,
             now: int | None = None) -> list[str]:
    """Look at each tab again. alive: the sessions tmux lists now, by name ({node, path}); read: where they were
    read ("" the login node); running: your running jobs (job -> node), None when squeue didn't answer.
    A tab whose session runs is live (its folder and job brought up to date). One that is gone from the list:
    - its job still runs, or it ran on the login node: it ended by itself;
    - its job is not running: it died with its node, gone;
    - else (its node or the login node didn't answer): left as it was.
    A tab already ended or gone stays so. Answers the jobs that are newly gone (for sacct)."""
    now = int(time.time()) if now is None else now
    newly: list[str] = []
    nodes_of = {v: k for k, v in (running or {}).items()}
    for tab in data["tabs"]:
        here = alive.get(tab["session"])
        if here is not None:
            tab["state"], tab["ended"] = LIVE, 0
            tab["node"] = here.get("node", tab["node"]) or ""
            tab["folder"] = here.get("path") or tab["folder"]
            tab["job"] = tab["job"] or nodes_of.get(tab["node"], "")
            continue
        if tab["state"] != LIVE:
            continue
        node, job = tab["node"], tab["job"]
        if not node:
            if "" in read:  # else the login node, or tmux on it, didn't answer: it may still run
                tab["state"], tab["ended"] = ENDED, now
        elif running is None:
            continue  # can't tell whether its job runs
        elif (job and job in running) or (not job and node in nodes_of):
            if node in read:  # its node answered and has no such session: it ended by itself
                tab["state"], tab["ended"] = ENDED, now
        else:
            tab["state"], tab["ended"] = GONE, now
            if job and job not in data["jobs"] and job not in newly:
                newly.append(job)
    data["tabs"] = one_per_chat(data["tabs"])
    return newly


# sacct for a job that ended: its state, end (epoch seconds), size and queue. AllocTRES has the memory and GPUs the
# job really got (ReqMem is per core on some clusters).
SACCT = ("SLURM_TIME_FORMAT=%s sacct -X -n -P -j {job} "
         "-o JobID,State,End,AllocCPUS,Timelimit,Partition,NodeList,AllocTRES 2>/dev/null | head -1")


def _mem_gb(text: str) -> int:
    m = re.match(r"^([\d.]+)([KMGT]?)", text.strip())
    if not m:
        return 0
    n = float(m.group(1))
    return max(1, round(n * {"K": 1 / 1024 ** 2, "M": 1 / 1024, "G": 1, "T": 1024, "": 1 / 1024}[m.group(2)]))


def parse_sacct(line: str) -> dict:
    """One sacct line (SACCT's fields) as {state, end, cpus, mem_gb, time, partition, node, gpus, gpu_type}."""
    p = (line.strip().split("|") + [""] * 8)[:8]
    tres = dict(x.split("=", 1) for x in p[7].split(",") if "=" in x)
    gpus, gpu_type = 0, ""
    for k, v in tres.items():
        if k.startswith("gres/gpu"):
            n = int(v) if v.isdigit() else 0
            if k == "gres/gpu":
                gpus = max(gpus, n)
            else:
                gpus, gpu_type = max(gpus, n), k.split(":", 1)[1]
    limit = p[4].strip()
    return {"state": p[1].split()[0] if p[1].strip() else "", "end": int(p[2]) if p[2].isdigit() else 0,
            "cpus": int(p[3]) if p[3].isdigit() else 0, "mem_gb": _mem_gb(tres.get("mem", "")),
            "time": limit if re.fullmatch(r"[\d:-]+", limit) else "", "partition": p[5].strip(), "node": p[6].strip(),
            "gpus": gpus, "gpu_type": gpu_type}


def job_info(ssh, job: str) -> dict:
    """How the job ended and its size; {} when sacct doesn't know it."""
    if not _JOB.fullmatch(job):
        return {}
    res = ssh.read(SACCT.format(job=job), timeout=30)
    line = (res.stdout or "").strip()
    return parse_sacct(line) if line else {}


def can_bring_back(session: str) -> bool:
    """A Claude or ChatGPT chat (resumed) or a shell (opened again in its folder); not VS Code, Ask all, or an agent
    whose chat HPC Hub can't find."""
    agent = agent_of(session)
    return agent in CONTINUE_AGENTS or agent in ("term", "")


def offered(data: dict) -> list[str]:
    """The sessions that died with your last node, for Bring back: each gone tab whose job ended with the last one
    (within an hour of it: agents on jobs of their own end together). A tab that finished by itself is not offered."""
    gone = [t for t in data["tabs"] if t["state"] == GONE and can_bring_back(t["session"])]
    if not gone:
        return []

    def end(t: dict) -> int:
        return int((data["jobs"].get(t["job"]) or {}).get("end") or 0) or t["ended"]

    last = max(end(t) for t in gone)
    return [t["session"] for t in gone if end(t) >= last - TOGETHER]


def last_job(data: dict) -> str:
    """The job of the last node that died with sessions in it; "" for none."""
    names = set(offered(data))
    jobs = [t["job"] for t in data["tabs"] if t["session"] in names and t["job"]]
    return max(jobs, key=lambda j: int((data["jobs"].get(j) or {}).get("end") or 0), default="")


def view(data: dict) -> dict:
    """What the app gets: the tabs, the dead jobs' facts, what Bring back offers and the last dead job."""
    return {**data, "offered": offered(data), "last": last_job(data)}
