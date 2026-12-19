"""The host keys of the clusters HPC Hub comes with, so their first login doesn't take whatever key it is shown
(TM-C11; before, every host was trusted on first use, StrictHostKeyChecking=accept-new). Read after your
known_hosts and the computer's (ssh_async._known_hosts, OpenSSH's GlobalKnownHostsFile): a key of these hosts
that isn't one of these is refused, as a changed key is, and none of them is ever written to your file.

Collected 2026-12-19 with ssh-keyscan from NJIT's network, every address each name has, all giving the same key:
- wulver.njit.edu: from inside NJIT's own network (Wulver's compute nodes).
- login.delta.ncsa.illinois.edu: also the fingerprints NCSA publishes (docs.ncsa.illinois.edu, Delta's login page).
- login.expanse.sdsc.edu: SDSC publishes none; from NJIT's network, so it differs from a laptop's first login.
A cluster that changes its keys needs this list changed with it (a quick fix ships it)."""

# hosts in clusters.ALL whose keys couldn't be collected: bouchet.ycrc.yale.edu answers only on Yale's network or
# VPN. Until someone there adds its lines, it is trusted on first use as before.
OWNER_TO_ADD = frozenset({"bouchet.ycrc.yale.edu"})

KNOWN = (
    "wulver.njit.edu ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBAYx09dNIgTTvrL6d5pefGwheRdRPdeEH11yFdTiwP5Z36925kN7AD6xsP9g1+gKeJVlYCPWMGnaQszmECUi1dM=\n"  # noqa: E501 - a key line is one line
    "wulver.njit.edu ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIE1fHC/JO1nd3l4spvoyygYEGCdUCzVNUrjHbdveiOQ9\n"
    "wulver.njit.edu ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQC/uT1l6TBJA7G8fr0eB+TFU+GaTaynNLFg0679jtkj1rL2wXUrWY3IT1EaEvhDApAoSpHzEN0OHusNZ7qyDBuLN1GTter+HN4AmhqtWErf6fBILStynNGm1jvFc1OZJPEz3w49KO8sDPR4CBZN0dPN1ObcvQEEA9Iy+HTvKMCo/f3b/blsRSw3HkyB1bnCpy4Mzfym1l4L7wHzfrkM9dorD6BkQPVv7lrkDQneAvZhH1Tt8olXSZvar2uzwIKdhwx28jNKjUaqNIGtyu38sS/fm+GTi73ugROHFvIPxaopYcVUhsfEq9KBYRcjw85aArrFRNGX6swVEtp/EOmCXLIhfEFR2fGw2soOLla/yyevMPi4CZKAH36cBW5tO3F984ce8kDyjSpVUrLsrCPVthFVRg4tE8Zub1TIVh1Wu4Q3omIHvTdl5U2qkWSyyfMRJYEopIGtaI3posYpdKWomtpTsiuDxEaWfCsEkgizOytZDBP2r0Z2N258/zGCzRQ0MOU=\n"  # noqa: E501 - a key line is one line
    "login.delta.ncsa.illinois.edu ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBMoBmtP1vVFW+S+z2YMcRWeux1MR7wqTZax9enqce+2UtV/aXqC52DXsH/el4CzaIU0ChE7N+V/OVT3ckAIlQuY=\n"  # noqa: E501 - a key line is one line
    "login.delta.ncsa.illinois.edu ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJQQ6L8NL73nGosxORFyRnVBzYikr3615oCa5xXzheDi\n"
    "login.delta.ncsa.illinois.edu ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCjyMG+Hh2RxyPmSzOolvQ06IkgokW6ldNRhRiSlxJ/QSl70PeKqct4EDTmHM2HrJeWAhe+bV/YPqsQp6MrcIzXZzUpfufhjtK+dxgC6FX7J0kW/34koGANPu1D5tyACjOIBejNnPVbTWURe5gh2f0PWoa0YF7MYqDJa3hg4QNrqKzgtBbL7UwFqTr9Ctdx9und3SDYzOQWYgCkbBNpQkXferpWLbQaLFHEI7yTvViV4Rq5PSZCbOWsoljwDlqaVmS31YnSFkmMesksTs8q/ymninJrI+Akm05Kh/yuk8L0IQDsex6jRBbfPlHjjOWfFi8wYtPodX7sdlaNZ3lI+Hz21jY7qa7AEpIAEoXsvOEfOOt4i1bf9IUeHoY9klQS/OFuys3QpG/vJcGwClBXULOvmXeBC5v4aO31Nmxp/zNKcpJ1MpSfw3CTRlwK7CUowa8/Uuk3Bna5Ckdw5qmq2X016E0LGfdkywVgLD/4ytu28qzymxru2qvIRbHDcTu1fxE=\n"  # noqa: E501 - a key line is one line
    "login.expanse.sdsc.edu ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILYDyKTQiB5m62VgMqwWg/JWcipKXVxKjJSnZF9U9BDT\n"
    "login.expanse.sdsc.edu ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQCbj/KZ01YotCYDsk+xM3w0TI/eNjQYycSVC2iTjb35Bxh+8Z+a5zUn+OKUrb/utVJZrgM7ynwEUhi/qKhrYrkspT5LzZKsxMSezVX711ZTRwV4EDRn33vDxEtHUlosTAY3QVjZur0OI1JuEjAmojczX3lpHDOPJ4fVrVu9aCi8szZaqzLpp0sMpo+hhi1c0N6AYFVidIt+8U02eKf0//oRMExOvFeuJ5wUD8LIjRKNhmbstzX9lp78ZL3vTlsCjXoAdLtN/tmZR3md4iHwwBXHL+OfREVV+rOTBEQBsJv/7+ju7xt4zEUBcDnFFKDHx83vmS76O6acXjS71vwraF0L\n"  # noqa: E501 - a key line is one line
)
