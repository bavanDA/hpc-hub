"""The fixed scripts that change people on your server, each run with sudo (api/methods/people.py). The values are
checked first (core/people.py) and go in shlex-quoted, as variables at the script's top; the rest is the same text
every time.
The script checks the account again as root: never one below uid 1000, never the account that runs sudo ($SUDO_USER).
A key goes into the person's ~/.ssh as that person (runuser, else su), so root never follows a link they made in
their own home. No password is made, typed or sent anywhere.

One line, no newline and no double backslash: it runs through `sh -c '...'` from your login shell, whatever it is."""

import re
import shlex

from .people import FIRST_UID, LAST_UID, key_line, person_name, user_name
from .people_shell import COMMON, PUT_KEY, helpers
from .text import lookup, t

# a script's exit codes besides 0 (done) and 1 (a command failed: its own error is on stderr)
EXISTS, NO_ACCOUNT, SYSTEM, YOURSELF, NO_GROUP, ALREADY = 3, 4, 5, 6, 7, 10
HOME_THERE, HOME_SHARED, MAIN_GROUP, BUSY, STILL_SUDO = 11, 12, 13, 16, 18
STILL_OPEN, NO_PASSWORD, HOME_PART = 14, 15, 17  # done, with something you should know (NOTES)
HALF, ENDED = 19, 23  # these too
KEY_LIMITS, NO_TOOL, HOME_OTHERS, OLD_SUDO, RUNNING, HOME_OPEN, BASE_OPEN = 20, 21, 22, 24, 25, 26, 27
REFUSALS = {EXISTS: "exists", NO_ACCOUNT: "noAccount", SYSTEM: "systemAccount", YOURSELF: "yourself",
            NO_GROUP: "noSudoGroup", HOME_THERE: "homeThere", HOME_SHARED: "homeShared", MAIN_GROUP: "mainGroup",
            BUSY: "busy", STILL_SUDO: "stillSudo", KEY_LIMITS: "keyLimits", RUNNING: "running",
            HOME_OPEN: "homeOpen", BASE_OPEN: "baseOpen"}
KEEP_HOME = {HOME_OTHERS, HOME_OPEN}  # the window offers to remove them and keep the folder
# refusals whose words hold what the script found: {name in the words: the script's variable}
FOUND = {NO_TOOL: ("noTool", {"tool": "tool"}), HOME_OTHERS: ("homeOthers", {"n": "count", "path": "path"}),
         OLD_SUDO: ("oldSudo", {"file": "rule"})}
# each change's words when it is done (backend.people.done.*)
DONE = {"add": "added", "addKey": "keyAdded", "sudoOn": "sudoOn", "sudoOff": "sudoOff", "lock": "locked",
        "unlock": "unlocked", "remove": "removed", "removeHome": "removedHome"}
# the words instead of DONE's, by the exit code and the change
NOTES = {(STILL_OPEN, "lock"): "lockedOpen", (STILL_OPEN, "sudoOff"): "sudoOffOpen",
         (NO_PASSWORD, "add"): "addedNoPassword", (NO_PASSWORD, "sudoOn"): "sudoOnNoPassword",
         (HOME_PART, "removeHome"): "removedHomePart", (HALF, "add"): "addedHalf",
         (STILL_SUDO, "add"): "addedOldSudo", (ENDED, "unlock"): "unlockedEnded"}


# every tool the script's checks need, before anything is changed
_TOOLS = "need awk cat chmod cut date flock getent grep head mkdir mv rm sed stat tail touch tr"
_NEED = [f'{_TOOLS} || fail 21 "$w_notool"',
         'alone_on; case $? in 0) ;; 2) fail 25 "$w_running";; *) fail 1 "$w_failed";; esac']
# an account that is there: a person's (uid 1000 to 59999), never the one running sudo
_HOME = "home=$(printf '%s\\n' \"$line\" | cut -d: -f6)"
_GID = "gid=$(printf '%s\\n' \"$line\" | cut -d: -f4)"
_ACCOUNT = [
    *_NEED,
    'line=$(getent passwd "$u") || fail 4 "$w_none"',
    "uid=$(printf '%s\\n' \"$line\" | cut -d: -f3)",
    f'if [ "$uid" -ge {FIRST_UID} ] 2>/dev/null && [ "$uid" -le {LAST_UID} ]; then :; else fail 5 "$w_system"; fi',
    'if [ "$u" = "${SUDO_USER:-}" ] || [ "$uid" = "${SUDO_UID:-}" ]; then fail 6 "$w_you"; fi',
]

