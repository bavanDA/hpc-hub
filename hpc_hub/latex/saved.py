"""Saved versions are commits on refs/hpc-hub/saved/<branch>, made with a temporary index so your
index and files are never touched, and never part of a normal push."""

import hashlib
import posixpath
import shlex
import threading
import time
import traceback
from collections.abc import Callable

from ..core import applog
from ..core.ssh import SshMaster
from ..core.text import t
from . import built, github
from .git import BUILD_FILES, NO_HOOKS, GitError, names
from .git_shell import feed, g, marks, rev, run

GAP = 300  # seconds between two automatic versions
KEEP_DAYS = 30
BIG = "10M"  # new files bigger than this stay out of a version (data, not writing)
SETTINGS = ("off", "cluster", "backup")
SKIP = " ".join(shlex.quote(f":(top,exclude)*.{e}") for e in BUILD_FILES)
IDENTITY = ('n=$(git config user.name || id -un); e=$(git config user.email || echo "$(id -un)@$(hostname)"); '
            'export GIT_AUTHOR_NAME="$n" GIT_AUTHOR_EMAIL="$e" GIT_COMMITTER_NAME="$n" GIT_COMMITTER_EMAIL="$e"')

# Your branch in $b, also while a push or Get the latest puts its commits on top of the latest (git is on none then)
BRANCH = ('b=$(git branch --show-current); [ -n "$b" ] || b=$(d=$(git rev-parse --absolute-git-dir); '
          "sed -n 's#^refs/heads/##p' \"$d/rebase-merge/head-name\" \"$d/rebase-apply/head-name\" 2>/dev/null); ")

# Before a version of $b is kept: git can't have the ref of "main" next to that of "main/two". Such a branch and yours
# can't both be there either, so its versions go on under your branch's name.
ROOM = r"""room() {
  up=refs/hpc-hub/saved/$b; under=$(git for-each-ref --format='%(refname)' "$up/")
  case $under in *$'\n'*) under= ;; esac
  while case $up in refs/hpc-hub/saved/*/*) ;; *) false ;; esac; do
    up=${up%/*}
    if git rev-parse -q --verify "$up" > /dev/null; then under=$up; fi
  done
  [ -n "$under" ] || return 0
  was=$(git rev-parse "$under") && git update-ref refs/hpc-hub/moving "$was" && git update-ref -d "$under" "$was" &&
    git update-ref -m "Branch renamed" "refs/hpc-hub/saved/$b" "$was" && git update-ref -d refs/hpc-hub/moving
}
[ -z "$b" ] || room
"""

# A version is saved after every save and compile. By itself: no hook or file monitor, no git in a submodule, and only
# when every filter there is Git LFS' own.

# Shell, in the repository: true when each filter set is as Git LFS sets it, word for word, and LFS has no extension.
# Settings are listed with NUL and newline swapped, so that a value can't pass for a name or for a line of its own
ONLY_LFS = ("{ hb_s=$(printf '\\001'); "
            "! git config -l -z 2>/dev/null | LC_ALL=C tr '\\n\\000' '\\001\\n' | "
            'LC_ALL=C grep -aE "^(filter[.].*[.](clean|smudge|process)|lfs[.]extension[.].*)($hb_s|\\$)" | '
            'LC_ALL=C grep -aqvE "^filter[.][^$hb_s]*[.](clean$hb_s(git-lfs clean -- %f)?|'
            'smudge$hb_s(git-lfs smudge (--skip )?-- %f)?|process$hb_s(git-lfs filter-process( --skip)?)?)\\$"; }')
# Shell, in the repository: turns off the hooks that settings name (git 2.54 and later); NO_HOOKS has those in a folder
NAMED_HOOKS_OFF = ("hb_n=${GIT_CONFIG_COUNT:-0}; hb_i=$IFS; set -f; IFS='\n'; "
                   "for hb_k in $(git config --name-only --get-regexp '^hook\\..*\\.(command|event)$' 2>/dev/null); do "
                   'export "GIT_CONFIG_KEY_$hb_n=${hb_k%.*}.enabled" "GIT_CONFIG_VALUE_$hb_n=false" '
                   'GIT_CONFIG_COUNT=$((hb_n + 1)); hb_n=$((hb_n + 1)); done; set +f; IFS=$hb_i; ')
