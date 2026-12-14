"""People on your server: the accounts on a server you added, and the fixed scripts that add, lock and remove them.

Reading needs no root: LIST prints "@tag value" lines (getent passwd and group, the last sign-in, HPC Hub's own state
file) that parse_list reads, so a banner around them changes nothing. Every change is one fixed script run with sudo
(api/methods/people.py): its values are checked here first and go in shlex-quoted, as variables at its top; the rest
of the script is the same text every time. The script checks the account again as root: never one below uid 1000,
never the account that runs sudo ($SUDO_USER). A key goes into the person's ~/.ssh as that person (runuser, else
su), so root never follows a link they made in their own home. No password is made, typed or sent anywhere.

One line, no newline and no double backslash: it runs through `sh -c '...'` from your login shell, whatever it is."""

import re
import shlex

from .my_key import public_line
from .text import t

STATE_DIR = "/var/lib/hpc-hub"  # root's, 0755; people.tsv 0644: "user<TAB>key 0|1<TAB>locked 0|1" ("-": not known)
FIRST_UID, LAST_UID = 1000, 59999
SUDO_GROUPS = ("sudo", "wheel", "admin")  # sudo is given with the first one there that the sudoers files grant
SUDOERS = "/etc/sudoers"  # and the files in /etc/sudoers.d that sudo reads (no "." or "~" in their names)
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
# a script's exit codes besides 0 (done) and 1 (a command failed: its own error is on stderr)
EXISTS, NO_ACCOUNT, SYSTEM, YOURSELF, NO_GROUP, ALREADY = 3, 4, 5, 6, 7, 10
HOME_THERE, HOME_SHARED, MAIN_GROUP = 11, 12, 13
REFUSALS = {EXISTS: "exists", NO_ACCOUNT: "noAccount", SYSTEM: "systemAccount", YOURSELF: "yourself",
            NO_GROUP: "noSudoGroup", HOME_THERE: "homeThere", HOME_SHARED: "homeShared", MAIN_GROUP: "mainGroup"}
# each change's words when it is done (backend.people.done.*)
DONE = {"add": "added", "addKey": "keyAdded", "sudoOn": "sudoOn", "sudoOff": "sudoOff", "lock": "locked",
        "unlock": "unlocked", "remove": "removed", "removeHome": "removedHome"}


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


# -- the scripts (root, through sudo) ------------------------------------------------------------------------------

# As the person (runuser, else su): their ~/.ssh/authorized_keys gets the key unless it is there (exit 10).
_PUT_KEY = "; ".join([
    'umask 077',
    's="$HPCHUB_HOME/.ssh"',
    'k="$s/authorized_keys"',
    'mkdir -p "$s" && chmod 700 "$s" && touch "$k" && chmod 600 "$k" || exit 1',
    'if grep -qF -- "$HPCHUB_BODY" "$k"; then exit 10; fi',
    'if [ -s "$k" ] && [ -n "$(tail -c 1 "$k")" ]; then echo >> "$k"; fi',
    "printf '%s\\n' \"$HPCHUB_KEY\" >> \"$k\"",
])

_COMMON = [
    'umask 022',
    'PATH="$PATH:/usr/sbin:/sbin"',  # useradd and usermod, where sudo's PATH lacks them
]

