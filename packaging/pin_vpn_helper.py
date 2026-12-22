"""Build the VPN helper's SHA-256 into the backend (packaging/backend_pins.py, outside hpc_hub).

    python packaging/pin_vpn_helper.py <helper>            write the helper's SHA-256 into the backend's code
    python packaging/pin_vpn_helper.py --check <helper>    exit 1 unless <helper> has the SHA-256 written there
                                                          (2: it couldn't be checked)
    --module <file> first: a copy of backend_pins.py instead (the PR tests pin and check one: test.yml)

The release build runs the first after building the helper and before freezing the backend, and the second on the
helper inside the finished app. The app installs the helper only from a copy with this SHA-256, checked in the
elevated step itself (hpc_hub/connect/vpn_helper.py, docs/design/vpn-helper.md)."""

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "packaging" / "backend_pins.py"
LINE = re.compile(r'^VPN_HELPER_SHA256 = "[0-9a-f]*"$', re.M)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pinned(module: Path = MODULE) -> str:
    m = LINE.search(module.read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"{module} has no VPN_HELPER_SHA256 line")
    return m.group(0).split('"')[1]


def pin(helper: Path, module: Path = MODULE) -> str:
    """Write `helper`'s SHA-256 into `module`, keeping the rest of it."""
    digest = sha256(helper)
    text = module.read_text(encoding="utf-8")
    if not LINE.search(text):
        raise ValueError(f"{module} has no VPN_HELPER_SHA256 line")
    module.write_text(LINE.sub(f'VPN_HELPER_SHA256 = "{digest}"', text, count=1), encoding="utf-8", newline="\n")
    return digest


def check(helper: Path, module: Path = MODULE) -> bool:
    want = pinned(module)
    return bool(want) and sha256(helper) == want


def main(argv: list[str]) -> int:
    try:
        return run(argv)
    except (OSError, ValueError) as e:  # never 1, which says the helper was read and is another one
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 2


def run(argv: list[str]) -> int:
    module = MODULE
    if len(argv) >= 2 and argv[0] == "--module":
        module, argv = Path(argv[1]), argv[2:]
    if len(argv) == 2 and argv[0] == "--check":
        ok = check(Path(argv[1]), module)
        print(f"{argv[1]}: {'the helper the backend was built with' if ok else 'NOT the helper the backend knows'}")
        return 0 if ok else 1
    if len(argv) == 1:
        print(f"{module}: VPN_HELPER_SHA256 = {pin(Path(argv[0]), module)}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