# Shell, with HEAD in the index: the submodules' folders as pathspecs in "$@", to leave them as they are in HEAD
NO_SUBMODULES = ("hb_s=$(printf '\\001'); hb_l=$(git ls-files -s -z | LC_ALL=C tr '\\n\\000' '\\001\\n' | "
                 "LC_ALL=C grep -a '^160000 ' | cut -f 2-); "
                 'case "$hb_l" in *"$hb_s"*) echo "a submodule with a line end in its name" >&2; exit 1 ;; esac; '
                 "hb_i=$IFS; set -f; IFS='\n'; "
                 'for hb_k in $hb_l; do set -- "$@" ":(exclude,literal)$hb_k"; done; set +f; IFS=$hb_i; ')


# Files git ignored when HPC Hub last wrote a .gitignore (<git dir>/hpc-hub/hidden, files_now.py). Yours has the line,
# the one that came in or an older version may not: such a file would look new, and be in the next version, which can be
# pushed. Shell: of the names on stdin, one a line as built.py has them, those in the list $hb_hidden or in a folder of
# it (that one ends with /).
HIDDEN = ("{ { " + built.LINES + "; } < \"$hb_hidden\" | LC_ALL=C sed 's/^/h/'; LC_ALL=C sed 's/^/n/'; } | "
          "LC_ALL=C awk " + shlex.quote(
              '{ k = substr($0, 1, 1); f = substr($0, 2) } k == "h" { h[f] = 1; next } '
              "f in h { print f; next } { g = f; while (match(g, /\\/[^\\/]*$/)) { g = substr(g, 1, RSTART - 1); "
              'if ((g "/") in h) { print f; next } } }'))