# What the scripts call, each in a script only when it calls it (by the name on the left), in this order.
_HELPERS = [
    ('"$f', f'd={STATE_DIR}; f="$d/people.tsv"'),
    ("say", "say() { printf '%s\\n' \"$1\"; }"),
    ("fail", 'fail() { say "$2"; exit "$1"; }'),
    # HPC Hub's line for $u: key ($1) and locked ($2); "- 0" (nothing known) leaves no line. Written to a file of
    # this run's own first, then moved over people.tsv
    ("write", 'write() { n="$f.new.$$"; if touch "$f" && '
              "{ awk -F'\\t' -v u=\"$u\" '$1 == u {next} {print}' \"$f\"; "
              "if [ \"$1\" = - ] && [ \"$2\" = 0 ]; then :; else printf '%s\\t%s\\t%s\\n' \"$u\" \"$1\" \"$2\"; fi; } "
              '> "$n" && chmod 644 "$n" && mv -f "$n" "$f"; then return 0; fi; rm -f "$n"; return 1; }'),
    # write, one run at a time: flock, else a lock folder (one a run left behind is taken after 30 seconds)
    ("keep", 'keep() { mkdir -p "$d" && chmod 755 "$d" || return 1; '
             'if command -v flock >/dev/null 2>&1; then ( flock 9 && write "$@" ) 9>"$d/people.lock"; return; fi; '
             'i=0; until mkdir "$d/people.lock.d" 2>/dev/null; do i=$((i + 1)); '
             'if [ "$i" -ge 30 ]; then rmdir "$d/people.lock.d" 2>/dev/null; i=0; fi; sleep 1; done; '
             'write "$@"; r=$?; rmdir "$d/people.lock.d"; return "$r"; }'),
    # what HPC Hub's line for $u says in column $1, "" when there is none
    ("was", "was() { awk -F'\\t' -v u=\"$u\" -v n=\"$1\" '$1 == u {print $n}' \"$f\" 2>/dev/null | tail -n 1; }"),
    # whether a sudoers file sudo reads has an active "%$1 ..." line (not one commented out)
    ("grants", f'grants() {{ for s in {SUDOERS} {SUDOERS}.d/*; do case "${{s##*/}}" in *.*|*~) continue;; esac; '
               'if grep -qsE "^[[:space:]]*%$1[[:space:]]" "$s"; then return 0; fi; done; return 1; }'),
    # the group sudo is given with ($g): the first of sudo, wheel, admin that is there and that sudoers grants
    ("group", 'group() { g=""; for x in sudo wheel admin; do '
              'if getent group "$x" >/dev/null 2>&1 && grants "$x"; then g=$x; break; fi; done; }'),
    # whether $home is theirs alone, so userdel -r may delete it: a folder (not a link) $uid owns, two levels down
    # at least, and no other account's home is it or inside it
    ("alone", 'alone() { case "$home" in /*/?*) ;; *) return 1;; esac; '
              'case "$home" in *//*|*/./*|*/../*|*/.|*/..|*/) return 1;; esac; '
              'if [ -L "$home" ] || [ ! -d "$home" ]; then return 1; fi; '
              'if [ "$(stat -c %u -- "$home" 2>/dev/null)" != "$uid" ]; then return 1; fi; '
              "if getent passwd | H=\"$home\" awk -F: -v u=\"$u\" "
              "'$1 != u && ($6 == ENVIRON[\"H\"] || index($6, ENVIRON[\"H\"] \"/\") == 1) {o = 1} END {exit !o}'; "
              'then return 1; fi; }'),
    # the key into their ~/.ssh as them (_PUT_KEY): runuser, else su
    ("putkey", 'putkey() { if command -v runuser >/dev/null 2>&1; then '
               'HPCHUB_HOME="$home" HPCHUB_KEY="$key" HPCHUB_BODY="$body" runuser -u "$u" -- sh -c "$put"; '
               'else HPCHUB_HOME="$home" HPCHUB_KEY="$key" HPCHUB_BODY="$body" su -s /bin/sh -c "$put" "$u"; fi; }'),
]


def _helpers(body: list[str]) -> list[str]:
    """The helpers body calls (a command's first word), and the ones those call."""
    text, used = "; ".join(body), set()
    for i in range(len(_HELPERS) - 1, -1, -1):
        name, helper = _HELPERS[i]
        called = re.search(rf"(?:^|[;&|{{(!]|\bthen|\bdo|\belse)\s*{name}\b", text) if name.isidentifier() else None
        if called or (not name.isidentifier() and name in text):
            used.add(i)
            text += " " + helper
    return [helper for i, (_, helper) in enumerate(_HELPERS) if i in used]


# an account that is there: a person's (uid 1000 to 59999), never the one running sudo
_HOME = "home=$(printf '%s\\n' \"$line\" | cut -d: -f6)"
_ACCOUNT = [
    'line=$(getent passwd "$u") || fail 4 "$w_none"',
    "uid=$(printf '%s\\n' \"$line\" | cut -d: -f3)",
    f'if [ "$uid" -ge {FIRST_UID} ] 2>/dev/null && [ "$uid" -le {LAST_UID} ]; then :; else fail 5 "$w_system"; fi',
    'if [ "$u" = "${SUDO_USER:-}" ]; then fail 6 "$w_you"; fi',
]

