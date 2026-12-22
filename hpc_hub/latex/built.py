"""The files a build made. Commit leaves them out (git.commit_all): the build makes them again, and a document can
copy any file you can read into one. This is a help, not a guard: a document can also print such a file in the PDF,
and a build outside HPC Hub is seen only through TeX's own list.

A build first writes down the files git doesn't have, in <git dir>/hpc-hub/building.<id>. When it ends or is stopped,
those that came since go into <git dir>/hpc-hub/built, one a line from the repository's top, for as long as they are
there and git doesn't have them, and building.<id> goes. Until then (it still runs, or was cut off) Commit counts
what came since as made, and the end of another build notes it, which also clears a list too old to be of a build.

Names come from git with -z, and sort and awk read lines, so in every list here a newline in a name is \\001, and
\\001 and \\002 themselves are \\002a and \\002b."""

import posixpath
import shlex

LEFT_OUT = "hpc-hub-left-out: "
NOTHING = "hpc-hub-nothing-else-to-commit"
LIST_MOST = 10_000_000  # bytes of the build's own list that are read: a document can write that file too
OLD = 30  # minutes; the app stops a build after 15

_ONE, _TWO = "$(printf '\\001')", "$(printf '\\002')"
LINES = f"LC_ALL=C sed \"s/{_TWO}/{_TWO}b/g; s/{_ONE}/{_TWO}a/g\" | LC_ALL=C tr '\\n\\000' '\\001\\n'"
UNLINES = f"LC_ALL=C tr '\\n\\001' '\\000\\n' | LC_ALL=C sed \"s/{_TWO}a/{_ONE}/g; s/{_TWO}b/{_TWO}/g\""
# what git doesn't have, in the whole repository: a link in the paper can lead to another folder of it
NEW = f"git ls-files -o --exclude-standard --full-name -z -- :/ 2>/dev/null | {LINES}"


def _line(name: str) -> str:
    return name.replace("\x02", "\x02b").replace("\x01", "\x02a").replace("\n", "\x01")


def _name(line: str) -> str:
    return line.replace("\x01", "\n").replace("\x02a", "\x01").replace("\x02b", "\x02")


def _each(letter: str) -> str:
    """Each line with this letter first, which tells awk the list it is from."""
    return f"LC_ALL=C sed 's/^/{letter}/'"


# What came since some build began, and what is noted already. b: one building.<id> starts, whose lines are o and a
# name that was there; r: noted by an earlier build, n: there now
KEEP = ("{ k = substr($0, 1, 1); f = substr($0, 2) } k == \"b\" { builds++; next } k == \"o\" { o[f]++; next } "
        'k == "r" { r[f] = 1; next } '
        'f != "" && f != ENVIRON["hb_pdf"] && (o[f] < builds || (f in r)) { print f }')


def _made(now: str) -> str:
    """Shell that prints those of the files that `now` prints which builds made. $hb_rec: <git dir>/hpc-hub/built."""
    return (f'{{ [ ! -f "$hb_rec" ] || {_each("r")} "$hb_rec"; '
            'for hb_f in "${hb_rec%/built}"/building.*; do [ ! -f "$hb_f" ] || { echo b; cat "$hb_f"; }; done; '
            f"{now} | {_each('n')}; }} 2>/dev/null | hb_pdf=\"$hb_pdf\" LC_ALL=C awk {shlex.quote(KEEP)}")


SHOW_NEW = 'printf "%s\\n" "$hb_new"'


def recorded(main_tex: str, script: str) -> str:
    """The build script, run in main_tex's folder, with the files it made noted. Its output and exit code stay as
    they are. main_tex's own PDF is not noted: a paper's PDF belongs in its repository."""
    pdf = posixpath.splitext(posixpath.basename(main_tex))[0] + ".pdf"
    end = (f'{_made(NEW)} > "$hb_rec.$$" && mv -f "$hb_rec.$$" "$hb_rec" && rm -f "$hb_was"; '
           f'find "${{hb_rec%/built}}" -name "building.*" -mmin +{OLD} -delete')
    end = f"hb_code=$?; trap - EXIT; {{ {end}; }} 2>/dev/null; exit $hb_code"
    return ('if hb_rec=$(git rev-parse --absolute-git-dir 2>/dev/null); then hb_rec="$hb_rec/hpc-hub/built"; '
            f'hb_pdf="$(git rev-parse --show-prefix)"{shlex.quote(pdf)}; '
            'hb_was="${hb_rec%/built}/building.$(uname -n).$$"; '
            'if { mkdir -p "${hb_rec%/built}" && true > "$hb_was" && { [ ! -e "$hb_rec" ] || [ -r "$hb_rec" ]; }; } '
            "2>/dev/null; then "
            f'{NEW} | {_each("o")} > "$hb_was"; '
            f"trap {shlex.quote(end)} EXIT; trap 'exit 143' HUP INT TERM; "
            'else echo "warning: HPC Hub can\'t note which files this build makes, so Commit may take them: '
            '${hb_rec%/built} is not yours to write in, or your disk is full."; fi; fi; '
            f"{script}")


