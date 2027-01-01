"""The parts of the scripts that change people (core/people_scripts.py): the shell functions they call, and the one that
puts a key in as the person. Each is one line of plain sh, with no double backslash.

A check that can't be made (a tool is missing, a command fails) never counts as passed: the script stops before it
changes anything."""

import re

from .people import FIRST_UID, LAST_UID, STATE_DIR

SUDOERS = "/etc/sudoers"  # and the files in /etc/sudoers.d that sudo reads (no "." or "~" in their names)

# As the person (runuser, else su): their ~/.ssh/authorized_keys gets the key, unless a line there has it: exit 10, or
# 20 when that line sets limits (command=, restrict, ...). sshd goes by the first line with the key, so another line
# after one with limits would change nothing.
PUT_KEY = "; ".join([
    'umask 077',
    's="$HPCHUB_HOME/.ssh"',
    'k="$s/authorized_keys"',
    'mkdir -p "$s" && chmod 700 "$s" || exit 1',
    'if [ ! -e "$k" ]; then touch "$k"; fi',
    # a pipe or a device there would never end
    'if [ ! -f "$k" ]; then echo "$k is not a file" >&2; exit 1; fi',
    'chmod 600 "$k" || exit 1',
    # a line commented out is no key
    "awk 'BEGIN {split(ENVIRON[\"HPCHUB_BODY\"], b, \" \")} /^[ \t]*#/ {next} {sub(/\r$/, \"\"); "
    "for (i = 1; i < NF; i++) if ($i == b[1] && $(i + 1) == b[2]) {r = i == 1 ? 10 : 20; exit}} "
    "END {exit r ? r : 3}' \"$k\"",
    'r=$?',
    'if [ "$r" -eq 20 ]; then echo "$k has this key already, with limits" >&2; fi',
    'if [ "$r" -ne 3 ]; then exit "$r"; fi',
    'if [ -s "$k" ] && [ -n "$(tail -c 1 "$k")" ]; then echo >> "$k"; fi',
    "printf '%s\\n' \"$HPCHUB_KEY\" >> \"$k\"",
])

COMMON = [
    'umask 022',
    'PATH="$PATH:/usr/sbin:/sbin"',  # useradd and usermod, where sudo's PATH lacks them
]

