"""Useful links in terminal output: VS Code tunnels, device sign-ins, remote control, local web servers, and web
pages (.html files) made on the cluster."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

URL_RE = re.compile(r"https?://[^\s'\"<>()`\x1b]+")  # ` : RFC 3986 has none; a Markdown code span ends there
# Sentence punctuation after a link is not part of it: the same set as the app's (terminals/wrappedLinks.ts TRAILING)
TRAILING = ".,;:!?'\")]}>"
CODE_RE = re.compile(r"\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}

TUNNEL, DEVICE_LOGIN, LOCAL_WEB, REMOTE, PAIR, PAGE, OTHER = (
    "tunnel", "device-login", "local-web", "remote", "pair", "page", "other")
# A file path ending in .html: index.html, site/index.html, ~/x/a.htm, /home/you/a.html, ./a.html; not in a web address
PAGE_RE = re.compile(r"(?<![\w/.~+@%-])((?:~/|\.{1,2}/|/)?(?:[\w.+@-]+/)*[\w+@-][\w.+@-]*\.html?)"
                     r"(?![\w/-])(?!\.\w)", re.I)
PAIR_RE = re.compile(r"(?:manualPairingCode\W+|pairing code\W+)([A-Z0-9]{4}-[A-Z0-9]{4})", re.I)
# Device sign-in pages opened for you (VS Code's GitHub/Microsoft login, Codex device auth)
DEVICE_HOSTS = ("github.com", "microsoft.com", "www.microsoft.com", "login.microsoft.com",
                "login.microsoftonline.com", "auth.openai.com")
DEVICE_PATHS = ("/login/device", "/devicelogin", "/codex/device")
# Browser OAuth sign-in pages printed by the coding agents (Claude, Antigravity, Cursor)
AGENT_LOGIN_PATHS = {
    "claude.ai": "/oauth/authorize",
    "claude.com": "/cai/oauth/authorize",
    "cursor.com": "/loginDeepControl",
}
# A remote control link, by host: its path. Any other link there (sign-in, docs, tips) is not one, so a tab doesn't
# show remote control on when it is off
REMOTE_PATHS = {"claude.ai": "/code/session_", "antigravity.google.com": "/r/", "antigravity.google": "/r/"}


@dataclass(frozen=True)
class Link:
    kind: str
    url: str
    code: str = ""
    host: str = ""
    port: int = 0


def classify(url: str, text: str = "", node: str = "") -> Link:
    url = url.rstrip(TRAILING)
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:  # quiet: "x.org[1]" ("Invalid IPv6 URL") or a port that isn't a number: no link to act on
        return Link(OTHER, url)
    if host == "vscode.dev" and parts.path.startswith("/tunnel"):
        return Link(TUNNEL, url)
    if parts.scheme == "https" and host in DEVICE_HOSTS and parts.path.rstrip("/") in DEVICE_PATHS:
        m = CODE_RE.search(text[text.find(url):] if url in text else text) or CODE_RE.search(text)
        return Link(DEVICE_LOGIN, url, code=m.group(1) if m else "")
    if parts.scheme == "https" and (
        (host in AGENT_LOGIN_PATHS and parts.path.rstrip("/") == AGENT_LOGIN_PATHS[host])
        or (host == "accounts.google.com" and parts.path.startswith("/o/oauth2/")
            and "antigravity.google" in parts.query)
    ):
        return Link(DEVICE_LOGIN, url)
    if host in REMOTE_PATHS and parts.path.startswith(REMOTE_PATHS[host]):
        return Link(REMOTE, url)
    if parts.scheme == "http" and port and (host in LOCAL_HOSTS or (node and host.startswith(node))):
        return Link(LOCAL_WEB, url, host=host, port=port)
    return Link(OTHER, url)


MIN_EDGE = 20  # narrower than this is no terminal a sign-in link is shown in
URL_PART_RE = re.compile(r"^[A-Za-z0-9._~:/?#\[\]@!$&*+,;=%-]+$")


def unwrap(text: str) -> str:
    """Join links that a boxed TUI split over lines ("https://x.com/r/" then "abc-v2" on the next line, or a long
    OAuth sign-in URL wrapped across multiple rows). A row that ends in a link joins the next when it ends in "/",
    is 60 characters or more, or runs to the screen's edge in a narrow terminal (a split pane, the phone): the
    widest row, when two or more rows reach it, so one long line alone isn't taken for the edge."""
    lines = text.splitlines()
    widths = [len(x.rstrip()) for x in lines]
    wide = max(widths, default=0)
    edge = wide if wide >= MIN_EDGE and widths.count(wide) >= 2 else 0
    out: list[str] = []
    joined = []  # was each row in out a row that ran to the edge
    for line, width in zip(lines, widths, strict=True):
        prev = out[-1].rstrip() if out else ""
        piece = line.strip()
        if prev and piece and URL_PART_RE.match(piece) and not piece.startswith(("http://", "https://")):
            found = URL_RE.findall(prev)
            at_edge = bool(edge) and joined[-1]
            if found and prev.endswith(found[-1]) and (prev.endswith("/") or len(prev) >= 60 or at_edge):
                out[-1] = prev + piece
                joined[-1] = width == edge  # the joined row reached the edge too: the link goes on
                continue
        out.append(line)
        joined.append(width == edge)
    return "\n".join(out)


