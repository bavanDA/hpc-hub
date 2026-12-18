"""The few GitHub API calls the pull request comments need (claude_review.py, security_checks.py). Standard library
only: they run on the bare runner, from main's checkout, never from the pull request's."""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
BOT = "github-actions[bot]"


class Api:
    def __init__(self, repo: str, token: str | None = None):
        self.repo = repo
        self.token = token if token is not None else os.environ["GH_TOKEN"]

    def raw(self, path: str, method: str = "GET", body=None, accept: str = "application/vnd.github+json") -> bytes:
        url = path if path.startswith("https://") else API + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "hpc-hub-ci"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()

    def get(self, path: str):
        return json.loads(self.raw(path))

    def pages(self, path: str, key: str | None = None, limit: int = 3000) -> list:
        """Every item of a listed resource, 100 a page (key: the list's name when the answer is an object)."""
        out: list = []
        sep = "&" if "?" in path else "?"
        page = 1
        while len(out) < limit:
            got = self.get(f"{path}{sep}per_page=100&page={page}")
            items = got[key] if key else got
            out += items
            if len(items) < 100:
                break
            page += 1
        return out[:limit]

    def upsert_comment(self, number: int, marker: str, body: str) -> None:
        """One comment per pull request and marker: edited in place when it's there, posted when it's not."""
        mine = [c for c in self.pages(f"/repos/{self.repo}/issues/{number}/comments")
                if c["user"]["login"] == BOT and marker in (c.get("body") or "")]
        if mine:
            self.raw(f"/repos/{self.repo}/issues/comments/{mine[0]['id']}", "PATCH", {"body": body})
        else:
            self.raw(f"/repos/{self.repo}/issues/{number}/comments", "POST", {"body": body})


def quote_path(path: str) -> str:
    return urllib.parse.quote(path, safe="/")


# GitHub and Anthropic token shapes: none may reach a public comment, whatever a pull request talked Claude into
TOKEN = re.compile(r"\b(?:gh[opsur]_|github_pat_|sk-ant-)[A-Za-z0-9_\-]{8,}")


def clean(text, limit: int = 600) -> str:
    """Text that came from a pull request (or from Claude reading one), made safe to put in a comment: one line, no
    @mentions, no HTML comment that could pass for a marker, no table or code breakers."""
    s = " ".join(str(text or "").split())
    s = TOKEN.sub("[token removed]", s)
    s = s.replace("<!--", "").replace("-->", "").replace("@", "@\u200b").replace("|", "/").replace("`", "'")
    return s if len(s) <= limit else s[:limit - 3].rstrip() + "..."


HTTPError = urllib.error.HTTPError
