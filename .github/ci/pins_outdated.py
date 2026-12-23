"""Two pins in .github/workflows/test.yml that nothing else moves, checked each week (.github/workflows/pins.yml):

- fedora: python-fedora-part's container, mirror.gcr.io/library/fedora:latest@sha256:<digest> (Docker Hub's official
  Fedora image through Google's mirror). It is called behind once Docker Hub's latest moved on from it more than
  GRACE_DAYS ago (the tag's tag_last_pushed).
- rust: RUST_LINT_TOOLCHAIN, the Rust of the fmt and clippy steps: is it still the newest stable?

Exit 0: current. Exit 1: behind; the message says what to change it to. Exit 2: hub.docker.com or
static.rust-lang.org didn't answer (or answered with something else), so nothing could be said: its own message,
apart from "behind". Only https: a redirect is refused, not followed.

    python3 .github/ci/pins_outdated.py fedora|rust
"""

import http.client
import json
import re
import sys
import time
import tomllib
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

TEST_YML = Path(__file__).resolve().parents[1] / "workflows" / "test.yml"
FEDORA = "mirror.gcr.io/library/fedora"
HUB_TAG = "https://hub.docker.com/v2/namespaces/library/repositories/fedora/tags/latest"
RUST_CHANNEL = "https://static.rust-lang.org/dist/channel-rust-stable.toml"
TIMEOUT = 30  # seconds, each request
GRACE_DAYS = 14

IMAGE = re.compile(r"^\s+image: " + re.escape(FEDORA) + r":latest@(sha256:[0-9a-f]{64})$", re.M)
TOOLCHAIN = re.compile(r'^  RUST_LINT_TOOLCHAIN: "(\d+\.\d+\.\d+)"$', re.M)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class FetchError(Exception):
    """A server didn't answer, or answered with something that isn't what it serves."""


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Both servers answer directly; a redirect (to http, say) is refused, not followed"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise FetchError(f"{req.full_url}: answered {code} to {newurl}; redirects are not followed")


OPENER = urllib.request.build_opener(NoRedirects)
NETWORK = (OSError, http.client.HTTPException)  # URLError, HTTPError, timeouts; IncompleteRead, BadStatusLine


def pins(text: str) -> tuple[str, str]:
    """test.yml's Fedora digest and lint toolchain; a ValueError when test.yml no longer has them as expected"""
    image, toolchain = IMAGE.search(text), TOOLCHAIN.search(text)
    if not image or not toolchain:
        raise ValueError(f"test.yml has no {FEDORA}:latest@sha256:... image or RUST_LINT_TOOLCHAIN: \"x.y.z\"")
    return image.group(1), toolchain.group(1)


def fetch(url: str) -> bytes:
    try:
        with OPENER.open(url, timeout=TIMEOUT) as resp:
            return resp.read()
    except NETWORK as e:
        raise FetchError(f"{url}: {e!r}") from e


def hub_latest() -> tuple[str, float]:
    """Docker Hub's fedora:latest now: its digest, and when the tag was last moved (Unix seconds)"""
    try:
        tag = json.loads(fetch(HUB_TAG))
        digest, pushed = tag["digest"], tag["tag_last_pushed"]
        when = datetime.fromisoformat(pushed).timestamp()
    except (ValueError, KeyError, TypeError) as e:  # not JSON or UTF-8, a field missing, not a date
        raise FetchError(f"{HUB_TAG}: not a tag with a digest and tag_last_pushed ({e!r})") from e
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise FetchError(f"{HUB_TAG}: digest {digest!r} is not a sha256 digest")
    return digest, when


def rust_stable() -> str:
    """the newest stable Rust: pkg.rust.version of the stable channel's manifest, e.g. "1.100.1 (20ddd0171 ...)\""""
    return stable_from_manifest(fetch(RUST_CHANNEL))


def stable_from_manifest(body: bytes) -> str:
    try:
        version = tomllib.loads(body.decode("utf-8"))["pkg"]["rust"]["version"]
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, KeyError, TypeError) as e:
        raise FetchError(f"{RUST_CHANNEL}: not a channel manifest with pkg.rust.version ({e})") from e
    m = VERSION.match(str(version))
    if not m:
        raise FetchError(f"{RUST_CHANNEL}: pkg.rust.version {version!r} is not a version")
    return m.group(0)


def newer(a: str, b: str) -> bool:
    """a is a later x.y.z than b"""
    return tuple(map(int, a.split("."))) > tuple(map(int, b.split(".")))


def check_fedora(text: str, latest: Callable[[], tuple[str, float]], now: float) -> tuple[int, str]:
    """(exit code, message) for the Fedora pin"""
    pinned = pins(text)[0]
    try:
        digest, pushed = latest()
    except FetchError as e:
        return 2, f"::error::Fedora: couldn't check the latest digest, hub.docker.com didn't answer: {e}"
    if digest == pinned:
        return 0, f"Fedora: fedora:latest is still test.yml's {pinned}"
    days = (now - pushed) / 86400
    if days > GRACE_DAYS:
        return 1, (f"::error::Fedora: fedora:latest moved on from test.yml's {pinned} to {digest} {days:.0f} days "
                   f"ago. Change python-fedora-part's image to {FEDORA}:latest@{digest}")
    return 0, (f"Fedora: fedora:latest moved on from test.yml's {pinned} to {digest} {days:.1f} days ago; "
               f"called behind after {GRACE_DAYS} days")


def check_rust(text: str, stable: Callable[[], str]) -> tuple[int, str]:
    """(exit code, message) for the lints' Rust"""
    pinned = pins(text)[1]
    try:
        now = stable()
    except FetchError as e:
        return 2, f"::error::Rust: couldn't check the newest stable, static.rust-lang.org didn't answer: {e}"
    if newer(now, pinned):
        return 1, (f"::error::Rust: stable is now {now}, test.yml's RUST_LINT_TOOLCHAIN is {pinned}. "
                   f'Set RUST_LINT_TOOLCHAIN: "{now}" and fix the lints it brings')
    return 0, f"Rust: RUST_LINT_TOOLCHAIN {pinned} is the newest stable ({now})"


def main(argv: list[str]) -> int:
    text = TEST_YML.read_text(encoding="utf-8")
    if argv == ["fedora"]:
        code, line = check_fedora(text, hub_latest, time.time())
    elif argv == ["rust"]:
        code, line = check_rust(text, rust_stable)
    else:
        print("usage: pins_outdated.py fedora|rust", file=sys.stderr)
        return 2
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