# While a sync runs (sync/record.py): the commit you were on, and what it put aside, whose message names the copy with
# your ignored files
SYNC_ORIG, SYNC_ASIDE = "refs/worktree/hpc-hub/sync/orig", "refs/worktree/hpc-hub/sync/aside"
# Shell functions. A step that can change .gitignore first keeps the ones there are in <git dir>/hpc-hub/rules/<id>
# (files_now.py, hide), until it is over. Of the names in the file $1 (each ./name and a NUL), one a line as built.py
# has them: hb_before, those that git ignored by any of these; hb_now, those it ignores now. They fail when git can't
# say, or can't read a list of rules (it only warns then; a .gitignore that is a link it never reads, so that one names
# nothing). -v -n: git before 2.26 prints a name that a ! rule takes back too. (macOS's own awk ends an expression at
# a / in brackets.)
IGNORED = r"""hb_ask() {
  LC_ALL=C git check-ignore -v -n --no-index -z --stdin < "$1" > "$1.said" 2> "$1.no"
  [ $? -le 1 ] &&
    [ -z "$(grep "unable to access" "$1.no" | grep -v ": Too many levels of symbolic links\$")" ] &&
    LINES < "$1.said" |
    LC_ALL=C awk 'NR % 4 == 3 { r = $0 } NR % 4 == 0 && r != "" && r !~ /^!/ { print substr($0, 3) }'
}
hb_before() {
  for hb_r in "$gd"/hpc-hub/rules/*/; do
    [ ! -d "$hb_r" ] || (cd "$hb_r" && export GIT_DIR="$gd" GIT_WORK_TREE="$hb_r" && hb_ask "$1") ||
      [ ! -d "$hb_r" ] || return 1
  done
}
hb_now() { (unset GIT_INDEX_FILE; cd "$(git rev-parse --show-toplevel)" && hb_ask "$1"); }
""".replace("LINES <", f"{{ {built.LINES}; }} <")
# Shell, in the repository with its files now in the index ($head: its last commit): take out what no version may hold.
# One rule: a file is in it only when it was in git as the step or the sync began, or when git ignores it by none of
# the rules since: those kept before the step, those now (asked after them: the step may end meanwhile), and the list
# of names. A file you took out of git (the last commit has it still, but what you write in it since is yours) counts
# as not in git, and what a sync has in its copy stays out always. $bad is there when a list could not be made: then
# there is no version, as it could hold such a file.
LEAVE_HIDDEN = r"""bad="$GIT_INDEX_FILE.bad"; hb_l="$GIT_INDEX_FILE.names"; hb_hidden="$gd/hpc-hub/hidden"
IGNOREDhb_sorted() { "$@" > "$hb_l.z" && LINES < "$hb_l.z" | LC_ALL=C sort -u; }
hb_diff() { git diff-index --cached --name-only --no-renames -z "$@"; }
hb_real() { (unset GIT_INDEX_FILE; hb_diff "$@"); }
hb_head=${head:-EMPTY}; hb_start=$(git rev-parse -q --verify ORIG) || hb_start=$hb_head
( set -o pipefail  # a tool that fails must not pass for an empty list
  hb_sorted hb_diff --diff-filter=d "$hb_head" > "$hb_l.changed" &&
  hb_sorted hb_diff --diff-filter=A "$hb_start" > "$hb_l.new" &&
  hb_sorted hb_real --diff-filter=D "$hb_head" >> "$hb_l.new" &&
  LC_ALL=C sort -u "$hb_l.new" | LC_ALL=C comm -12 - "$hb_l.changed" > "$hb_l.asked" &&
  LC_ALL=C sed 's#^#./#' "$hb_l.asked" | UNLINES > "$hb_l.rel" &&
  { [ ! -s "$hb_l.rel" ] || { hb_before "$hb_l.rel" && hb_now "$hb_l.rel"; }; } > "$hb_l.out" &&
  { [ ! -s "$hb_hidden" ] || HIDDEN < "$hb_l.asked" >> "$hb_l.out"; } &&
  { hb_a=$(git rev-parse -q --verify ASIDE) || hb_a=
    hb_own=; [ -z "$hb_a" ] || hb_own=$(git log -1 --format=%b "$hb_a" | OWN)
    [ -z "$hb_own" ] || {
      hb_sorted cat "$(git rev-parse --git-common-dir)/hpc-hub/own/$hb_own/priv" > "$hb_l.own" &&
      LC_ALL=C comm -12 "$hb_l.own" "$hb_l.changed" >> "$hb_l.out"; }; } &&
  cat "$hb_l.out" | UNLINES | git -C "$(git rev-parse --show-toplevel)" update-index -z --force-remove --stdin
) || : > "$bad"
rm -f "$hb_l".*
"""
# The copy that a version's message names, from its body: a line of its own at the start or after an empty one, as a
# file can have such a name too and be in the list of files
OWN = (r"sed -n -e '1s/^own: \([0-9a-f]\{16\}\)$/\1/p' -e '/^$/{' -e n -e 's/^own: \([0-9a-f]\{16\}\)$/\1/p' -e '}' "
       "| tail -n 1")
for _word, _sh in (("IGNORED", IGNORED), ("UNLINES", built.UNLINES), ("HIDDEN <", f"{{ {HIDDEN}; }} <"),
                   ("EMPTY", "4b825dc642cb6eb9a060e54bf8d69288fbee4904"), ("ORIG", SYNC_ORIG), ("ASIDE", SYNC_ASIDE),
                   (" LINES ", f" {{ {built.LINES}; }} "), ("| OWN", "| " + OWN)):
    LEAVE_HIDDEN = LEAVE_HIDDEN.replace(_word, _sh)


def start_script(folder: str) -> str:
    """Shell that cds to the project; git starts no hook from then on."""
    return f"cd {shlex.quote(folder)} && export {NO_HOOKS} && {{ {NAMED_HOOKS_OFF}}}"


