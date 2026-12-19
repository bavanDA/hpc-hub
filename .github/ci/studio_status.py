"""When a pull request merges into main, mark the ledger bugs it fixed as done in the owner's Studio
(.github/workflows/studio-status.yml, docs/studio-status.md). Standard library only; runs from main's checkout.

The pull request body is untrusted: only ids that match LEDGER_ID go anywhere (requests, logs, the summary), and
nothing else of the body is ever printed. The Studio token goes only into the Authorization header."""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ghapi  # noqa: E402

# Ledger ids as the ledgers write them: H01, T12, VA-a1, VA-tv2, TM-C05, PB-x1, SC-up3
LEDGER_ID = re.compile(r"[A-Z]{1,3}[0-9]{0,4}(?:-[A-Za-z0-9]{1,8}){0,2}")
MAX_IDS = 200
BODY_MAX = 200_000
TOKEN_SHAPE = re.compile(r"hhs_[A-Za-z0-9_-]{43}")  # Studio's own check (src/lib/server/tokens.ts)
PROJECT_SHAPE = re.compile(r"[\w][\w .-]{0,99}")
LEDGER_LINE = re.compile(r"^[ \t]*Ledger:[ \t]*(.*)$", re.M)
LIST_LIMIT = 500  # Studio's BUG_LIST_LIMIT


@dataclass
class Ids:
    ids: list[str] = field(default_factory=list)
    invalid: int = 0  # tokens that were not ledger ids: counted, never shown
    over_cap: int = 0


def _split(text: str) -> list[str]:
    return [t.strip("`*_") for t in re.split(r"[\s,;/]+", text) if t.strip("`*_")]


