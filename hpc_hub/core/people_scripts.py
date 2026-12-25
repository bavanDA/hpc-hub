"""The fixed scripts that change people on your server, each run with sudo (api/methods/people.py). The values are
checked first (core/people.py) and go in shlex-quoted, as variables at the script's top; the rest is the same text
every time.
The script checks the account again as root: never one below uid 1000, never the account that runs sudo ($SUDO_USER).
A key goes into the person's ~/.ssh as that person (runuser, else su), so root never follows a link they made in
their own home. No password is made, typed or sent anywhere.

One line, no newline and no double backslash: it runs through `sh -c '...'` from your login shell, whatever it is."""

import re
import shlex

from .people import FIRST_UID, LAST_UID, STATE_DIR, key_line, person_name, user_name
from .text import t

SUDOERS = "/etc/sudoers"  # and the files in /etc/sudoers.d that sudo reads (no "." or "~" in their names)
# a script's exit codes besides 0 (done) and 1 (a command failed: its own error is on stderr)
EXISTS, NO_ACCOUNT, SYSTEM, YOURSELF, NO_GROUP, ALREADY = 3, 4, 5, 6, 7, 10
HOME_THERE, HOME_SHARED, MAIN_GROUP, BUSY, STILL_SUDO = 11, 12, 13, 16, 18
STILL_OPEN, NO_PASSWORD, HOME_PART = 14, 15, 17  # done, with something you should know (NOTES)
REFUSALS = {EXISTS: "exists", NO_ACCOUNT: "noAccount", SYSTEM: "systemAccount", YOURSELF: "yourself",
            NO_GROUP: "noSudoGroup", HOME_THERE: "homeThere", HOME_SHARED: "homeShared", MAIN_GROUP: "mainGroup",
            BUSY: "busy", STILL_SUDO: "stillSudo"}
# each change's words when it is done (backend.people.done.*)
DONE = {"add": "added", "addKey": "keyAdded", "sudoOn": "sudoOn", "sudoOff": "sudoOff", "lock": "locked",
        "unlock": "unlocked", "remove": "removed", "removeHome": "removedHome"}
# the words instead of DONE's, by the exit code and the change
NOTES = {(STILL_OPEN, "lock"): "lockedOpen", (STILL_OPEN, "sudoOff"): "sudoOffOpen",
         (NO_PASSWORD, "add"): "addedNoPassword", (NO_PASSWORD, "sudoOn"): "sudoOnNoPassword",
         (HOME_PART, "removeHome"): "removedHomePart"}


# As the person (runuser, else su): their ~/.ssh/authorized_keys gets the key unless it is there (exit 10).
_PUT_KEY = "; ".join([
    'umask 077',
    's="$HPCHUB_HOME/.ssh"',
    'k="$s/authorized_keys"',
    'mkdir -p "$s" && chmod 700 "$s" || exit 1',
    'if [ ! -e "$k" ]; then touch "$k"; fi',
    # a pipe or a device there would never end
    'if [ ! -f "$k" ]; then echo "$k is not a file" >&2; exit 1; fi',
    'chmod 600 "$k" || exit 1',
    # a line commented out is no key
    "if grep -v '^[[:space:]]*#' \"$k\" | grep -qF -- \"$HPCHUB_BODY\"; then exit 10; fi",
    'if [ -s "$k" ] && [ -n "$(tail -c 1 "$k")" ]; then echo >> "$k"; fi',
    "printf '%s\\n' \"$HPCHUB_KEY\" >> \"$k\"",
])

_COMMON = [
    'umask 022',
    'PATH="$PATH:/usr/sbin:/sbin"',  # useradd and usermod, where sudo's PATH lacks them
]