_BODIES = {
    "add": [
        *_NEED,
        'if getent passwd "$u" >/dev/null 2>&1; then fail 3 "$w_exists"; fi',
        # the folder useradd makes (its HOME base, /home by default): never one that is there already
        'base=$(useradd -D 2>/dev/null | sed -n "s/^HOME=//p" | head -n 1)',
        'if [ -z "$base" ]; then base=/home; fi',
        'if ! rooted "$base"; then fail 27 "$w_baseopen"; fi',
        'if [ -e "$base/$u" ] || [ -L "$base/$u" ]; then fail 11 "$w_homethere"; fi',
        'group',
        'if [ "$sudo" = 1 ] && [ -z "$g" ]; then fail 7 "$w_nogroup"; fi',
        # sudoers can still name someone removed before: the new one would get their rights
        'oldsudo',
        'case $? in 0) fail 24 "$w_oldsudo";; 1) ;; *) fail 1 "$w_failed";; esac',
        'shell=/bin/sh',
        'if [ -x /bin/bash ]; then shell=/bin/bash; fi',
        'number || fail 1 "$w_failed"',
        'useradd -m -U -u "$new" -s "$shell" -c "$name" "$u"',
        'r=$?',
        'line=$(getent passwd "$u") || fail 1 "$w_failed"',
        # useradd can fail (no home folder, say) and leave the account
        'if [ "$r" -ne 0 ]; then case "$line" in "$u:"*":$new:$new:"*) keep 0 0; fail 19 "$w_half";; '
        '*) fail 3 "$w_exists";; esac; fi',
        # another group took the number in the same moment
        'case "$line" in "$u:"*":$new:$new:"*) ;; *) userdel -r "$u"; fail 1 "$w_failed";; esac',
        _HOME,
        # in a folder with the sticky bit someone can have put a link or a folder there first. That one isn't the new
        # account's, so the account goes again (without -r: the folder stays)
        'x=$(stat -c %u -- "$home")',
        'if [ -n "$x" ] && [ "$x" != "$new" ] && userdel "$u"; then '
        # where login.defs says USERGROUPS_ENAB no, userdel leaves the group useradd just made
        'case "$(getent group "$u")" in "$u:"*":$new:"*) groupdel "$u" || fail 1 "$w_failed";; esac; '
        'fail 11 "$w_homethere"; fi',
        # the account is there from here on; its home folder is closed before anything else can fail
        'r=0; if [ "$x" != "$new" ] || ! chmod 700 "$home"; then r=1; fi',
        'if ! keep 0 0 || [ "$r" -ne 0 ]; then fail 19 "$w_half"; fi',
        'if [ -n "$key" ]; then putkey; r=$?; if [ "$r" -ne 0 ] && [ "$r" -ne 10 ]; then fail 19 "$w_half"; fi; '
        'keep 1 0 || fail 19 "$w_half"; fi',
        'if [ "$sudo" = 1 ]; then usermod -aG "$g" "$u" || fail 19 "$w_half"; '
        'if nopassword; then fail 15 "$w_nopassword"; fi; '
        'elif may "may run the following" >/dev/null; then fail 18 "$w_oldrule"; fi',
        'say "$w_done"',
    ],
    "addKey": [
        *_ACCOUNT,
        _HOME,
        'putkey',
        'r=$?',
        'if [ "$r" -eq 20 ]; then fail 20 "$w_limits"; fi',
        'if [ "$r" -ne 0 ] && [ "$r" -ne 10 ]; then fail 1 "$w_failed"; fi',
        'l=$(was 3)',
        'keep 1 "${l:-0}" || fail 1 "$w_failed"',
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
        _GID,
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
        'close || fail 1 "$w_failed"',
        'if busy; then fail 14 "$w_open"; fi',
        'say "$w_done"',
    ],
    # an end date set since the lock (not the lock's own) stays as it is
    "unlock": [
        *_ACCOUNT,
        'ends || fail 1 "$w_failed"',
        'at="$d/locked/$u"',
        'if [ "$old" = 1 ]; then old=""; if [ -e "$at" ]; then old=$(cat "$at") || fail 1 "$w_failed"; fi; '
        'case "$old" in *[!0-9]*|0|1) old="";; esac; usermod --expiredate "$old" "$u" || fail 1 "$w_failed"; fi',
        'k=$(was 2)',
        'keep "${k:--}" 0 || fail 1 "$w_failed"',
        'rm -f "$at"',
        'if [ -n "$old" ] && [ "$old" -le $(($(date +%s) / 86400)) ]; then fail 23 "$w_ended"; fi',
        'say "$w_done"',
    ],
    # The account is closed first, as Lock does, so nobody signs in and no cron job starts between the checks and
    # userdel; it is opened again when the removal is refused.
    # The end of the connection (the app stops waiting, the Terminal tab is closed) changes nothing: HUP and PIPE are
    # ignored, and userdel writes to this script only. So a home folder that takes long is still removed. Ctrl+C stops
    # it while it looks, and no signal but KILL once userdel runs: it deletes the folder before the account.
    # Left open: someone else can still put a file in the folder between others and userdel
    "remove": [
        *_ACCOUNT,
        'if [ "$wipe" = 1 ]; then need find readlink || fail 21 "$w_notool"; fi',
        _HOME,
        'if [ "$wipe" = 1 ] && ! alone; then fail 12 "$w_shared"; fi',
        'if [ "$wipe" = 1 ] && ! rooted "${home%/*}"; then fail 26 "$w_homeopen"; fi',
        # both numbers are never given to anyone again
        _GID,
        'if ! mkdir -p "$d/gone" || ! touch "$d/gone/$uid" "$d/gone/$gid"; then fail 1 "$w_failed"; fi',
        "trap '' HUP PIPE INT TERM",
        'close || fail 1 "$w_failed"',
        "trap 'reopen; exit 1' INT TERM",
        'if busy; then reopen || fail 1 "$w_failed"; fail 16 "$w_busy"; fi',
        # alone again: until busy they could swap it themselves, in a folder with the sticky bit
        'if [ "$wipe" = 1 ]; then r=2; if ( alone ); then others; r=$?; fi; '
        'if [ "$r" -ne 1 ]; then reopen || fail 1 "$w_failed"; '
        'if [ "$r" -eq 0 ]; then fail 22 "$w_others"; fi; fail 1 "$w_failed"; fi; fi',
        "trap '' INT TERM",
        # userdel keeps the lock: when only this script is killed, nothing else changes them until userdel has ended
        'if [ "$wipe" = 1 ]; then x=$(userdel -r "$u" 2>&1); else x=$(userdel "$u" 2>&1); fi',
        'r=$?',
        'if [ -n "$x" ]; then say "$x" >&2; fi',
        # userdel -r can fail after the account is gone already; 8: a program of theirs runs after all
        'if [ "$r" -ne 0 ] && getent passwd "$u" >/dev/null; then reopen || fail 1 "$w_failed"; '
        'if [ "$r" -eq 8 ]; then fail 16 "$w_busy"; fi; fail 1 "$w_failed"; fi',
        'keep - 0',
        'rm -f "$at"',
        'if [ "$r" -ne 0 ] && [ -e "$home" ] && [ "$wipe" = 1 ]; then fail 17 "$w_part"; fi',
        'say "$w_done"',
    ],
}
_FOUND_WORDS = {"w_notool": NO_TOOL, "w_others": HOME_OTHERS, "w_oldsudo": OLD_SUDO}