def tree_script(folder: str, new_files: bool = True, made: bool = True, submodules: bool = True) -> str:
    """Shell that cds to the project and leaves the tree of its files now in $tree (and HEAD in $head). Without
    new_files only changes to files git has are in it; without made, not the new files builds made (built.py)
    nor those git ignored (HIDDEN);
    without submodules those stay as in HEAD, and git doesn't look into them."""
    leave_out = "" if made else f"hb_ok=1; (set -o pipefail; {built.leave_out()}) || hb_ok=; {LEAVE_HIDDEN}"
    check = "" if made else '[ -n "$hb_ok" ] && [ ! -e "$bad" ] || tree=; rm -f "$bad"; '
    return (f"{start_script(folder)} && gd=$(git rev-parse --absolute-git-dir) && "
            'export GIT_INDEX_FILE="$gd/hpc-hub-index.$$" && rm -f "$GIT_INDEX_FILE" && big="$gd/hpc-hub-big.$$" && '
            'head=$(git rev-parse -q --verify HEAD); { [ -z "$head" ] || git read-tree HEAD; } && '
            f"set -- && {{ {'' if submodules else NO_SUBMODULES}true; }} && "
            # ./ before each name (in sh: BSD sed has no -z), so a name that starts with - is a file to find
            f"git ls-files -z -o --exclude-standard -- . {SKIP} | xargs -0 -r sh -c "
            f"'for f; do set -- \"$@\" \"./$f\"; shift; done; find \"$@\" -maxdepth 0 -type f -size +{BIG} -print0' sh"
            f" > \"$big\"; "
            f"git add {'-A' if new_files else '-u'} -- . {SKIP} \"$@\" && "
            f"xargs -0 -r git rm -q --cached --ignore-unmatch -- < \"$big\"; {leave_out}"
            f"tree=$(git write-tree); {check}"
            'rm -f "$GIT_INDEX_FILE" "$big"; unset GIT_INDEX_FILE; [ -n "$tree" ]')


def snapshot(ssh: SshMaster, folder: str, message: str, new_files: bool = True) -> dict:
    """A commit of the files now (parent: HEAD), on no ref. {commit, tree, head}."""
    script = (f"{tree_script(folder, new_files)} && {IDENTITY} && "
              'c=$(git commit-tree "$tree" ${head:+-p "$head"} -m ' + shlex.quote(message) + ') && '
              'echo "$c $tree $head"')
    out = run(ssh, script).split()
    return {"commit": out[0], "tree": out[1], "head": out[2] if len(out) > 2 else ""}


def _branch(ssh: SshMaster, folder: str) -> str:
    return run(ssh, f"cd {shlex.quote(folder)} && {BRANCH}printf %s \"$b\"").strip()


def _ref(branch: str) -> str:
    return f"refs/hpc-hub/saved/{rev(branch) if branch else 'detached'}"