def _table_first_column(body: str) -> list[str]:
    """The first column of the body rows of tables whose first header cell names a bug or ledger id."""
    out: list[str] = []
    lines = body.splitlines()
    for i, line in enumerate(lines[:-1]):
        sep = lines[i + 1].strip()
        if not (line.lstrip().startswith("|") and re.fullmatch(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?", sep)):
            continue
        head = line.strip().strip("|").split("|")[0].strip().lower()
        if not re.search(r"\b(bug|id|ledger)\b", head):
            continue
        for row in lines[i + 2:]:
            if not row.lstrip().startswith("|"):
                break
            out += _split(row.strip().strip("|").split("|")[0])
    return out


def ledger_ids(body: str | None) -> Ids:
    """Ids from `Ledger:` lines, or from the bug table's first column when there is no `Ledger:` line."""
    body = re.sub(r"<!--.*?(-->|$)", "", (body or "")[:BODY_MAX].replace("\r", ""), flags=re.S)  # the template's notes
    lines = LEDGER_LINE.findall(body)
    tokens = [t for line in lines for t in _split(line)] if lines else _table_first_column(body)
    tokens = [t for t in tokens if t.lower() not in ("none", "-")]
    got = Ids()
    for t in tokens:
        if not LEDGER_ID.fullmatch(t):
            got.invalid += 1
        elif t not in got.ids:
            if len(got.ids) >= MAX_IDS:
                got.over_cap += 1
            else:
                got.ids.append(t)
    return got


def studio_url(raw: str) -> str:
    """The Studio's base URL: https only, no credentials, query or fragment. Raises ValueError otherwise."""
    if not raw or any(c.isspace() or ord(c) < 32 for c in raw):
        raise ValueError("STUDIO_URL is empty or has spaces")
    u = urllib.parse.urlsplit(raw)
    if u.scheme != "https":
        raise ValueError("STUDIO_URL must start with https:// (the token is never sent over plain http)")
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("STUDIO_URL must be https://host[:port][/path], with no user, query or fragment")
    return raw.rstrip("/")


class StudioError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # a redirect is an error: urllib would send the Authorization header on to the new host


def _say(text: str) -> str:
    """Server text, made safe for the log: one line, short, no workflow commands."""
    return " ".join(str(text).split()).replace("::", ": :")[:300]


class Studio:
    """The few /api/v1 calls this needs, with Studio's rate limit (60 a minute per token) in mind."""

    def __init__(self, base: str, token: str, gap: float = 1.05, tries: int = 5, sleep=time.sleep):
        self.base, self._token, self.gap, self.tries, self.sleep = base, token, gap, tries, sleep
        self._last = 0.0
        self._open = urllib.request.build_opener(_NoRedirect).open

    def request(self, method: str, path: str, body: dict | None = None, retry_5xx: bool = True) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(1, self.tries + 1):
            wait = max(0.0, self._last + self.gap - time.monotonic())
            if wait:
                self.sleep(wait)
            self._last = time.monotonic()
            req = urllib.request.Request(self.base + path, data=data, method=method, headers={
                "Authorization": f"Bearer {self._token}", "Accept": "application/json", "User-Agent": "hpc-hub-ci",
                **({"Content-Type": "application/json"} if data is not None else {})})
            try:
                with self._open(req, timeout=20) as r:
                    status, raw = r.status, r.read(5_000_000)
                try:
                    return json.loads(raw or b"{}")
                except ValueError as e:
                    raise StudioError(status, "the answer is not JSON (is STUDIO_URL the Studio?)") from e
            except urllib.error.HTTPError as e:
                status, raw, after = e.code, e.read(100_000), e.headers.get("Retry-After", "")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if not retry_5xx or attempt == self.tries:
                    raise StudioError(0, f"no answer from the Studio ({_say(getattr(e, 'reason', e))})") from e
                print(f"Studio did not answer; trying again ({attempt}/{self.tries})")
                self.sleep(min(2 ** attempt, 30))
                continue
            try:
                message = json.loads(raw).get("message", "")
            except (ValueError, AttributeError):  # quiet: not Studio's JSON; the status says enough
                message = ""
            if attempt < self.tries and (status == 429 or (status >= 500 and retry_5xx)):
                delay = int(after) if after.isdigit() else 2 ** attempt
                print(f"Studio answered {status}; waiting {min(delay, 120)} s ({attempt}/{self.tries})")
                self.sleep(min(delay, 120))
                continue
            raise StudioError(status, _say(message) or "no message")
        raise StudioError(0, "gave up")

    def bugs(self, project: str, key: str = "") -> tuple[list[dict], bool]:
        """Bugs of a project (removed and uncounted ones too); and whether that was all of them. With a key: the bug
        with that ledger id (`key`, the exact lookup), narrowed by `q` too for a Studio without `key`; the caller
        keeps only an exact match either way."""
        params = {"project": project, "counted": "0", "removed": "1", "sort": "id"}
        if key:
            params |= {"key": key, "q": key}
        got = self.request("GET", "/api/v1/bugs?" + urllib.parse.urlencode(params))
        rows = [b for b in got.get("bugs", []) if b.get("project") == project]
        return rows, int(got.get("returned", len(rows))) >= int(got.get("total", 0))

    def bug(self, bug_id: int) -> dict:
        return self.request("GET", f"/api/v1/bugs/{int(bug_id)}")["bug"]

    def patch(self, bug_id: int, fields: dict) -> dict:
        """The answer is only {ok, id} for a token without bugs:read; nothing here reads more of it."""
        return self.request("PATCH", f"/api/v1/bugs/{int(bug_id)}", fields, retry_5xx=False)


@dataclass
class Report:
    updated: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)


def find(studio: Studio, project: str, ids: list[str]) -> dict[str, dict]:
    """Ledger id -> the bug's list entry. One request when the project has at most 500 bugs, else one per id."""
    rows, complete = studio.bugs(project)
    if complete:
        by_key = {b.get("key"): b for b in rows}
        return {i: by_key[i] for i in ids if i in by_key}
    found = {}
    for i in ids:
        hit = [b for b in studio.bugs(project, key=i)[0] if b.get("key") == i]
        if hit:
            found[i] = hit[0]
    return found


def mark_done(studio: Studio, project: str, ids: list[str], pr: int, sha: str, merged: str) -> Report:
    note = f"Fixed in PR #{pr} ({sha[:7]}), merged {merged[:10]}"
    marker = f"Fixed in PR #{pr} ("
    report = Report()
    found = find(studio, project, ids)
    for i in ids:
        b = found.get(i)
        if b is None:
            print(f"::warning::{i}: no such bug in project {project} in the Studio")
            report.not_found.append(i)
            continue
        if b.get("owner_status") == "ignored":
            print(f"{i}: the owner set it to ignored; left as it is")
            report.ignored.append(i)
            continue
        if b.get("owner_status") == "done" and marker in (studio.bug(b["id"]).get("owner_note") or ""):
            report.already.append(i)
            continue
        for attempt in range(3):
            try:
                studio.patch(b["id"], {"owner_status": "done", "owner_note_append": note})
                break
            except StudioError as e:
                if e.status and e.status < 500 or attempt == 2:
                    raise
                # a PATCH that failed in transit may still have landed: append the note only once
                print(f"{i}: the update may not have landed ({e}); checking")
                now = studio.bug(b["id"])
                if now.get("owner_status") == "done" and marker in (now.get("owner_note") or ""):
                    break
        print(f"{i}: done")
        report.updated.append(i)
    return report


def merged_pulls(gh, sha: str, branch: str) -> list[dict]:
    """The pull requests this pushed commit merged (merge, squash or rebase), not ones that merely contain it."""
    pulls = gh.get(f"/repos/{gh.repo}/commits/{sha}/pulls")
    return [p for p in pulls if p.get("merged_at") and p.get("merge_commit_sha") == sha
            and (p.get("base") or {}).get("ref") == branch]


def summary_lines(pr: int, ids: Ids, report: Report | None) -> list[str]:
    out = [f"### PR #{int(pr)}", ""]
    if report is not None:
        for title, items in (("Updated", report.updated), ("Already recorded", report.already),
                             ("Not found", report.not_found), ("Skipped (owner set ignored)", report.ignored)):
            out.append(f"- {title}: {', '.join(items) if items else 'none'}")
    if not ids.ids:
        out.append("- No ledger ids (no `Ledger:` line and no bug table)")
    if ids.invalid:
        out.append(f"- Skipped {ids.invalid} entries that are not ledger ids")
    if ids.over_cap:
        out.append(f"- Skipped {ids.over_cap} ids over the limit of {MAX_IDS}")
    return out + [""]


def main(env=os.environ, gh=None, studio=None) -> int:
    def summary(lines: list[str]) -> None:
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

    token, raw_url = env.get("STUDIO_TOKEN", ""), env.get("STUDIO_URL", "")
    if not token or not raw_url:
        print("::notice::STUDIO_TOKEN or STUDIO_URL is not set (environment `studio`); nothing to update")
        summary(["## Studio status", "", "Skipped: STUDIO_TOKEN or STUDIO_URL is not set."])
        return 0
    try:
        base = studio_url(raw_url)
    except ValueError as e:
        print(f"::error::{e}")
        return 1
    if not TOKEN_SHAPE.fullmatch(token):
        print("::error::STUDIO_TOKEN is not a Studio token (hhs_ and 43 characters)")
        return 1
    project = env.get("STUDIO_PROJECT") or "hpc-hub"
    if not PROJECT_SHAPE.fullmatch(project):
        print("::error::STUDIO_PROJECT is not a ledger project name")
        return 1
    sha, branch = env["SHA"], env.get("BRANCH") or "main"
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        print("::error::SHA is not a commit")
        return 1

    gh = gh or ghapi.Api(env["REPO"], env["GH_TOKEN"])
    pulls = merged_pulls(gh, sha, branch)
    lines = ["## Studio status", ""]
    if not pulls:
        print(f"::notice::{sha[:7]} did not merge a pull request into {branch}; nothing to update")
        summary(lines + [f"No pull request merged {sha[:7]}."])
        return 0
    studio = studio or Studio(base, token)
    failed = False
    for p in pulls:
        ids = ledger_ids(p.get("body"))
        report = None
        if ids.ids:
            print(f"PR #{int(p['number'])}: {', '.join(ids.ids)}")
            try:
                report = mark_done(studio, project, ids.ids, int(p["number"]), sha, str(p["merged_at"]))
            except StudioError as e:
                print(f"::error::Studio: {e}")
                lines.append(f"Failed for PR #{int(p['number'])}: {e}")
                failed = True
        lines += summary_lines(int(p["number"]), ids, report)
    summary(lines)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