def _pieces(code: int, user: str) -> list[str]:
    """The words of a FOUND refusal, cut at what the script fills in: [text, name, text, name, ..., text]."""
    text = lookup(f"backend.people.{FOUND[code][0]}").replace("{user}", user)
    return re.split(r"\{(\w+)\}", text)


def found(code: int, user: str, output: str) -> dict[str, str] | None:
    """What the script said it found, by its name in the words; None when that line isn't in output."""
    pattern = "".join(re.escape(x) if i % 2 == 0 else f"(?P<{x}>.+)" for i, x in enumerate(_pieces(code, user)))
    for line in reversed(output.splitlines()):
        said = re.fullmatch(pattern, line.strip())
        if said:
            return said.groupdict()
    return None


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
            "w_running": t("backend.people.running", user=user), "w_homeopen": t("backend.people.homeOpen", user=user),
            "w_baseopen": t("backend.people.baseOpen", user=user),
            "w_half": t("backend.people.terminalHalf", user=user), "w_oldrule": note(STILL_SUDO),
            "w_ended": note(ENDED), "w_limits": t("backend.people.keyLimits", user=user),
            "w_busy": t("backend.people.busy", user=user),
            "w_still": t("backend.people.stillSudo", user=user)}


def _script(action: str, values: dict[str, str], body: str) -> str:
    """The fixed text of body, with values (checked by the caller) set at its top, each shlex-quoted."""
    lines = _BODIES[body]
    for name, code in _FOUND_WORDS.items():  # these words in pieces, around the script's own variables
        parts = _pieces(code, values["u"])
        values = {**values, **{f"{name}{i}": x for i, x in enumerate(parts) if i % 2 == 0}}
        whole = "".join(f"${{{name}{i}}}" if i % 2 == 0 else f"${{{FOUND[code][1][x]}}}" for i, x in enumerate(parts))
        lines = [line.replace(f'"${name}"', f'"{whole}"') for line in lines]
    said = " ".join(lines)
    values = {k: v for k, v in values.items() if not k.startswith("w_") or f"${{{k}}}" in said}
    words = {k: v for k, v in _words(action, values["u"]).items() if f'"${k}"' in said}  # only the ones it says
    values = {**values, **words, **({"put": PUT_KEY} if "putkey" in said else {})}
    top = [f"{k}={shlex.quote(str(v))}" for k, v in values.items()]
    script = "; ".join([*top, *COMMON, *helpers(lines), *lines])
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