def save(ssh: SshMaster, folder: str, kind: str = "Saved", force: bool = False) -> dict:
    """Keep a version now, unless the setting is off, the last one is under 5 minutes old, git has a filter other than
    Git LFS' (force, for one you asked for, skips these two), or nothing changed. {saved: hash or "", why:
    off|filter|soon|same|clean|""}. With another filter the files aren't stored without it instead: what git-crypt
    keeps secret would be readable there."""
    now = int(time.time())
    script = (f"{start_script(folder)} && "
              'setting=$(git config hpc-hub.saved || echo cluster); '
              'if [ "$setting" = off ]; then echo off; exit 0; fi; '
              + ("" if force else f"{ONLY_LFS} || {{ echo filter; exit 0; }}; ") +
              f"{tree_script(folder, made=False, submodules=False)} && " + BRANCH + ROOM +
              'ref="refs/hpc-hub/saved/${b:-detached}"; '
              'last=$(git rev-parse -q --verify "$ref"); '
              f'if [ -n "$last" ] && [ {int(not force)} = 1 ] && '
              f'[ $(( {now} - $(git log -1 --format=%ct "$last") )) -lt {GAP} ]; then echo soon; exit 0; fi; '
              'if [ -n "$last" ] && [ "$(git rev-parse "$last^{tree}")" = "$tree" ]; '
              'then echo same "$last"; exit 0; fi; '
              'base=$(git rev-parse -q --verify "$last^2" || git rev-parse -q --verify "$last^1"); '
              'if [ -z "$last" ] || [ "$base" != "$head" ]; '
              f'then if [ -n "$head" ] && [ "$(git rev-parse "$head^{{tree}}")" = "$tree" ] && [ {int(force)} = 0 ]; '
              'then echo clean; exit 0; fi; fi; '
              f"{IDENTITY}; "
              # one name a line, as git prints them (quoted when they hold a newline, a quote or a backslash)
              'files=$(printf "files:\\n"; git -c core.quotePath=false diff --name-only "${last:-${head:-' +
              "4b825dc642cb6eb9a060e54bf8d69288fbee4904" + '}}" "$tree" | head -n 20); '
              'c=$(git commit-tree "$tree" ${last:+-p "$last"} ${head:+-p "$head"} -m ' + shlex.quote(kind) +
              ' -m "$files") && git update-ref -m ' + shlex.quote(kind) + ' "$ref" "$c" && echo "saved $c" && '
              'if [ "$setting" = backup ] && git remote | grep -qx origin; then '
              # Git LFS sends its files from a hook, and hooks are off: so it is asked to, unless a program sends them
              f'{github.SETUP}({{ if git config --get-regexp "^filter[.]lfs[.](clean|process)$" && '
              '! git config --get-regexp "^lfs[.](customtransfer[.].*|standalonetransferagent)$"; '
              'then timeout 600 git "$@" lfs push origin "$ref"; fi; timeout 60 git "$@" push -q -f origin '
              '"$ref:refs/heads/saved/$(id -un)/${b:-detached}"; } >/dev/null 2>&1 &); '
              'fi')
    out = run(ssh, script).split()
    if out and out[0] == "saved":
        return {"saved": out[1], "why": ""}
    return {"saved": "", "why": out[0] if out else "", "last": out[1] if len(out) > 1 else ""}


VERSION_FMT = "{RS}%H{FS}%ct{FS}%P{FS}%s{FS}%b"  # Marks.fmt()


def _after(body: str, head: str) -> list[str]:
    """The lines of a version's message under a line `head`, to the next empty one."""
    lines = body.split("\n")
    rest = lines[lines.index(head) + 1:] if head in lines else []
    return rest[:rest.index("")] if "" in rest else rest


def files_of(body: str) -> list[str]:
    """A saved version's files from its message: a "files:" line, then one name a line as git prints them; or,
    from an HPC Hub before 2026-12, "files: a.tex b.tex" on one line."""
    for line in body.split("\n"):
        if line.startswith("files: "):
            return line[7:].split()
        if line == "files:":
            return names("\n".join(_after(body, line)))
    return []


def versions(ssh: SshMaster, folder: str, branch: str = "") -> list[dict]:
    """The saved versions of a branch (yours now if ""), newest first: {hash, time, kind, files, base (the commit
    you were on), previous}."""
    G = g(folder)
    b = branch or _branch(ssh, folder)
    m = marks()
    res = ssh.run(f"{G} log --first-parent -n 400 --format={shlex.quote(m.fmt(VERSION_FMT))} "
                  f"{shlex.quote(_ref(b))} --",
                  timeout=60)
    if res.returncode != 0:
        return []
    out = []
    for rec in res.stdout.split(m.rs)[1:]:
        f = rec.split(m.fs)
        if len(f) != 5:
            continue
        ps = f[2].split()
        files = files_of(f[4])
        out.append({"hash": f[0], "time": int(f[1] or 0), "kind": f[3], "files": files,
                    "previous": ps[0] if len(ps) == 2 else "", "base": ps[-1] if ps else ""})
        if len(ps) < 2:  # the first one: its only parent is the commit it was made on
            break
    return out


