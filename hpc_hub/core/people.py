"""People on your server: the accounts on a server you added. What you type about them is checked here, and the list is
read; the scripts that change them are core/people_scripts.py.

Reading needs no root: LIST prints "@tag value" lines (getent passwd and group, the last sign-in, HPC Hub's own state
files) that parse_list reads, so a banner around them changes nothing."""

import re
import shlex
from datetime import datetime

from .my_key import public_line
from .text import t

STATE_DIR = "/var/lib/hpc-hub"  # root's, 0755; people.tsv 0644: "user<TAB>key 0|1<TAB>locked 0|1" ("-": not known)
# and locked/USER, as old as the lock, with the end date the account had before; gone/N, an empty file for each number
# an account that was removed had, as a user or as its group; locks/ (0700): locks/USER, in
# lowercase, while a change of them runs
FIRST_UID, LAST_UID = 1000, 59999
SUDO_GROUPS = ("sudo", "wheel", "admin")  # sudo is given with the first one there that the sudoers files grant
NEW_USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")  # what Add takes
USER = re.compile(r"[A-Za-z_][A-Za-z0-9._-]{0,31}")  # an account already there (never "-x", never all digits)
NAME_LIMIT = 60
KEY_LIMIT = 16_000
# names a system or a package uses for itself: never a person's
SYSTEM_NAMES = frozenset({
    "root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data",
    "backup", "list", "irc", "gnats", "nobody", "nogroup", "sshd", "admin", "sudo", "wheel", "adm", "staff", "users",
    "operator", "halt", "shutdown", "ftp", "postfix", "dbus", "messagebus", "polkitd", "syslog", "_apt", "tss",
    "uuidd", "tcpdump", "landscape", "pollinate", "lxd", "docker", "chrony", "ntp", "rpc", "rpcuser", "nfsnobody",
    "avahi", "colord", "geoclue", "pulse", "rtkit", "saned", "usbmux", "dnsmasq", "mysql", "postgres", "redis",
    "nginx", "apache", "http", "git", "tty", "disk", "kmem", "dialout", "cdrom", "floppy", "tape", "audio", "video",
    "plugdev", "netdev", "input", "render", "kvm", "shadow", "utmp", "ssl-cert", "systemd", "nvidia-persistenced",
    "slurm", "munge", "ubuntu", "debian", "fedora", "centos", "rocky", "ec2-user", "cloud-user", "guest",
})
NO_SHELL = frozenset({"nologin", "false", "true", "sync", "shutdown", "halt"})


# -- what you typed ------------------------------------------------------------------------------------------------

def user_name(value, new: bool = False) -> str:
    """A user name on the server, checked: new, the stricter rule Add makes accounts with. Never a system's name."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(t("backend.people.userEmpty"))
    value = value.strip()
    if not (NEW_USER if new else USER).fullmatch(value):
        raise ValueError(t("backend.people.badUser", user=value[:40]))
    if value.lower() in SYSTEM_NAMES or value.lower().startswith("systemd-"):
        raise ValueError(t("backend.people.systemName", user=value))
    return value


def person_name(value) -> str:
    """Their full name as the account keeps it (GECOS): plain text on one line, without ":", "," or "\\"."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(t("backend.people.badName"))
    value = value.strip()
    if len(value) > NAME_LIMIT:
        raise ValueError(t("backend.people.nameTooLong", n=NAME_LIMIT))
    if re.search(r"[\x00-\x1f\x7f:,\\=]", value):
        raise ValueError(t("backend.people.badName"))
    return value