# k: named by you, u: not in git before the add, m: noted by a build, l: TeX's own list of what it wrote,
# a: staged as new by the add
PICK = ("{ k = substr($0, 1, 1); f = substr($0, 2) } "
        'k == "l" { if (substr(f, 1, 1) != "/") f = ENVIRON["hb_dir"] "/" f; '
        'gsub(/\\/+/, "/", f); while (sub(/\\/\\.\\//, "/", f)); if (f == ENVIRON["hb_own"]) next; '
        'd = ENVIRON["hb_folder"] "/"; t = ENVIRON["hb_top"] "/"; '
        'if (index(f, d) == 1) f = ENVIRON["hb_pre"] substr(f, length(d) + 1); '
        'else if (index(f, t) == 1) f = substr(f, length(t) + 1); else next; m[f] = 1; next } '
        'k == "m" { m[f] = 1; next } k == "u" { u[f] = 1; next } k == "k" { named[f] = 1; next } '
        'f != "" && (f in m) && (f in u) && !(f in named) { print f }')


def before_add(folder: str, main_tex: str) -> str:
    """Shell, in the paper's folder: note what git doesn't have yet, and what of it builds made, for after_add."""
    pdf = posixpath.splitext(posixpath.relpath(main_tex, folder))[0] + ".pdf" if main_tex else ""
    return ('hb_rec="$(git rev-parse --absolute-git-dir)/hpc-hub/built"; '
            f'hb_pdf="$(git rev-parse --show-prefix)"{shlex.quote(pdf)}; '
            f"hb_new=$({NEW}); hb_made=$({_made(SHOW_NEW)}); ")


def after_add(folder: str, main_tex: str, named: list[str]) -> str:
    """Shell, after git add: unstage each new file a build made, and set $hb_left to them (from the repository's
    top). Not the ones in named (from the top too), nor main_tex's PDF. TeX's list is <main>.fls next to main_tex,
    and it counts only while git doesn't have it; without main_tex, only what the builds noted counts."""
    folder = folder.rstrip("/")
    base = posixpath.splitext(main_tex)[0]
    fls = shlex.quote(base + ".fls")
    listed = (f'if [ -f {fls} ] && ! git ls-files --error-unmatch -- {shlex.quote(":(literal)" + base + ".fls")} '
              f">/dev/null 2>&1; then head -c {LIST_MOST} {fls} | LC_ALL=C sed -n 's/^OUTPUT /l/p'; echo; fi; "
              ) if main_tex else ""
    keep = "".join("k" + _line(n) + "\n" for n in named)
    env = (f"hb_folder={shlex.quote(folder)} hb_dir={shlex.quote(posixpath.dirname(main_tex))} "
           f'hb_own={shlex.quote(base + ".pdf")} hb_top="$hb_top" hb_pre="$hb_pre"')
    return ('hb_top=$(git rev-parse --show-toplevel) && hb_pre=$(git rev-parse --show-prefix) && '
            f"hb_left=$({{ printf %s {shlex.quote(keep)}; {listed}"
            f'printf "%s\\n" "$hb_made" | {_each("m")}; {SHOW_NEW} | {_each("u")}; '
            # no renames: a made file like one you deleted is new all the same
            f"git diff --cached --name-only --no-renames --diff-filter=A -z | {LINES} | {_each('a')}; }} | "
            f"{env} LC_ALL=C awk {shlex.quote(PICK)}) && "
            '{ [ -z "$hb_left" ] || { printf "%s\\n" "$hb_left" | '
            f'{UNLINES} | git -C "$hb_top" update-index -z --force-remove --stdin && '
            f'printf "%s\\n" "$hb_left" | hb_pre="$hb_pre" LC_ALL=C awk '
            + shlex.quote('{ if (index($0, ENVIRON["hb_pre"]) == 1) $0 = substr($0, length(ENVIRON["hb_pre"]) + 1); '
                          f'print "{LEFT_OUT}" $0 }}') + "; }; }")


def leave_out() -> str:
    """Shell, in the repository with its files now in the index: take the new ones that builds made out again."""
    return ('hb_rec="$(git rev-parse --absolute-git-dir)/hpc-hub/built"; hb_pdf=; '
            f"hb_new=$(git diff --cached --name-only --no-renames --diff-filter=A -z | {LINES}); "
            f"hb_made=$({_made(SHOW_NEW)}); "
            f'[ -z "$hb_made" ] || printf "%s\\n" "$hb_made" | {UNLINES} | '
            'git -C "$(git rev-parse --show-toplevel)" update-index -z --force-remove --stdin')


# a merge is committed even when no file is staged
ONLY_MADE = ('[ -n "$hb_left" ] && git diff --cached --quiet && '
             '[ ! -e "$(git rev-parse --absolute-git-dir)/MERGE_HEAD" ]')


def left_out(output: str) -> list[str]:
    """The files that stayed out, from the output."""
    return [_name(x[len(LEFT_OUT):]) for x in output.split("\n") if x.startswith(LEFT_OUT)]


def committed(output: str) -> bool:
    """False when only files a build made were left, so there was no commit to make."""
    return NOTHING not in output.split("\n")
