"""The part of a host name one owner holds (its registrable domain, "site"), by the Public Suffix List.

vpn.njit.edu -> njit.edu, vpn.ox.ac.uk -> ox.ac.uk, vpn.uni.k12.tx.us -> uni.k12.tx.us, jdoe.github.io ->
jdoe.github.io. Before 2026-12 the sign-in took a host's last two labels (three under a country's ac, co, edu...), so
every host under tx.us, gob.mx or github.io counted as one site and could get the saved password (threat model L08).

public_suffix_list.dat next to this file is https://publicsuffix.org/list/public_suffix_list.dat, unchanged (MPL-2.0,
its header says so). app/src-tauri/src/psl.rs reads the same file into the desktop and phone apps;
tests/connect/psl_cases.json holds the cases all of them must answer alike.

Standalone: stdlib only. sso.py runs alone (python3 -I, by path) and loads this file by its path.
"""

import ipaddress
from functools import cache
from pathlib import Path

LIST = Path(__file__).with_name("public_suffix_list.dat")
# Sign-in services where anyone can make a tenant (uni.okta.com, attacker.okta.com) that the list doesn't name: each
# tenant is a site of its own. The same in app/src-tauri/src/psl.rs.
TENANTS = ("okta.com", "okta-emea.com", "oktapreview.com")


def ascii_label(label: str) -> str:
    """A label as the address bar sends it: non-ASCII as punycode (xn--), the way the list's rules are matched."""
    return label if label.isascii() else "xn--" + label.encode("punycode").decode("ascii")


@cache
def rules() -> frozenset[str]:
    """The list's rules, in ASCII. Empty when the file is missing (a quick fix on a build without it): then a
    host is only ever its own site (registrable), never sharing a password with its neighbours."""
    try:
        text = LIST.read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    found = set(TENANTS)
    for line in text.splitlines():
        words = line.split()
        if words and not words[0].startswith("//"):
            found.add(".".join(ascii_label(part) for part in words[0].lower().split(".")))
    return frozenset(found)


def _suffix_len(labels: list[str], known: frozenset[str]) -> int:
    """How many labels at the end are a public suffix: an exception rule (!) wins, then the longest rule, a
    wildcard (*) standing for any one label; the default rule "*" is one label."""
    n, best = len(labels), 1
    for i in range(n):
        name = ".".join(labels[i:])
        if "!" + name in known:
            return n - i - 1
        if name in known or (i + 1 < n and "*." + ".".join(labels[i + 1:]) in known):
            best = max(best, n - i)
    return best


def registrable(host: str) -> str:
    """The host's registrable domain, lowercase and in ASCII. "" when the host is itself a public suffix (com,
    co.uk, github.io) or not a host name. An IP address stands for itself."""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return ""
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host
    except ValueError:  # quiet: a name, not an address: matched against the list below
        pass
    labels = [ascii_label(part) for part in host.split(".")]
    if not all(labels):
        return ""
    known = rules()
    if not known:
        return ".".join(labels)
    keep = _suffix_len(labels, known) + 1
    return ".".join(labels[-keep:]) if len(labels) >= keep else ""


def same_site(a: str, b: str) -> bool:
    """Both hosts belong to one owner: the same registrable domain, or the very same host."""
    site = registrable(a)
    if site and site == registrable(b):
        return True
    host = (a or "").strip().lower().rstrip(".")
    return bool(host) and host == (b or "").strip().lower().rstrip(".")