def prune(ssh: SshMaster, folder: str, days: int = KEEP_DAYS, branch: str = "") -> int:
    """Clear versions older than `days`: the chain is made again from the oldest one kept, with the same dates.
    Returns how many were cleared."""
    b = branch or _branch(ssh, folder)
    found = versions(ssh, folder, b)
    cut = time.time() - days * 86400
    keep = [v for v in found if v["time"] >= cut]
    if len(keep) == len(found):
        return 0
    qref = shlex.quote(_ref(b))
    if not keep:
        run(ssh, f"{start_script(folder)} && git update-ref -d {qref}")
        return len(found)
    lines = [start_script(folder), IDENTITY, 'prev=""']
    for v in reversed(keep):
        date = f"@{v['time']} +0000"
        h, tree = shlex.quote(v["hash"]), shlex.quote(v["hash"] + "^{tree}")
        base = f"-p {shlex.quote(v['base'])}" if v["base"] else ""
        lines.append(f"msg=$(git log -1 --format=%B {h}) && t=$(git rev-parse {tree}) && "
                     f"prev=$(GIT_AUTHOR_DATE={shlex.quote(date)} GIT_COMMITTER_DATE={shlex.quote(date)} "
                     f"git commit-tree \"$t\" ${{prev:+-p \"$prev\"}} {base} "
                     f"-m \"$msg\") || exit 1")
    lines.append(f"git update-ref -m prune {qref} \"$prev\"")
    run(ssh, " && ".join(lines[:2]) + "; " + "; ".join(lines[2:]))
    return len(found) - len(keep)


def setting(ssh: SshMaster, folder: str, mode: str) -> str:
    if mode not in SETTINGS:
        raise ValueError(t("backend.latex.saved.noSetting", mode=mode))
    run(ssh, f"{g(folder)} config hpc-hub.saved {mode}")
    if mode == "backup":
        save(ssh, folder, "Saved", force=True)
    return mode


def restore(ssh: SshMaster, folder: str, version: str) -> dict:
    """Make the files what they were in a saved version (or any commit). What you have now is saved first, as a
    version, whatever the setting says, so you can come back to it. Nothing is committed and the index stays as it is.
    {before: that version, kept: files of yours that stayed as they are, as another file is in their place}."""
    from . import files_now  # it builds on this module
    G, version = g(folder), rev(version)
    root = run(ssh, f"{G} rev-parse --show-toplevel").removesuffix("\n")
    body = run(ssh, f"{G} log -1 --format=%b {shlex.quote(version)} --")
    also, own = names("\n".join(_after(body, "also:"))), files_now.own_id(body)
    # with either it was made around a push or Get the latest, of the whole repository
    prefix = "" if also or own else run(ssh, f"{G} rev-parse --show-prefix").removesuffix("\n")
    build = [p for p in also if p.endswith(tuple(f".{e}" for e in BUILD_FILES))]
    out = files_now.said(feed(ssh, files_now.RESTORE, [root, version, prefix, own], build))
    if out[0] == "changed":
        raise GitError(t("backend.latex.saved.filesChanged"))
    return {"before": out[1], "kept": [f for how, f in zip(out[2::2], out[3::2], strict=True) if how == "kept"]}


def to_text(data: bytes) -> str:
    """A file's bytes as text that to_bytes turns back into the same bytes, also when they aren't UTF-8."""
    return data.decode("utf-8", "surrogateescape")


def to_bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def with_ends(lines: list[str], like: list[str], text: str = "") -> list[str]:
    """Lines that come from the app, with the CR of a Windows file when the lines they go in place of (or after)
    have it. A line with a stand-in for a letter the app couldn't show is refused: writing it would lose the letter.
    text: the file's, from to_text. One that is all UTF-8 with that very sign (U+FFFD) in it may have it in a line."""
    own = "\ufffd" in text and not any("\udc80" <= c <= "\udcff" for c in text)
    if not own and any("\ufffd" in r for r in lines):
        raise GitError(t("backend.latex.files.notUtf8"))
    cr = "\r" if like and all(r.endswith("\r") for r in like) else ""
    return [r.removesuffix("\r") + cr for r in lines] if cr else list(lines)