def key_line(value, required: bool = False) -> str:
    """One public key line: its type, its base64, and its comment only when that is plain. "" for none (Add: their
    key comes later)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValueError(t("backend.people.keyEmpty"))
        return ""
    line = public_line(value) if isinstance(value, str) and len(value) <= KEY_LIMIT else ""
    if not line:
        raise ValueError(t("backend.people.badKey"))
    return line


# -- reading (no root) ---------------------------------------------------------------------------------------------

ADMIN_CHECK = "id -nG"  # at sign-in: is your account in a sudo group there


def is_admin(groups: str) -> bool:
    return any(g in SUDO_GROUPS for g in groups.split())


_RANGE = f"$3 >= {FIRST_UID} && $3 <= {LAST_UID}"
_LIST = "; ".join([
    'PATH="$PATH:/usr/sbin:/sbin"',
    'LC_ALL=C',  # dates in English, as _DATE reads them
    'export LC_ALL',
    'echo "@me $(id -un)"',
    'echo "@groups $(id -nG)"',
    'echo "@z $(date +%z)"',  # last's dates have no time zone: they are in the server's
    f"getent passwd | awk -F: '{_RANGE} {{print \"@u \" $0}}'",
    "getent group sudo wheel admin | sed 's/^/@g /'",
    f"if [ -r {STATE_DIR}/people.tsv ]; then sed 's/^/@s /' {STATE_DIR}/people.tsv; fi",
    "if command -v lastlog2 >/dev/null 2>&1; then lastlog2 2>/dev/null | sed 's/^/@l /'; "
    f"elif command -v lastlog >/dev/null 2>&1; then lastlog -u {FIRST_UID}-{LAST_UID} 2>/dev/null | sed 's/^/@l /'; "
    f"elif command -v last >/dev/null 2>&1; then getent passwd | awk -F: '{_RANGE} {{print $1}}' | "
    'while read -r p; do echo "@w $p $(last -F -n 1 -- "$p" 2>/dev/null | head -n 1)"; done; fi',
    f'for x in {STATE_DIR}/locked/*; do if [ -e "$x" ]; then stat -c "@k %Y %n" "$x"; fi; done',
    'true',
])
LIST = f"sh -c {shlex.quote(_LIST)}"

_DATE = re.compile(r"[A-Z][a-z]{2} +[A-Z][a-z]{2} +\d{1,2} +\d{1,2}:\d{2}(?::\d{2})?(?: +[+-]\d{4})?(?: +\d{4})?")
_NEVER_WORDS = re.compile("Never logged in", re.I)
_NEVER = re.compile(r"\*\*\s*(Never logged in)\s*\*\*", re.I)


def _clean(text: str, limit: int = 120) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()[:limit]


def _seen(said: str) -> str:
    """The last sign-in in a lastlog, lastlog2 or last line, as the server wrote it; "" when it says none."""
    never = _NEVER.search(said)
    if never:
        return never.group(1)
    date = _DATE.search(said)
    return re.sub(" +", " ", date.group(0)) if date else ""


def _when(seen: str, zone: str) -> int | None:
    """_seen's words as seconds since 1970, 0 for never, None when they are no date that says it all."""
    if not seen:
        return None
    if _NEVER_WORDS.fullmatch(seen):
        return 0
    parts = seen.split()
    if len(parts) == 5:  # last's: no time zone, so the server's
        parts.insert(4, zone)
    if not re.fullmatch(r"[+-]\d{4}", parts[4] if len(parts) == 6 else ""):  # newer Pythons read a date without it
        return None
    try:
        return int(datetime.strptime(" ".join(parts), "%a %b %d %H:%M:%S %z %Y").timestamp())
    except (ValueError, OverflowError):  # quiet: a date without its year or zone is shown as the server wrote it
        return None


def parse_list(output: str) -> dict | None:
    """LIST's lines as people.list answers them: {you, admin, group, people: [{user, name, uid, home, sudo, locked,
    key, last, last_at, locked_at, you}]}, by uid; last_at and locked_at in seconds since 1970 (last_at 0: never), None
    when not known. None when the script didn't answer (no @me line)."""
    you, groups, accounts, state, last = None, [], [], {}, {}
    zone, locked_at, everyone = "+0000", {}, False  # everyone: lastlog answered, so who it leaves out never came
    group_of: dict[str, tuple[str, set[str]]] = {}  # sudo group -> (its gid, its members)
    for line in output.splitlines():
        tag, _, rest = line.partition(" ")
        if tag == "@me":
            you = _clean(rest)
        elif tag == "@groups":
            groups = rest.split()
        elif tag == "@u":
            accounts.append(rest)
        elif tag == "@g":
            parts = rest.strip().split(":")
            if len(parts) == 4 and parts[0] in SUDO_GROUPS:
                group_of[parts[0]] = (parts[2], {m.strip() for m in parts[3].split(",") if m.strip()})
        elif tag == "@s":
            parts = rest.rstrip("\r").split("\t")
            if len(parts) == 3:
                state[parts[0]] = (parts[1].strip(), parts[2].strip())
        elif tag == "@z":
            zone = rest.strip()
        elif tag == "@k":
            at, _, path = rest.partition(" ")
            if at.isdigit():
                locked_at[path.rsplit("/", 1)[-1]] = int(at)
        elif tag == "@l":
            who, _, said = rest.strip().partition(" ")
            everyone = everyone or who == "Username"
            if who and who != "Username" and who not in last:
                last[who] = _seen(said)
        elif tag == "@w":
            who, _, said = rest.partition(" ")
            first = said.split(None, 1)
            last[who] = _seen(said) if first and first[0] == who else ""
    if you is None:
        return None
    people = []
    for row in accounts:
        parts = row.split(":")
        if len(parts) != 7 or not parts[2].isdigit():
            continue
        user, _, uid, gid, gecos, home, shell = parts
        if not FIRST_UID <= int(uid) <= LAST_UID or not user or _clean(user) != user:
            continue
        if shell.strip().rsplit("/", 1)[-1] in NO_SHELL:
            continue
        sudo = any(user in members or gid == g_id for g_id, members in group_of.values())
        key, locked = state.get(user, ("", ""))
        seen = last.get(user, "Never logged in" if everyone else "")
        people.append({"user": user, "name": _clean(gecos.split(",")[0], NAME_LIMIT), "uid": int(uid),
                       "home": _clean(home, 300), "sudo": sudo, "locked": locked == "1",
                       "key": True if key == "1" else False if key == "0" else None,
                       "last": seen, "last_at": _when(seen, zone),
                       "locked_at": locked_at.get(user) if locked == "1" else None, "you": user == you})
    people.sort(key=lambda p: (p["uid"], p["user"]))
    return {"you": you, "admin": is_admin(" ".join(groups)),
            "group": next((g for g in SUDO_GROUPS if g in group_of), ""), "people": people}
