"""What the release build pins into the frozen backend, outside the hpc_hub package so a quick fix can't stand in.

packaging/backend.py imports this before a quick fix goes on the path (hpc_hub/core/fixload.py), so the copy frozen
into the backend's own archive is the one in sys.modules; hpc_hub reads it only from there (connect/vpn_helper.py
built_in_sha256). A quick fix carrying a module of this name is refused: packing it (packaging/quick_fix.py pack),
unpacking it (hpc_hub/core/quickfix.py unpack) and loading it (fixload.read_checked).

VPN_HELPER_SHA256: the SHA-256 of the VPN helper this backend ships beside it (<resources>/vpn), in hex. The release
build writes it (packaging/pin_vpn_helper.py) after building the helper and before freezing the backend. Empty here:
a build from source has no helper to set up."""

VPN_HELPER_SHA256 = ""
