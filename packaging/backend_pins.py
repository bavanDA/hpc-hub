"""What the release build pins into the frozen backend, outside the hpc_hub package so a quick fix can't stand in.

packaging/backend.py imports this before a quick fix's py/ goes first on the path, so the copy frozen into the
backend's own archive is the one in sys.modules; hpc_hub reads it only from there (connect/vpn_helper.py
built_in_sha256). A quick fix carrying a module of this name is refused (refuses, and packaging/quick_fix.py pack).

VPN_HELPER_SHA256: the SHA-256 of the VPN helper this backend ships beside it (<resources>/vpn), in hex. The release
build writes it (packaging/pin_vpn_helper.py) after building the helper and before freezing the backend. Empty here:
a build from source has no helper to set up."""

import os

VPN_HELPER_SHA256 = ""

NAME = "backend_pins"


def refuses(fix: str) -> bool:
    """Does the quick fix in folder `fix` (its py/) carry a module of this name? Then it isn't loaded at all."""
    try:
        names = os.listdir(fix)
    except OSError:
        return False
    return any(n == NAME or n.startswith(NAME + ".") for n in names)
