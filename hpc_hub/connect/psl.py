"""The part of a host name one owner holds (its registrable domain, "site"), by the Public Suffix List.

vpn.njit.edu -> njit.edu, vpn.ox.ac.uk -> ox.ac.uk, vpn.uni.k12.tx.us -> uni.k12.tx.us, jdoe.github.io ->
jdoe.github.io.

public_suffix_list.dat next to this file is https://publicsuffix.org/list/public_suffix_list.dat, unchanged (MPL-2.0,
its header says so). app/src-tauri/src/psl.rs reads the same file into the desktop and phone apps;
tests/connect/psl_cases.json holds the cases all of them must answer alike.

A host name is read first as the address bar reads it (UTS-46, the WHATWG URL host parser; psl.rs has it from
the url crate): full-width and ideographic dots are dots, case and compatibility forms fold (ß and ς kept), the
code points UTS-46 ignores are dropped, and a name it refuses (a "/" or a space in it, a broken xn-- label, mixed
right-to-left and left-to-right letters...) is no host name: no site. An address written in another way (127.1,
full-width digits) is not a name either. A character newer than this Python's Unicode is refused, where the apps'
newer tables may know it.

Standalone: stdlib only. sso.py runs alone (python3 -I, by path) and loads this file by its path.
"""

import ipaddress
import re
import unicodedata
from functools import cache
from pathlib import Path

LIST = Path(__file__).with_name("public_suffix_list.dat")
# Sign-in services where anyone can make a tenant (uni.okta.com, other.okta.com) that the list doesn't name: each
# tenant is a site of its own. The same in app/src-tauri/src/psl.rs.
TENANTS = ("okta.com", "okta-emea.com", "oktapreview.com")

# UTS-46's mapping table where NFKC and case folding alone don't give it (the url crate's answers):
IGNORED = dict.fromkeys([  # dropped: soft hyphen, joiners and fillers, variation selectors, BOM...
    0x00AD, 0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x200B, *range(0x2060, 0x2065),
    *range(0x206A, 0x2070), 0x3164, *range(0xFE00, 0xFE10), 0xFEFF, 0xFFA0, *range(0x1BCA0, 0x1BCA4),
    *range(0x1D173, 0x1D17B), *range(0xE0100, 0xE01F0)])
SIGMA = dict.fromkeys([0x03F2, 0x1D6D3, 0x1D70D, 0x1D747, 0x1D781, 0x1D7BB], "\u03c3")  # compatibility sigmas -> σ
KEEP = {"\u00df": "\u00df", "\u03c2": "\u03c2", "\u1e9e": "\u00df"}  # ß and ς stay (not ss, σ); ẞ is ß
DOTS = ".\u3002\uff0e\uff61"  # . 。 ． ｡
STOPS = str.maketrans(DOTS[1:], "...")
# What the URL parser refuses in a host (forbidden domain code points), and what UTS-46 disallows that is no
# control, format, private or unassigned character
REFUSED = frozenset("#/:<>?@[\\]^|%\x7f") | frozenset(map(chr, [*range(0x2FF0, 0x3000), 0x31EF, 0xFFFC, 0xFFFD]))
JOINERS = "\u200c\u200d"
BIDI_RTL = {"R", "AL", "AN"}
BIDI_R = {"R", "AL", "AN", "EN", "ES", "CS", "ET", "ON", "BN", "NSM"}  # RFC 5893's rules
BIDI_L = {"L", "EN", "ES", "CS", "ET", "ON", "BN", "NSM"}
# Unicode's White_Space, what Rust's trim() takes off: str.strip() would take U+001C-U+001F too, which a URL refuses
WHITE_SPACE = "".join(c for c in map(chr, range(0x3001)) if c.isspace() and c not in "\x1c\x1d\x1e\x1f")
NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")  # a last label the URL parser reads as part of an IPv4 address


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


def _mapped(text: str) -> str | None:
    """UTS-46's mapping: ignored code points dropped, NFKC, case folded (ß and ς kept), NFC, every dot a "."
    None for a character that maps to something with a dot in it (⒈, ︒): UTS-46 disallows those."""
    text = text.translate(IGNORED).translate(SIGMA)
    if any(c not in DOTS and any(d in unicodedata.normalize("NFKC", c) for d in DOTS) for c in text):
        return None
    text = unicodedata.normalize("NFKC", text)
    return unicodedata.normalize("NFC", "".join(KEEP.get(c) or c.casefold() for c in text)).translate(STOPS)