def change(ssh: SshMaster, path: str, fn: Callable[[str], str]) -> None:
    """A file's text (to_text) becomes fn(text), only over the version that was read. When someone saved it in
    between, fn gets what is there now: it raises when it no longer fits."""
    from ..code import edit
    from ..files import remote_fs
    for _ in range(5):
        data = remote_fs.read_bytes(ssh, path)
        if edit.save_bytes(ssh, path, to_bytes(fn(to_text(data))), hashlib.sha256(data).hexdigest())["saved"]:
            return
    raise GitError(t("backend.latex.saved.keepsChanging"))


def _shown(rows: list[str]) -> list[str]:
    """Lines as the app has them: a stand-in for what isn't UTF-8, no CR."""
    return [to_bytes(r).decode("utf-8", "replace").removesuffix("\r") for r in rows]


def put_back(ssh: SshMaster, path: str, line: int, expect: list[str], lines: list[str],
             before: list[str] | None = None, after: list[str] | None = None) -> None:
    """Replace lines [line, line + len(expect)) of a file with `lines`, if they still read `expect` and the ones around
    them `before` and `after`: a page older than the file has another line at that number. None: an older app, which
    doesn't send them."""
    seen: list = []  # the lines up to the place as first read: a line number means the same place only after them
    before, after = before or [], after or []

    def fn(text: str) -> str:
        rows = text.split("\n")
        at = max(0, int(line) - 1)
        there = rows[at:at + len(expect)]
        seen.append(rows[:at + len(expect)])
        if seen[-1] != seen[0] or [r.removesuffix("\r") for r in there] != [e.removesuffix("\r") for e in expect]:
            raise GitError(t("backend.latex.saved.changedSince"))
        end = at + len(expect)
        around = rows[max(0, at - len(before)):at], rows[end:end + len(after)]
        if [_shown(x) for x in around] != [_shown(before), _shown(after)]:
            raise GitError(t("backend.latex.saved.changedSince"))
        rows[at:at + len(expect)] = with_ends(lines, there or rows[max(0, at - 1):at], text)
        return "\n".join(rows)
    change(ssh, path, fn)


_last: dict[tuple[int, str], float] = {}
_pruned: dict[tuple[int, str], float] = {}
_lock = threading.Lock()


def auto(ssh: SshMaster, path: str, kind: str) -> None:
    """After a save or a compile: keep a version in the background, at most every 5 minutes per folder. Never shown
    (not a repository, no git, off); an error goes in the cluster's log only."""
    folder = posixpath.dirname(path) if posixpath.splitext(path)[1] else path
    key = (id(ssh), folder)
    with _lock:
        if time.monotonic() - _last.get(key, -GAP) < GAP:
            return
        _last[key] = time.monotonic()

    def work():
        try:
            G = g(folder)
            res = ssh.run(f"{G} rev-parse --show-toplevel && {G} rev-parse -q --verify HEAD", timeout=30)
            root = res.stdout.split("\n")[0].strip()
            if res.returncode != 0 or not root:
                return
            top = (id(ssh), root)
            with _lock:
                if top != key and time.monotonic() - _last.get(top, -GAP) < GAP:
                    return
                _last[top] = time.monotonic()
            save(ssh, root, kind)
            if time.monotonic() - _pruned.get(top, -86400) >= 86400:
                _pruned[top] = time.monotonic()
                prune(ssh, root)
        except Exception:  # noqa: BLE001 (a version is a bonus, never an error to show, but logged)
            getattr(ssh, "log", applog.note)(f"Saved versions: keeping a version of {folder} failed:\n"
                                             f"{traceback.format_exc().rstrip()}")
    threading.Thread(target=work, daemon=True, name="saved-version").start()