# What the scripts call, each in a script only when it calls it (by the name on the left), in this order.
_HELPERS = [
    ("files", f'd={STATE_DIR}; f="$d/people.tsv"'),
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
    # whether a program of theirs runs (a sign-in that is open is one too): it keeps the groups it started with
    ("busy", 'busy() { stat -c %u /proc/[0-9]* 2>/dev/null | grep -qx "$uid"; }'),
    # what sudo itself says $u may do; "" where they may do nothing
    ("may", 'may() { LC_ALL=C sudo -n -l -U "$u" 2>/dev/null | grep "$1"; }'),
    # whether sudo asks $u for a password they don't have: an account made for a key only has none
    ("nopassword", 'nopassword() { case "$(getent shadow "$u" 2>/dev/null | cut -d: -f2)" in !*|"*"*) ;; *) return 1;; '
                   'esac; if may NOPASSWD >/dev/null; then return 1; fi; }'),
    # whether uid $1 is, or was, someone's: files of an account that is gone can still be there with its number, and
    # the next account with it would own them. $owners: who owns the folders where homes are
    ("taken", 'taken() { getent passwd "$1" >/dev/null 2>&1 || [ -e "$d/gone/$1" ] || '
              "printf '%s\\n' \"$owners\" | grep -qx \"$1\"; }"),
    # a uid nobody has or had ($n): the next one up, as useradd takes, else the first free from the start
    ("newuid", 'newuid() { owners=$(stat -c %u "$base"/* 2>/dev/null); '
            "low=$(awk '$1 == \"UID_MIN\" {print $2}' /etc/login.defs 2>/dev/null); "
            f'if [ "$low" -ge {FIRST_UID} ] 2>/dev/null && [ "$low" -le {LAST_UID} ]; then :; '
            f'else low={FIRST_UID}; fi; '
            f"n=$(getent passwd | awk -F: -v m=\"$low\" '$3 >= m && $3 <= {LAST_UID} {{m = $3 + 1}} END {{print m}}'); "
            'while taken "$n"; do n=$((n + 1)); done; '
            f'if [ "$n" -gt {LAST_UID} ]; then n=$low; while taken "$n"; do n=$((n + 1)); done; fi; '
            f'[ "$n" -le {LAST_UID} ]; }}'),
    # whether $home is theirs alone, so userdel -r may delete it: a folder (not a link) $uid owns, two levels down
    # at least; no other account's home is it or inside it, whatever path that one is written with; and no other disk
    # is mounted inside it
    ("alone", 'alone() { case "$home" in /*/?*) ;; *) return 1;; esac; '
              'case "$home" in *//*|*/./*|*/../*|*/.|*/..|*/|*[[:space:]]*) return 1;; esac; '
              'if [ -L "$home" ] || [ ! -d "$home" ]; then return 1; fi; '
              'if [ "$(stat -c %u -- "$home" 2>/dev/null)" != "$uid" ] || '
              '[ "$(stat -c %u -- "${home%/*}")" = "$uid" ]; then return 1; fi; '  # theirs, it could be swapped
              '[ -r /proc/self/mountinfo ] || return 1; '
              'real=$(readlink -f -- "$home") && [ -n "$real" ] || return 1; '
              "if H=\"$real/\" awk 'index($5, ENVIRON[\"H\"]) == 1 {o = 1} END {exit !o}' /proc/self/mountinfo; "
              'then return 1; fi; '
              'at=$(stat -L -c %d:%i -- "$home"); '
              "getent passwd | cut -d: -f1,6 | { while IFS=: read -r who h; do "
              'if [ "$who" = "$u" ]; then continue; fi; '
              'if [ -e "$h" ] && [ "$(stat -L -c %d:%i -- "$h")" = "$at" ]; then exit 1; fi; '
              'case "$(readlink -f -- "$h")/" in "$real"/*) exit 1;; esac; done; exit 0; }; }'),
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
        if name == "files":
            called = '"$d' in text or '"$f' in text
        else:
            called = re.search(rf"(?:^|[;&|{{(!]|\b(?:if|then|do|else|while|until))\s*{name}\b", text)
        if called:
            used.add(i)
            text += " " + helper
    return [helper for i, (_, helper) in enumerate(_HELPERS) if i in used]


# an account that is there: a person's (uid 1000 to 59999), never the one running sudo
_HOME = "home=$(printf '%s\\n' \"$line\" | cut -d: -f6)"
_ACCOUNT = [
    'line=$(getent passwd "$u") || fail 4 "$w_none"',
    "uid=$(printf '%s\\n' \"$line\" | cut -d: -f3)",
    f'if [ "$uid" -ge {FIRST_UID} ] 2>/dev/null && [ "$uid" -le {LAST_UID} ]; then :; else fail 5 "$w_system"; fi',
    'if [ "$u" = "${SUDO_USER:-}" ] || [ "$uid" = "${SUDO_UID:-}" ]; then fail 6 "$w_you"; fi',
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
        'newuid || fail 1 "$w_failed"',
        'useradd -m -u "$n" -s "$shell" -c "$name" "$u" || fail 1 "$w_failed"',
        "home=$(getent passwd \"$u\" | cut -d: -f6)",
        'if [ -n "$home" ] && [ "$home" != / ]; then chmod 700 "$home" || fail 1 "$w_failed"; fi',
        'k=0',
        'if [ -n "$key" ]; then putkey; r=$?; if [ "$r" -ne 0 ] && [ "$r" -ne 10 ]; then keep 0 0; '
        'fail 1 "$w_failed"; fi; k=1; fi',
        'keep "$k" 0',
        'if [ "$sudo" = 1 ]; then usermod -aG "$g" "$u" || fail 1 "$w_failed"; '
        'if nopassword; then fail 15 "$w_nopassword"; fi; fi',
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
        'if nopassword; then fail 15 "$w_nopassword"; fi',
        'say "$w_done"',
    ],
    "sudoOff": [
        *_ACCOUNT,
        # sudo from their main group: only changing that group takes it away, which HPC Hub doesn't do
        "gid=$(printf '%s\\n' \"$line\" | cut -d: -f4)",
        'for x in sudo wheel admin; do if [ "$(getent group "$x" | cut -d: -f3)" = "$gid" ]; then fail 13 "$w_main"; '
        'fi; done',
        'for x in sudo wheel admin; do '
        "if getent group \"$x\" | cut -d: -f4 | tr ',' '\\n' | grep -qxF -- \"$u\"; then "
        'gpasswd -d "$u" "$x" >/dev/null || fail 1 "$w_failed"; fi; done',
        'if may "may run the following" >/dev/null; then fail 18 "$w_still"; fi',  # from a line of their own
        'if busy; then fail 14 "$w_open"; fi',
        'say "$w_done"',
    ],
    "lock": [
        *_ACCOUNT,
        'usermod --expiredate 1 "$u" || fail 1 "$w_failed"',
        'k=$(was 2)',
        'keep "${k:--}" 1',
        'mkdir -p "$d/locked" && touch "$d/locked/$u"',  # its date is the day they were locked
        'if busy; then fail 14 "$w_open"; fi',
        'say "$w_done"',
    ],
    "unlock": [
        *_ACCOUNT,
        "usermod --expiredate '' \"$u\" || fail 1 \"$w_failed\"",
        'k=$(was 2)',
        'keep "${k:--}" 0',
        'rm -f "$d/locked/$u"',
        'say "$w_done"',
    ],
    "remove": [
        *_ACCOUNT,
        _HOME,
        'if [ "$wipe" = 1 ] && ! alone; then fail 12 "$w_shared"; fi',
        'if busy; then fail 16 "$w_busy"; fi',
        'if ! mkdir -p "$d/gone" || ! touch "$d/gone/$uid"; then fail 1 "$w_failed"; fi',  # never given to anyone again
        'if [ "$wipe" = 1 ]; then userdel -r "$u"; else userdel "$u"; fi',
        'r=$?',
        # userdel -r can fail after the account is gone already
        'if [ "$r" -ne 0 ] && getent passwd "$u" >/dev/null; then fail 1 "$w_failed"; fi',
        'keep - 0',
        'rm -f "$d/locked/$u"',
        'if [ "$r" -ne 0 ] && [ -e "$home" ] && [ "$wipe" = 1 ]; then fail 17 "$w_part"; fi',
        'say "$w_done"',
    ],
}


def _words(action: str, user: str) -> dict[str, str]:
    """What the script says, in the Terminal tab or back to HPC Hub: in en.json, with only the user name in."""
    def note(code: int) -> str:
        key = NOTES.get((code, action))
        return t(f"backend.people.done.{key}", user=user) if key else ""
    return {"w_done": t(f"backend.people.done.{DONE[action]}", user=user),
            "w_open": note(STILL_OPEN), "w_nopassword": note(NO_PASSWORD), "w_part": note(HOME_PART),
            "w_there": t("backend.people.done.keyThere", user=user),
            "w_failed": t("backend.people.terminalFailed", user=user),
            "w_exists": t("backend.people.exists", user=user),
            "w_none": t("backend.people.noAccount", user=user),
            "w_system": t("backend.people.systemAccount", user=user),
            "w_you": t("backend.people.yourself", user=user),
            "w_nogroup": t("backend.people.noSudoGroup"),
            "w_homethere": t("backend.people.homeThere", user=user),
            "w_shared": t("backend.people.homeShared", user=user),
            "w_main": t("backend.people.mainGroup", user=user),
            "w_busy": t("backend.people.busy", user=user),
            "w_still": t("backend.people.stillSudo", user=user)}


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
