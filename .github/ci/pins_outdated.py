"""Two pins in .github/workflows/test.yml that nothing else moves, checked each week (.github/workflows/pins.yml):

- python-fedora's container, quay.io/fedora/fedora:latest@sha256:<digest>: is <digest> still what latest is?
- RUST_LINT_TOOLCHAIN, the Rust of the fmt and clippy steps: is it still the newest stable?

Exit 0: both current. Exit 1: one is behind; the message says what to change it to. Exit 2: quay.io or
static.rust-lang.org didn't answer, so nothing could be said about that pin (said apart from "behind").

    python3 .github/ci/pins_outdated.py
"""

import re
import sys
import tomllib
import urllib.request
from collections.abc import Callable
from pathlib import Path

TEST_YML = Path(__file__).resolve().parents[1] / "workflows" / "test.yml"
FEDORA = "quay.io/fedora/fedora"
QUAY_MANIFEST = "https://quay.io/v2/fedora/fedora/manifests/latest"
RUST_CHANNEL = "https://static.rust-lang.org/dist/channel-rust-stable.toml"
TIMEOUT = 30  # seconds, each request
ACCEPT = ", ".join(["application/vnd.oci.image.index.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.v2+json"])

IMAGE = re.compile(r"^\s+image: " + re.escape(FEDORA) + r":latest@(sha256:[0-9a-f]{64})$", re.M)
TOOLCHAIN = re.compile(r'^  RUST_LINT_TOOLCHAIN: "(\d+\.\d+\.\d+)"$', re.M)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class FetchError(Exception):
    """A server didn't answer, or answered with something that isn't what it serves."""


def pins(text: str) -> tuple[str, str]:
    """test.yml's Fedora digest and lint toolchain; a ValueError when test.yml no longer has them as expected"""
    image, toolchain = IMAGE.search(text), TOOLCHAIN.search(text)
    if not image or not toolchain:
        raise ValueError(f"test.yml has no {FEDORA}:latest@sha256:... image or RUST_LINT_TOOLCHAIN: \"x.y.z\"")
    return image.group(1), toolchain.group(1)


def quay_digest() -> str:
    """the digest latest points to now: the registry's Docker-Content-Digest for its manifest (no login: public)"""
    req = urllib.request.Request(QUAY_MANIFEST, method="HEAD", headers={"Accept": ACCEPT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            digest = resp.headers.get("Docker-Content-Digest", "")
    except OSError as e:  # URLError, HTTPError, timeouts
        raise FetchError(f"{QUAY_MANIFEST}: {e}") from e
    if not DIGEST.fullmatch(digest):
        raise FetchError(f"{QUAY_MANIFEST}: no sha256 Docker-Content-Digest in the answer ({digest!r})")
    return digest


def rust_stable() -> str:
    """the newest stable Rust: pkg.rust.version of the stable channel's manifest, e.g. "1.100.1 (20ddd0171 ...)\""""
    try:
        with urllib.request.urlopen(RUST_CHANNEL, timeout=TIMEOUT) as resp:
            body = resp.read()
    except OSError as e:
        raise FetchError(f"{RUST_CHANNEL}: {e}") from e
    return stable_from_manifest(body)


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


def check(text: str, digest: Callable[[], str], stable: Callable[[], str]) -> tuple[int, list[str]]:
    """(exit code, one line per pin): 0 current, 1 behind, 2 couldn't check (behind wins if both happen)"""
    pinned_digest, pinned_rust = pins(text)
    lines, behind, unknown = [], False, False
    try:
        now = digest()
        if now == pinned_digest:
            lines.append(f"Fedora: {FEDORA}:latest is still {now}")
        else:
            behind = True
            lines.append(f"::error::Fedora: {FEDORA}:latest is now {now}, test.yml pins {pinned_digest}. "
                         f"Change python-fedora's image to {FEDORA}:latest@{now}")
    except FetchError as e:
        unknown = True
        lines.append(f"::error::Fedora: couldn't check the latest digest, quay.io didn't answer: {e}")
    try:
        now = stable()
        if newer(now, pinned_rust):
            behind = True
            lines.append(f"::error::Rust: stable is now {now}, test.yml's RUST_LINT_TOOLCHAIN is {pinned_rust}. "
                         f'Set RUST_LINT_TOOLCHAIN: "{now}" and fix the lints it brings')
        else:
            lines.append(f"Rust: RUST_LINT_TOOLCHAIN {pinned_rust} is the newest stable ({now})")
    except FetchError as e:
        unknown = True
        lines.append(f"::error::Rust: couldn't check the newest stable, static.rust-lang.org didn't answer: {e}")
    return (1 if behind else 2 if unknown else 0), lines


def main() -> int:
    code, lines = check(TEST_YML.read_text(encoding="utf-8"), quay_digest, rust_stable)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