# What the scripts call, each in a script only when it calls it (by the name on the left), in this order.
HELPERS = [
    ("$d", f"d={STATE_DIR}"),
    ("$f", 'f="$d/people.tsv"'),
    ("say", "say() { printf '%s\\n' \"$1\"; }"),
    ("fail", 'fail() { say "$2"; exit "$1"; }'),
    # every tool of the list there, else $tool is the one that is missing: a check that can't run is no check
    ("need", 'need() { for tool; do command -v "$tool" >/dev/null 2>&1 || return 1; done; }'),
    # HPC Hub's line for $u: key ($1) and locked ($2); "- 0" (nothing known) leaves no line. Written to a file of
    # this run's own first, then moved over people.tsv
    ("write", 'write() { n="$f.new.$$"; if [ -e "$f" ] && [ ! -f "$f" ]; then '
              'echo "$f is not a file" >&2; return 1; fi; '
              "if touch \"$f\" && awk -F'\\t' -v u=\"$u\" '$1 == u {next} {print}' \"$f\" > \"$n\" && "
              "{ if [ \"$1\" = - ] && [ \"$2\" = 0 ]; then :; else "
              "printf '%s\\t%s\\t%s\\n' \"$u\" \"$1\" \"$2\"; fi; } "
              '>> "$n" && chmod 644 "$n" && mv -f "$n" "$f"; then return 0; fi; rm -f "$n"; return 1; }'),
    # write, one run at a time
    ("keep", 'keep() { ( flock 9 && write "$@" ) 9>"$d/locks/.list"; }'),
    # one change of $u at a time: the lock is held on descriptor 8 until this script ends, however it ends, so what only
    # looks or runs as them closes 8 for itself. userdel keeps it until it has ended too. In a folder of root's own:
    # anyone who can open a file can lock it. Names that differ only in case can be one account (SSSD): one lock. 2:
    # another holds it
    ("alone_on", 'alone_on() { mkdir -p "$d/locks" && chmod 755 "$d" && chmod 700 "$d/locks" || return 1; '
                 'exec 8>"$d/locks/$(printf %s "$u" | LC_ALL=C tr "[:upper:]" "[:lower:]")"; '
                 'flock -n 8 || return 2; }'),
    # what HPC Hub's line for $u says in column $1, "" when there is none
    ("was", "was() { awk -F'\\t' -v u=\"$u\" -v n=\"$1\" '$1 == u {print $n}' \"$f\" 2>/dev/null | tail -n 1; }"),
    # whether a sudoers file sudo reads has an active "%$1 ..." line (not one commented out)
    ("grants", f'grants() {{ for s in {SUDOERS} {SUDOERS}.d/*; do case "${{s##*/}}" in *.*|*~) continue;; esac; '
               'if grep -qsE "^[[:space:]]*%$1[[:space:]]" "$s"; then return 0; fi; done; return 1; }'),
    # the group sudo is given with ($g): the first of sudo, wheel, admin that is there and that sudoers grants
    ("group", 'group() { g=""; for x in sudo wheel admin; do '
              'if getent group "$x" >/dev/null 2>&1 && grants "$x"; then g=$x; break; fi; done; }'),
    # whether a program of theirs runs (a sign-in that is open is one too): it keeps the groups it started with
    # One under their sub-numbers (/etc/subuid, a container's; not ones a directory service gives) counts. True too
    # when /proc shows nothing at all
    ("busy", 'busy() { all=$(stat -c %u /proc/[0-9]* 2>/dev/null); [ -n "$all" ] || return 0; '
             'x=/etc/subuid; if [ ! -e "$x" ]; then x=/dev/null; fi; '
             "printf '%s\\n' \"$all\" | awk -F: -v u=\"$u\" -v id=\"$uid\" "
             "'t == 1 {if ($1 == u || $1 == id) {a[++n] = $2 + 0; b[n] = $2 + $3}; next} $1 == id {f = 1} "
             "{for (i = 1; i <= n; i++) if ($1 + 0 >= a[i] && $1 + 0 < b[i]) f = 1} "
             "END {exit f ? 0 : 3}' t=1 \"$x\" t=2 -; [ $? -ne 3 ]; }"),
    # the account's end date ($old): days since 1970, "" for none, 1 once locked
    ("ends", 'ends() { old=$(getent shadow "$u"); if [ -z "$old" ]; then '
             'echo "the end date of $u can not be read" >&2; return 1; fi; '
             "old=$(printf '%s\\n' \"$old\" | cut -d: -f8); }"),
    # what close wrote down, taken back
    ("forget", 'forget() { if [ -n "$made" ]; then keep "$k" 0 && rm -f "$at"; fi; }'),
    # the account closed (Lock, and Remove while it works). Written down first: locked/USER holds the end date the
    # account had, for Unlock, and is as old as the lock; people.tsv says locked. So a run that is cut off shows as
    # Locked in the list, with an Unlock that gives the date back. $made: it wasn't locked before
    ("close", 'close() { ends || return 1; at="$d/locked/$u"; made=""; k=$(was 2); k=${k:--}; '
              'if [ "$old" != 1 ] || [ ! -e "$at" ]; then made=1; x=$old; if [ "$x" = 1 ]; then x=""; fi; '
              "if ! mkdir -p \"$d/locked\" || ! ( umask 077; printf '%s\\n' \"$x\" > \"$at\" ); then return 1; fi; fi; "
              'if ! keep "$k" 1; then if [ -n "$made" ]; then rm -f "$at"; fi; return 1; fi; '
              'if ! usermod --expiredate 1 "$u"; then forget; return 1; fi; }'),
    # as it was before close; when the end date can't be put back it still shows as Locked, which it is
    ("reopen", 'reopen() { usermod --expiredate "$old" "$u" && forget; }'),
    # what sudo itself says $u may do; "" where they may do nothing
    ("may", 'may() { LC_ALL=C sudo -n -l -U "$u" 2>/dev/null | grep "$1"; }'),
    # whether sudo asks $u for a password they don't have: an account made for a key only has none
    ("nopassword", 'nopassword() { case "$(getent shadow "$u" 2>/dev/null | cut -d: -f2)" in !*|"*"*) ;; *) return 1;; '
                   'esac; if may NOPASSWD >/dev/null; then return 1; fi; }'),
    # the first sudoers file ($rule) with rights for $u or for a group of that name: 0 there is one, 1 none, 2 it
    # can't be told. Before the "=" of a line are the people it is for, after it in a User_Alias
    ("oldsudo", f'oldsudo() {{ for rule in {SUDOERS} {SUDOERS}.d/*; do '
                'case "${rule##*/}" in *.*|*~) continue;; esac; '
                'if [ ! -f "$rule" ]; then continue; fi; '
                "W=\"$u\" awk '/^[ \t]*(#|@|Defaults|Host_Alias|Runas_Alias|Cmnd_Alias|Cmd_Alias)/ {next} "
                '{if (!sub(/^[ \t]*User_Alias/, "")) sub(/=.*/, ""); n = split($0, w, /[ \t,=:!"]+/); '
                'for (i = 1; i <= n; i++) if (w[i] == ENVIRON["W"] || w[i] == "%" ENVIRON["W"]) '
                '{f = 1; exit}} '
                "END {exit f ? 0 : 3}' \"$rule\"; case $? in 0) return 0;; 3) ;; *) return 2;; esac; "
                "done; return 1; }"),
    # whether number $1 is free as a user's and as a group's, and never was a removed person's as either (files with
    # it can still be there, and the next one with it would own them): 0 free, 1 not, 2 it can't be told
    ("free", 'free() { for x in passwd group; do getent "$x" "$1" >/dev/null 2>&1; '
             'case $? in 0) return 1;; 2) ;; *) return 2;; esac; done; '
             'if [ -e "$d/gone/$1" ]; then return 1; fi; '
             'case " $seen " in *" $1 "*) return 1;; esac; return 0; }'),
    ("pick", 'pick() { while [ "$new" -le "$high" ]; do free "$new"; '
             'case $? in 0) return 0;; 1) ;; *) return 2;; esac; new=$((new + 1)); done; return 1; }'),
    # the number of a new account and of its group ($new): the next one up, as useradd takes, else the first free from
    # the start, within the system's limits for both. $seen: the numbers on the folders where homes are, and those
    # sudoers names (#1005). Fails when a part of it can't be told
    ("number", 'number() { seen=""; for x in "$base"/*; do if [ -e "$x" ]; then '
               "seen=\"$seen $(stat -L -c '%u %g' -- \"$x\")\" || return 1; fi; done; "
               f"seen=\"$seen $(cat {SUDOERS} {SUDOERS}.d/* 2>/dev/null | tr -c '0-9' ' ')\" || return 1; "
               'x=/etc/login.defs; if [ ! -r "$x" ]; then x=/dev/null; fi; '
               f"x=$(awk -v l={FIRST_UID} -v h={LAST_UID} '$1 ~ /^[UG]ID_MIN$/ && $2 + 0 > l {{l = $2 + 0}} "
               "$1 ~ /^[UG]ID_MAX$/ && $2 + 0 > 0 && $2 + 0 < h {h = $2 + 0} END {print l, h}' \"$x\") || return 1; "
               'low=${x% *}; high=${x#* }; all=$(getent passwd) && [ -n "$all" ] || return 1; '
               "new=$(printf '%s\\n' \"$all\" | awk -F: -v m=\"$low\" -v h=\"$high\" "
               "'$3 + 0 >= m && $3 + 0 <= h {m = $3 + 1} END {print m}') || return 1; "
               'for x in "$low" "$high" "$new"; do case "$x" in ""|*[!0-9]*) return 1;; esac; done; '
               'pick; x=$?; if [ "$x" -eq 1 ]; then new=$low; pick; x=$?; fi; '
               '[ "$x" -eq 0 ] && [ "$new" -ge "$low" ] && [ "$new" -le "$high" ]; }'),
    # whether only root can put something else in the place of folder $1: it (or the first one above that is there) and
    # all above it are root's, and others can't write there, or only with the sticky bit; a link on the way is root's
    # and leads to such a folder. Asked before root changes or deletes a home folder by its path
    ("rooted", 'rooted() { ( x=$1; case "$x" in /*) ;; *) exit 1;; esac; '
               'until [ -e "$x" ]; do if [ -L "$x" ]; then exit 1; fi; x=${x%/*}; x=${x:-/}; done; '
               'while :; do case "$(stat -c \'%u %A\' -- "$x")" in '
               '"0 d"????-??-?|"0 d"????????[tT]) ;; '
               '"0 l"*) y=$(readlink -- "$x"); case "$y" in /*) ;; *) y="${x%/*}/$y";; esac; rooted "$y" || exit 1;; '
               '*) exit 1;; esac; if [ "$x" = / ]; then exit 0; fi; x=${x%/*}; x=${x:-/}; done ); }'),
    # whether $home is theirs alone, so userdel -r may delete it: a folder (not a link) $uid owns, two levels down
    # at least; no other account's home is it or inside it, whatever path that one is written with; and no other disk
    # is mounted inside it. What can't be told counts as no
    ("alone", 'alone() { case "$home" in /*/?*) ;; *) return 1;; esac; '
              'case "$home" in *//*|*/./*|*/../*|*/.|*/..|*/|*[[:space:]]*) return 1;; esac; '
              'if [ -L "$home" ] || [ ! -d "$home" ]; then return 1; fi; '
              'if [ "$(stat -c %u -- "$home" 2>/dev/null)" != "$uid" ]; then return 1; fi; '
              'real=$(readlink -f -- "$home") && [ -n "$real" ] || return 1; '
              "H=\"$real/\" awk 'index($5, ENVIRON[\"H\"]) == 1 {o = 1} END {exit o ? 1 : 3}' /proc/self/mountinfo; "
              'if [ $? -ne 3 ]; then return 1; fi; '
              'at=$(stat -L -c %d:%i -- "$home") && all=$(getent passwd) && [ -n "$all" ] || return 1; '
              "printf '%s\\n' \"$all\" | cut -d: -f1,6 | { while IFS=: read -r who h; do "
              'if [ "$who" = "$u" ]; then continue; fi; '
              'if [ -e "$h" ] && [ "$(stat -L -c %d:%i -- "$h")" = "$at" ]; then exit 1; fi; '
              'case "$(readlink -f -- "$h")/" in "$real"/*) exit 1;; esac; done; exit 0; }; }'),
    # files in $home that belong to another number: $count of them, and one's $path (plain characters only: a name can
    # hold a terminal's codes). 0 there are, 1 none, 2 it can't be told
    ("others", "others() { x=$(exec 8>&-; { find \"$home\" ! -uid \"$uid\" -print0 && printf 'ok\\0'; } | "
               "LC_ALL=C tr '\\n\\0' '?\\n' | LC_ALL=C awk 'NR == 1 {a = $0} {z = $0} "
               'END {if (z != "ok") exit 1; print NR - 1 " " a}\') || return 2; '
               'count=${x%% *}; if [ "$count" = 0 ]; then return 1; fi; '
               "path=$(printf '%s' \"${x#* }\" | LC_ALL=C tr -c '[:print:]' '?' | cut -c1-200); }"),
    # the key into their ~/.ssh as them (PUT_KEY): runuser, else su. For 20 seconds at most where timeout can do
    # that: they can put a pipe in the file's place, and reading that never ends
    ("putkey", 'putkey() { if timeout -k 5 5 true 2>/dev/null; then set -- timeout -k 5 20; else set --; fi; '
               'if command -v runuser >/dev/null 2>&1; then '
               'HPCHUB_HOME="$home" HPCHUB_KEY="$key" HPCHUB_BODY="$body" "$@" runuser -u "$u" -- sh -c "$put" 8>&-; '
               'else HPCHUB_HOME="$home" HPCHUB_KEY="$key" HPCHUB_BODY="$body" "$@" su -s /bin/sh -c "$put" "$u" 8>&-; '
               'fi; '
               'set -- $?; if [ "$1" -eq 124 ] || [ "$1" -eq 137 ]; then '
               'echo "no answer from their authorized_keys file" >&2; fi; '
               'return "$1"; }'),
]


def helpers(body: list[str]) -> list[str]:
    """The helpers body calls (a command's first word), and the ones those call."""
    text, used = "; ".join(body), set()
    for i in range(len(HELPERS) - 1, -1, -1):
        name, helper = HELPERS[i]
        if name[0] == "$":
            called = f'"{name}' in text
        else:
            called = re.search(rf"(?:^|[;&|{{()!]|\b(?:if|then|do|else|while|until))\s*{name}\b", text)
        if called:
            used.add(i)
            text += " " + helper
    return [helper for i, (_, helper) in enumerate(HELPERS) if i in used]
