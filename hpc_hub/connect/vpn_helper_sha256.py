"""The SHA-256 of the VPN helper this HPC Hub ships (<resources>/vpn/hpc-hub-vpn-helper[.exe]), in hex.

The release build writes it (packaging/pin_vpn_helper.py) after building the helper and before freezing the backend,
so it is part of the backend's own code. Empty here: a build from source has no helper to install."""

SHA256 = ""
