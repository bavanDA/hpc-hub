"""The "Security checks" comment on each pull request (.github/workflows/security-checks.yml): CodeQL, dependency
review, secret scanning settings and the test jobs of the pull request's newest commit, read through the API.
It runs after each of those workflows ends and writes the whole comment again from what the API says then, so the
order they end in doesn't matter. It never checks out or runs the pull request's code."""

import json
import os
import sys

from ghapi import Api, HTTPError, clean

MARKER = "<!-- security-checks -->"
TEST = ".github/workflows/test.yml"
DEV = ".github/workflows/dev.yml"  # a pull request into dev: test.yml's jobs by "quick / " and their name
CODEQL = ".github/workflows/codeql.yml"
DEPS = ".github/workflows/dependency-review.yml"
# test.yml's jobs, in the order shown; a job name the pull request made up is not shown
JOBS = [("python", "Linux"), ("python-windows", "Windows"), ("python-macos", "macOS"), ("python-fedora", "Fedora"),
        ("python-lint", "Lint"), *((f"{job}-part ({n})", f"{system} part {n}") for job, system, parts in (
            ("python", "Linux", 4), ("python-windows", "Windows", 3), ("python-macos", "macOS", 4),
            ("python-fedora", "Fedora", 4)) for n in range(1, parts + 1)),
        ("app", "App"), ("mobile", "Mobile"), ("rust (windows-latest)", "Rust on Windows"),
        ("rust (macos-15)", "Rust on macOS")]
# a job that only reports, and passes whatever it found: the comment says where to read it, never how it ended
REPORTS = {"test-choice": "Which tests the change needs, a report: on the run's page"}
WORDS = {"success": "passed", "failure": "failed", "cancelled": "cancelled", "skipped": "skipped",
         "timed_out": "timed out", "action_required": "waiting for approval", "neutral": "finished",
         "startup_failure": "failed to start", "stale": "stale"}


def state(item: dict | None) -> str:
    if not item:
        return "not run for this commit"
    if item.get("status") != "completed":
        return "running"
    return WORDS.get(item.get("conclusion") or "", "finished")


def find_pr(api: Api, run: dict) -> dict | None:
    """The open pull request whose newest commit the run was for. A fork's run lists no pull request, so it's found
    by its commit."""
    for p in run.get("pull_requests") or []:
        pr = api.get(f"/repos/{api.repo}/pulls/{p['number']}")
        if pr["state"] == "open":
            return pr
    for pr in api.pages(f"/repos/{api.repo}/pulls?state=open"):
        if pr["head"]["sha"] == run["head_sha"]:
            return pr
    return None


def latest(runs: list[dict], path: str) -> dict | None:
    """The newest run of one workflow, its pull_request run first (one started by hand can be on the same commit)."""
    mine = [r for r in runs if r.get("path", "").split("@")[0] == path]
    mine.sort(key=lambda r: (r.get("event") == "pull_request", r.get("created_at", "")), reverse=True)
    return mine[0] if mine else None


def new_alerts(api: Api, number: int) -> list[dict] | None:
    """Open code scanning alerts on the pull request that main doesn't have; None when there are none to read yet."""
    base = f"/repos/{api.repo}/code-scanning/alerts?state=open"
    try:
        on_pr = api.pages(f"{base}&ref=refs/pull/{number}/merge")
        on_main = {a["number"] for a in api.pages(f"{base}&ref=refs/heads/main")}
    except HTTPError:  # quiet: no analysis for this ref yet, said as "not readable" in the comment
        return None
    return [a for a in on_pr if a["number"] not in on_main]


def secret_scanning(repo: dict) -> str:
    sa = repo.get("security_and_analysis") or {}
    if not sa:
        return "not known here; it is under the repository's Settings, Advanced Security (this comment's token may "\
               "not read those settings)"
    scan = (sa.get("secret_scanning") or {}).get("status")
    push = (sa.get("secret_scanning_push_protection") or {}).get("status")
    return f"secret scanning {scan or 'unknown'}, push protection {push or 'unknown'}"


def render(sha: str, codeql: dict | None, alerts: list[dict] | None, deps: dict | None, secrets: str,
           test: dict | None, jobs: list[dict]) -> str:
    out = [f"Security checks on commit {clean(sha, 12)[:7]}: CodeQL, dependency review, secret scanning and the "
           "test jobs.", ""]
    line = f"- CodeQL (actions, C/C++, JavaScript/TypeScript, Python, Rust): {state(codeql)}"
    if alerts is None:
        line += "; alerts not readable yet"
    elif not alerts:
        line += "; no new alerts on this pull request"
    else:
        line += f"; {len(alerts)} new alert{'s' if len(alerts) > 1 else ''} on this pull request:"
    out.append(line)
    for a in (alerts or [])[:10]:
        rule = a.get("rule") or {}
        loc = (a.get("most_recent_instance") or {}).get("location") or {}
        where = clean(loc.get("path"), 200) + (f":{loc['start_line']}" if loc.get("start_line") else "")
        sev = clean(rule.get("security_severity_level") or rule.get("severity") or "", 20)
        out.append(f"  - {sev} `{clean(rule.get('id'), 100)}` in `{where}`: {clean(rule.get('description'), 200)}"
                   f" ({clean(a.get('html_url'), 200)})")
    if alerts and len(alerts) > 10:
        out.append(f"  - and {len(alerts) - 10} more in the Security tab")
    out.append(f"- Dependency review (new or changed dependencies, fails on high or critical): {state(deps)}")
    out.append(f"- Secret scanning: {secrets}")
    if not test:
        out.append("- Tests: not run for this commit")
    else:
        by_name = {(j.get("name") or "").removeprefix("quick / "): j for j in jobs if j.get("conclusion") != "skipped"}
        parts = [f"{label} {state(by_name[name])}" for name, label in JOBS if name in by_name]
        out.append(f"- Tests: {state(test)}" + (f" ({', '.join(parts)})" if parts else ""))
        out += [f"- {text}" for name, text in REPORTS.items() if name in by_name]
    out += ["", MARKER, ""]
    return "\n".join(out)


def main() -> int:
    api = Api(os.environ["REPO"])
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as f:
        run = json.load(f)["workflow_run"]
    pr = find_pr(api, run)
    if not pr:
        print("No open pull request has this commit as its newest; nothing to write.")
        return 0
    number, sha = pr["number"], pr["head"]["sha"]
    runs = api.get(f"/repos/{api.repo}/actions/runs?head_sha={sha}&per_page=100")["workflow_runs"]
    test = latest(runs, DEV if pr["base"]["ref"] == "dev" else TEST)
    jobs = api.pages(f"/repos/{api.repo}/actions/runs/{test['id']}/jobs", key="jobs") if test else []
    body = render(sha, latest(runs, CODEQL), new_alerts(api, number), latest(runs, DEPS),
                  secret_scanning(api.get(f"/repos/{api.repo}")), test, jobs)
    api.upsert_comment(number, MARKER, body)
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