_BODIES = {
    "add": [
        'if getent passwd "$u" >/dev/null 2>&1; then fail 3 "$w_exists"; fi',
        # the folder useradd makes (its HOME base, /home by default): never one that is there already
        'base=$(useradd -D 2>/dev/null | sed -n "s/^HOME=//p" | head -n 1)',
        'if [ -z "$base" ]; then base=/home; fi',
        'if [ -e "$base/$u" ] || [ -L "$base/$u" ]; then fail 11 "$w_homethere"; fi',
        'group',
        'if [ "$sudo" = 1 ] && [ -z "$g" ]; then fail 7 "$w_nogroup"; fi',
        'shell=/bin/sh',
        'if [ -x /bin/bash ]; then shell=/bin/bash; fi',
        'useradd -m -s "$shell" -c "$name" "$u" || fail 1 "$w_failed"',
        "home=$(getent passwd \"$u\" | cut -d: -f6)",
        'if [ -n "$home" ] && [ "$home" != / ]; then chmod 700 "$home" || fail 1 "$w_failed"; fi',
        'k=0',
        'if [ -n "$key" ]; then putkey; r=$?; if [ "$r" -ne 0 ] && [ "$r" -ne 10 ]; then fail 1 "$w_failed"; fi; '
        'k=1; fi',
        'if [ "$sudo" = 1 ]; then usermod -aG "$g" "$u" || fail 1 "$w_failed"; fi',
        'keep "$k" 0',
        'say "$w_done"',
    ],
    "addKey": [
        *_ACCOUNT,
        _HOME,
        'putkey',
        'r=$?',
        'if [ "$r" -ne 0 ] && [ "$r" -ne 10 ]; then fail 1 "$w_failed"; fi',
        'l=$(was 3)',
        'keep 1 "${l:-0}"',
        'if [ "$r" -eq 10 ]; then fail 10 "$w_there"; fi',
        'say "$w_done"',
    ],
    "sudoOn": [
        *_ACCOUNT,
        'group',
        'if [ -z "$g" ]; then fail 7 "$w_nogroup"; fi',
        'usermod -aG "$g" "$u" || fail 1 "$w_failed"',
        'say "$w_done"',
    ],
    "sudoOff": [
        *_ACCOUNT,
        # sudo from their main group: only changing that group takes it away, which HPC Hub doesn't do
        "gid=$(printf '%s\\n' \"$line\" | cut -d: -f4)",
        'for x in sudo wheel admin; do if [ "$(getent group "$x" | cut -d: -f3)" = "$gid" ]; then fail 13 "$w_main"; '
        'fi; done',
        'for x in sudo wheel admin; do '
        "if getent group \"$x\" | cut -d: -f4 | tr ',' '\\n' | grep -qx -- \"$u\"; then "
        'gpasswd -d "$u" "$x" >/dev/null || fail 1 "$w_failed"; fi; done',
        'say "$w_done"',
    ],
    "lock": [
        *_ACCOUNT,
        'usermod --expiredate 1 "$u" || fail 1 "$w_failed"',
        'k=$(was 2)',
        'keep "${k:--}" 1',
        'say "$w_done"',
    ],
    "unlock": [
        *_ACCOUNT,
        "usermod --expiredate '' \"$u\" || fail 1 \"$w_failed\"",
        'k=$(was 2)',
        'keep "${k:--}" 0',
        'say "$w_done"',
    ],
    "remove": [
        *_ACCOUNT,
        _HOME,
        'if [ "$wipe" = 1 ] && ! alone; then fail 12 "$w_shared"; fi',
        'if [ "$wipe" = 1 ]; then userdel -r "$u" || fail 1 "$w_failed"; else userdel "$u" || fail 1 "$w_failed"; fi',
        'keep - 0',
        'say "$w_done"',
    ],
}


def _words(action: str, user: str) -> dict[str, str]:
    """What the script says, in the Terminal tab or back to HPC Hub: in en.json, with only the user name in."""
    return {"w_done": t(f"backend.people.done.{DONE[action]}", user=user),
            "w_there": t("backend.people.done.keyThere", user=user),
            "w_failed": t("backend.people.terminalFailed", user=user),
            "w_exists": t("backend.people.exists", user=user),
            "w_none": t("backend.people.noAccount", user=user),
            "w_system": t("backend.people.systemAccount", user=user),
            "w_you": t("backend.people.yourself", user=user),
            "w_nogroup": t("backend.people.noSudoGroup"),
            "w_homethere": t("backend.people.homeThere", user=user),
            "w_shared": t("backend.people.homeShared", user=user),
            "w_main": t("backend.people.mainGroup", user=user)}