def find_links(text: str, node: str = "") -> list[Link]:
    text = unwrap(text)
    seen, out = set(), []
    for m in PAIR_RE.finditer(text):
        if m.group(1) not in seen:
            seen.add(m.group(1))
            out.append(Link(PAIR, "", code=m.group(1)))
    for m in URL_RE.finditer(text):
        link = classify(m.group(0), text, node)
        if link.url not in seen and link.kind != OTHER:
            seen.add(link.url)
            out.append(link)
    for path in page_paths(URL_RE.sub(" ", text), cut_after(text)):
        if path not in seen:
            seen.add(path)
            out.append(Link(PAGE, path))
    return out


WRAPPED_RE = re.compile(r"(?:^|\s)([\w.+@~-]*/[\w.+@~/-]*)$")  # a line ending in a piece of a path


def cut_after(text: str) -> set[int]:
    """The lines right after one that ends in a web address running to the screen's edge: the address goes on at
    their start, cut anywhere ("https://x.org/a/n" then "ews/b.html"), so what starts them is no page (report
    20261215-e74a68: the page bar offered "ews/education/....html" and the cluster had no such file)."""
    lines = text.splitlines()
    wide = max((len(x.rstrip()) for x in lines), default=0)
    out = set()
    for i, line in enumerate(lines):
        end = line.rstrip()
        found = URL_RE.findall(end)
        if found and end.endswith(found[-1]) and len(end) >= wide * 0.8:
            out.add(i + 1)
    return out


def _pages_in(lines: list[str], i: int, wide: int, cut: set[int], skip: int) -> tuple[list[tuple[int, str]], int]:
    """([(start, path)], how far into the next line the last one runs) for line i. A full line whose path is cut
    inside its .html ending ("report.htm" then "l", "report." then "html", "report" then ".html") is read joined with
    the next line, so the page is whole and not the .htm file next to it (a cut before it, in a folder or the name, is
    page_paths' join from the line above). skip: the start of line i that ended a page above."""
    line = lines[i]
    found = [(m.start(1), m.group(1)) for m in PAGE_RE.finditer(line) if m.start() >= skip]
    nxt = lines[i + 1] if i + 1 < len(lines) else ""
    if (len(line) >= wide * 0.8 and line[-1:].strip() and nxt[:1].strip() and i + 1 not in cut):
        for m in PAGE_RE.finditer(line + nxt):
            ending = m.start(1) + m.group(1).rindex(".")
            if m.start() >= skip and m.start(1) < len(line) < m.end(1) and ending <= len(line):  # cut in .html
                return [x for x in found if x[0] < m.start(1)] + [(m.start(1), m.group(1))], m.end(1) - len(line)
    return found, 0


def page_paths(text: str, cut: set[int] = frozenset()) -> list[str]:
    """The .html paths in text. A long path the screen wrapped (".../proj/.claude" then "/worktrees/a.html" on the next
    line) is put back together: a page at the start of a line takes the path piece ending a full line above it, and
    one cut inside its name or ending is read with the line below (_pages_in). cut: lines whose start carries on a
    web address from the line above (cut_after), so no page starts there."""
    lines = text.splitlines()
    wide = max((len(x.rstrip()) for x in lines), default=0)
    out = []
    skip = 0
    for i in range(len(lines)):
        found, skip = _pages_in(lines, i, wide, cut, skip)
        line = lines[i]
        for start, path in found:
            if i in cut and not line[:start].strip():
                continue
            j = i - 1
            while not line[:start].strip() and j >= 0:
                prev = lines[j].rstrip()
                piece = WRAPPED_RE.search(prev)
                if not piece or len(prev) < wide * 0.8:  # a line that ended early wasn't wrapped
                    break
                path = piece.group(1) + path
                if prev[:piece.start(1)].strip():  # the path starts on that line
                    break
                line, start, j = prev, piece.start(1), j - 1
            out.append(path)
    return out


def local_url(link: Link, local_port: int) -> str:
    """Rewrite a node-local URL to the forwarded laptop port."""
    p = urlsplit(link.url)
    return urlunsplit((p.scheme, f"127.0.0.1:{local_port}", p.path, p.query, p.fragment))


def tunnel_name(url: str) -> str:
    """https://vscode.dev/tunnel/<name>/<path> -> name ("" for anything else)."""
    try:
        parts = urlsplit(url).path.split("/")
    except ValueError:  # quiet: not a web address urlsplit reads (a '[' after the host): no tunnel
        return ""
    return parts[2] if len(parts) > 2 and parts[1] == "tunnel" else ""


def tunnel_urls(name: str, folder: str) -> tuple[str, str]:
    """(desktop folder-uri, browser url) for a folder on that tunnel."""
    folder = "/" + folder.strip("/") if folder.strip("/") else ""
    return f"vscode-remote://tunnel+{name}{folder}", f"https://vscode.dev/tunnel/{name}{folder}"
