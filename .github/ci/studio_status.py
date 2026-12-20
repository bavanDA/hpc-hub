"""When a pull request merges into main, tell the owner's Studio which one: repository, pull request number, merge
commit and merge time, the facts GitHub already shows publicly. The Studio keeps which bugs each pull request fixes
privately and marks them itself. Nothing about bugs is read here, sent from here or written to this repository's
logs (.github/workflows/studio-status.yml, docs/studio-status.md).

Standard library only; runs from main's checkout. The token goes only into the Authorization header."""

import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ghapi  # noqa: E402

TOKEN_SHAPE = re.compile(r"hhs_[A-Za-z0-9_-]{43}")  # Studio's own check
ENDPOINT = "/api/v1/fix-merges"


class BadUrl(ValueError):
    """STUDIO_URL is refused. Its text is always one of the fixed messages below, never the URL or any part of it."""


def studio_url(raw: str) -> str:
    """The Studio's base URL: https://host[:port][/path] and nothing else, in ASCII (an international host name in
    its xn-- form). Raises BadUrl with a fixed message otherwise: urllib's own errors quote the host, so none of them
    may escape from here."""
    if not raw or not all(" " < c < "\x7f" for c in raw):
        raise BadUrl("STUDIO_URL is empty, or has spaces, invisible or non-ASCII characters")
    if any(c in raw for c in "?#@\\"):
        raise BadUrl("STUDIO_URL must be https://host[:port][/path], with no user, query or fragment")
    try:
        u = urllib.parse.urlsplit(raw)
        scheme, netloc, host, port = u.scheme, u.netloc, u.hostname, u.port
    except Exception:  # quiet: the message names the problem; urllib's would quote the host
        raise BadUrl("STUDIO_URL is not a URL urllib can read (a port that is not a number from 1 to 65535?)") from None
    if scheme != "https":
        raise BadUrl("STUDIO_URL must start with https:// (the token is never sent over plain http)")
    if not host or port == 0 or netloc.endswith(":"):
        raise BadUrl("STUDIO_URL needs a host, and a port only as a number from 1 to 65535")
    return raw.rstrip("/")


class StudioError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # a redirect is an error: urllib would send the Authorization header on to the new host


REASONS = {
    400: "the Studio could not read the request",
    401: "the token is unknown, expired or revoked: make a new one and set STUDIO_TOKEN again",
    403: "the token lacks the fixes:write scope, or this repository is not in the Studio's FIX_REPOS",
    404: f"the Studio has no {ENDPOINT} (an older Studio?)",
    409: "the Studio's owner deleted this record while it was being checked",
    422: "GitHub does not show this pull request merged with this commit and time",
    429: "too many requests",
}
QUEUED = "queued: the Studio will confirm with GitHub"


class Studio:
    def __init__(self, base: str, token: str, tries: int = 5, sleep=time.sleep):
        self.base, self._token, self.tries, self.sleep = base, token, tries, sleep
        self._open = urllib.request.build_opener(_NoRedirect).open

    def post(self, path: str, body: dict) -> int:
        """POST JSON; 429 waits for Retry-After, 5xx and no answer back off (the Studio records a merge once, so a
        resend is safe). The answer is not printed: this repository's logs are public, and it may name bugs."""
        data = json.dumps(body).encode()
        for attempt in range(1, self.tries + 1):
            req = urllib.request.Request(
                self.base + path,
                data=data,
                method="POST",
                headers={
                    "Authorization": f"Bearer {self._token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "hpc-hub-ci",
                },
            )
            try:
                with self._open(req, timeout=20) as r:
                    r.read(1_000_000)
                    return r.status  # 200 recorded, 202 queued (the Studio checks with GitHub first)
            except urllib.error.HTTPError as e:
                status, after = e.code, e.headers.get("Retry-After", "")
                e.read(100_000)
                if attempt == self.tries or not (status == 429 or status >= 500):
                    raise StudioError(status, REASONS.get(status, "refused")) from e
                delay = min(int(after) if after.isdigit() else 2**attempt, 120)
                print(f"Studio answered {status}; waiting {delay} s ({attempt}/{self.tries})")
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError) as e:
                if attempt == self.tries:
                    raise StudioError(0, "no answer from the Studio (is it reachable from GitHub's runners?)") from e
                delay = min(2**attempt, 30)
                print(f"Studio did not answer; trying again in {delay} s ({attempt}/{self.tries})")
            self.sleep(delay)


def merged_pulls(gh, sha: str, branch: str) -> list[dict]:
    """The pull requests this pushed commit merged (merge, squash or rebase), not ones that merely contain it."""
    pulls = gh.get(f"/repos/{gh.repo}/commits/{sha}/pulls")
    return [
        p
        for p in pulls
        if p.get("merged_at") and p.get("merge_commit_sha") == sha and (p.get("base") or {}).get("ref") == branch
    ]


def main(env=os.environ, gh=None, studio=None) -> int:
    """Never a traceback: this repository's logs are public, and a traceback could quote the Studio's answer."""
    try:
        return _main(env, gh, studio)
    except Exception as e:  # every failure gets the same fixed message, never its text
        message = f"Studio status stopped ({type(e).__name__}); nothing more was sent"
        print(f"::error::{message}")
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(f"## Studio status\n\n{message}.\n")
        return 1


def _main(env, gh, studio) -> int:
    def summary(lines: list[str]) -> None:
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write("\n".join(["## Studio status", "", *lines]) + "\n")

    token, raw_url = env.get("STUDIO_TOKEN", ""), env.get("STUDIO_URL", "")
    if not token or not raw_url:
        print("::notice::STUDIO_TOKEN or STUDIO_URL is not set (environment `studio`); nothing sent")
        summary(["Skipped: STUDIO_TOKEN or STUDIO_URL is not set."])
        return 0
    try:
        base = studio_url(raw_url)
    except BadUrl as e:
        print(f"::error::{e}")  # one of studio_url's fixed messages
        return 1
    except Exception:  # quiet: never print an unexpected error's text, it could quote the URL
        print("::error::STUDIO_URL could not be checked")
        return 1
    if not TOKEN_SHAPE.fullmatch(token):
        print("::error::STUDIO_TOKEN is not a Studio token (hhs_ and 43 characters)")
        return 1
    sha, branch, repo = env.get("SHA", ""), env.get("BRANCH") or "main", env.get("REPO", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        print("::error::SHA or REPO is not set right")
        return 1

    gh = gh or ghapi.Api(repo, env["GH_TOKEN"])
    pulls = merged_pulls(gh, sha, branch)
    if not pulls:
        print(f"::notice::{sha[:7]} did not merge a pull request into {branch}; nothing sent")
        summary([f"No pull request merged {sha[:7]}."])
        return 0
    studio = studio or Studio(base, token)
    lines, failed = [], False
    for p in pulls:
        n = int(p["number"])
        merged_at = str(p["merged_at"])
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", merged_at):
            print(f"::error::PR #{n}: GitHub gave its merge time in an unexpected form; not sent")
            lines.append(f"- PR #{n}: not sent (unexpected merge time).")
            failed = True
            continue
        try:
            status = studio.post(ENDPOINT, {"repo": repo, "pr": n, "sha": sha, "merged_at": merged_at})
            note = f"; {QUEUED}" if status == 202 else ""
            print(f"Sent PR #{n} ({sha[:7]}) to the Studio{note}")
            lines.append(f"- Sent PR #{n} ({sha[:7]}){note}.")
        except StudioError as e:
            print(f"::error::PR #{n}: {e}")
            lines.append(f"- PR #{n}: not sent ({e}).")
            failed = True
    summary(lines)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