def _script(action: str, values: dict[str, str], body: str) -> str:
    """The fixed text of body, with values (checked by the caller) set at its top, each shlex-quoted."""
    lines = _BODIES[body]
    said = " ".join(lines)
    words = {k: v for k, v in _words(action, values["u"]).items() if f'"${k}"' in said}  # only the ones it says
    values = {**values, **words, **({"put": _PUT_KEY} if "putkey" in said else {})}
    top = [f"{k}={shlex.quote(str(v))}" for k, v in values.items()]
    script = "; ".join([*top, *_COMMON, *_helpers(lines), *lines])
    if "\n" in script or "\\\\" in script:  # one line for any login shell: never reached, the values are checked
        raise RuntimeError(f"people: the {action} script isn't one plain line")
    return script


def _key_values(key: str) -> dict[str, str]:
    return {"key": key, "body": " ".join(key.split()[:2])}  # the same key with another comment is the same key


def add_script(user: str, name: str, key: str, sudo: bool) -> str:
    """A new account: home folder 700, no password (key only), their key when there is one, sudo when asked."""
    user, name, key = user_name(user, new=True), person_name(name), key_line(key)
    return _script("add", {"u": user, "name": name, **_key_values(key), "sudo": "1" if sudo is True else "0"}, "add")


def add_key_script(user: str, key: str) -> str:
    user, key = user_name(user), key_line(key, required=True)
    return _script("addKey", {"u": user, **_key_values(key)}, "addKey")


def sudo_script(user: str, on: bool) -> str:
    """Into the server's sudo group (sudo, else wheel, else admin), or out of each of them."""
    action = "sudoOn" if on is True else "sudoOff"
    return _script(action, {"u": user_name(user)}, action)


def lock_script(user: str, locked: bool) -> str:
    """The account expires (no sign-in at all, a key's neither) or not; its files stay."""
    action = "lock" if locked is True else "unlock"
    return _script(action, {"u": user_name(user)}, action)


def remove_script(user: str, home: bool) -> str:
    """userdel, with -r when their home folder goes too. userdel itself refuses while they are signed in."""
    action = "removeHome" if home is True else "remove"
    return _script(action, {"u": user_name(user), "wipe": "1" if home is True else "0"}, "remove")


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
    f"getent passwd | awk -F: '{_RANGE} {{print \"@u \" $0}}'",
    "getent group sudo wheel admin | sed 's/^/@g /'",
    f"if [ -r {STATE_DIR}/people.tsv ]; then sed 's/^/@s /' {STATE_DIR}/people.tsv; fi",
    "if command -v lastlog2 >/dev/null 2>&1; then lastlog2 2>/dev/null | sed 's/^/@l /'; "
    f"elif command -v lastlog >/dev/null 2>&1; then lastlog -u {FIRST_UID}-{LAST_UID} 2>/dev/null | sed 's/^/@l /'; "
    f"elif command -v last >/dev/null 2>&1; then getent passwd | awk -F: '{_RANGE} {{print $1}}' | "
    'while read -r p; do echo "@w $p $(last -F -n 1 -- "$p" 2>/dev/null | head -n 1)"; done; fi',
    'true',
])
LIST = f"sh -c {shlex.quote(_LIST)}"

_DATE = re.compile(r"[A-Z][a-z]{2} +[A-Z][a-z]{2} +\d{1,2} +\d{1,2}:\d{2}(?::\d{2})?(?: +[+-]\d{4})?(?: +\d{4})?")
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


def parse_list(output: str) -> dict | None:
    """LIST's lines as people.list answers them: {you, admin, group, people: [{user, name, uid, home, sudo, locked,
    key, last, you}]}, by uid. None when the script didn't answer (no @me line)."""
    you, groups, accounts, state, last = None, [], [], {}, {}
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
        elif tag == "@l":
            who, _, said = rest.strip().partition(" ")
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
        people.append({"user": user, "name": _clean(gecos.split(",")[0], NAME_LIMIT), "uid": int(uid),
                       "home": _clean(home, 300), "sudo": sudo, "locked": locked == "1",
                       "key": True if key == "1" else False if key == "0" else None,
                       "last": last.get(user, ""), "you": user == you})
    people.sort(key=lambda p: (p["uid"], p["user"]))
    return {"you": you, "admin": is_admin(" ".join(groups)),
            "group": next((g for g in SUDO_GROUPS if g in group_of), ""), "people": people}