def _char_ok(c: str) -> bool:
    kind = unicodedata.category(c)
    return not (c in REFUSED or c.isspace() or kind in ("Cc", "Cs", "Co", "Cn") or (kind == "Cf" and c not in JOINERS))


def _label_ok(label: str) -> bool:
    """UTS-46's validity: no refused character, no combining mark first, a joiner only after a virama"""
    if not all(map(_char_ok, label)) or unicodedata.category(label[0]).startswith("M"):
        return False
    return all(c not in JOINERS or (i and unicodedata.combining(label[i - 1]) == 9) for i, c in enumerate(label))


def _bidi_ok(label: str) -> bool:
    """RFC 5893's rule for each label of a name with right-to-left letters in it"""
    kinds = [unicodedata.bidirectional(c) for c in label]
    last = next((k for k in reversed(kinds) if k != "NSM"), "")
    if kinds[0] in ("R", "AL"):
        return set(kinds) <= BIDI_R and last in ("R", "AL", "EN", "AN") and not {"EN", "AN"} <= set(kinds)
    return kinds[0] == "L" and set(kinds) <= BIDI_L and last in ("L", "EN")


def ascii_host(host: str) -> str:
    """A host name as the address bar sends it (UTS-46): vpn。njit。edu and ｖｐｎ．ｎｊｉｔ．ｅｄｕ -> vpn.njit.edu,
    BÜCHER.de -> xn--bcher-kva.de, r\u00adit.edu -> rit.edu. "" when it refuses it (vpn.njit.edu/x, a b.edu). A final
    dot stays."""
    host = (host or "").strip(WHITE_SPACE)
    mapped = None if any(c.isspace() for c in host) else _mapped(host)
    if not mapped:
        return ""
    labels = []
    for label in mapped.split("."):
        if label.startswith("xn--"):  # must decode, to a non-ASCII label already in its mapped form
            try:
                label = label[4:].encode("ascii").decode("punycode")
            except (UnicodeError, ValueError):  # quiet: not punycode: no host name, said by the ""
                return ""
            if label.isascii() or _mapped(label) != label:
                return ""
        if label and not _label_ok(label):
            return ""
        labels.append(label)
    rtl = any(unicodedata.bidirectional(c) in BIDI_RTL for label in labels for c in label)
    if rtl and not all(_bidi_ok(label) for label in labels if label):
        return ""
    return ".".join(ascii_label(label) for label in labels)


def _address(host: str) -> str:
    """The host as written, lowercase, when it is an IP address (::1, [::1], 10.0.0.1), else """""
    host = (host or "").strip(WHITE_SPACE).lower().rstrip(".")
    if not host or "%" in host:  # a zone (fe80::1%eth0) is no host of a URL
        return ""
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host
    except ValueError:  # quiet: a name, not an address: said by the ""
        return ""


def registrable(host: str) -> str:
    """The host's registrable domain, lowercase and in ASCII (read as ascii_host reads it). "" when the host is
    itself a public suffix (com, co.uk, github.io) or not a host name. An IP address stands for itself; one
    written in another way (127.1, full-width digits) is neither."""
    if address := _address(host):
        return address
    name = ascii_host(host).rstrip(".")
    if not name or NUMBER.fullmatch(name.rsplit(".", 1)[-1]):
        return ""
    labels = name.split(".")
    if not all(labels):
        return ""
    known = rules()
    if not known:
        return ".".join(labels)
    keep = _suffix_len(labels, known) + 1
    return ".".join(labels[-keep:]) if len(labels) >= keep else ""


def same_site(a: str, b: str) -> bool:
    """Both hosts belong to one owner: the same registrable domain, or the very same host (as ascii_host reads
    it)."""
    site = registrable(a)
    if site and site == registrable(b):
        return True
    host = _address(a) or ascii_host(a).rstrip(".")
    return bool(host) and host == (_address(b) or ascii_host(b).rstrip("."))
