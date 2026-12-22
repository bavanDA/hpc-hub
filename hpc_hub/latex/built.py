"""The files a build made. Commit leaves them out (git.commit_all): the build makes them again, and a document can
copy any file you can read into one. This is a help, not a guard: a document can also print such a file in the PDF,
and a build outside HPC Hub is seen only through TeX's own list.

A build notes the files git doesn't have before and after it, and those that came with it go into <git dir>/hpc-hub/
built, one a line from the repository's top, for as long as they are there and git doesn't have them. In every list
here a newline in a name is \\001 (names come from git with -z, and sort and awk read lines)."""

import posixpath
import shlex

LEFT_OUT = "hpc-hub-left-out: "
NOTHING = "hpc-hub-nothing-else-to-commit"
LIST_MOST = 10_000_000  # bytes of the build's own list that are read: a document can write that file too

LINES = "LC_ALL=C tr '\\n\\000' '\\001\\n'"
NEW = f"git ls-files -o --exclude-standard --full-name -z -- . 2>/dev/null | {LINES}"  # what git doesn't have


def _each(letter: str) -> str:
    """Each line with this letter first, which tells awk the list it is from."""
    return f"LC_ALL=C sed 's/^/{letter}/'"


# o: there before the build, r: noted by an earlier one, n: there now
KEEP = ("{ k = substr($0, 1, 1); f = substr($0, 2) } k == \"o\" { o[f] = 1; next } k == \"r\" { r[f] = 1; next } "
        'f != "" && f != ENVIRON["hb_pdf"] && (!(f in o) || (f in r))')


def recorded(main_tex: str, script: str) -> str:
    """The build script, run in main_tex's folder, with the files it made noted. Its output and exit code stay as
    they are. main_tex's own PDF is not noted: a paper's PDF belongs in its repository."""
    pdf = posixpath.splitext(posixpath.basename(main_tex))[0] + ".pdf"
    return (f'hb_rec=$(git rev-parse --absolute-git-dir 2>/dev/null) && hb_rec="$hb_rec/hpc-hub/built" && '
            f"hb_old=$({NEW}); {{ {script}; }}; hb_code=$?; "
            'if [ -n "$hb_rec" ] && mkdir -p "${hb_rec%/built}" 2>/dev/null; then '
            f'hb_now=$({{ printf "%s\\n" "$hb_old" | {_each("o")}; [ ! -f "$hb_rec" ] || {_each("r")} "$hb_rec"; '
            f"{NEW} | {_each('n')}; }} | "
            f'hb_pdf="$(git rev-parse --show-prefix)"{shlex.quote(pdf)} LC_ALL=C awk '
            + shlex.quote(KEEP + " { print f }") +
            ') && printf "%s\\n" "$hb_now" > "$hb_rec"; fi 2>/dev/null; (exit $hb_code)')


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


def before_add() -> str:
    """Shell, in the paper's folder: note what git doesn't have yet, for after_add."""
    return f"hb_new=$({NEW}); "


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
    keep = "".join("k" + n.replace("\n", "\x01") + "\n" for n in named)
    env = (f"hb_folder={shlex.quote(folder)} hb_dir={shlex.quote(posixpath.dirname(main_tex))} "
           f'hb_own={shlex.quote(base + ".pdf")} hb_top="$hb_top" hb_pre="$hb_pre"')
    return ('hb_top=$(git rev-parse --show-toplevel) && hb_pre=$(git rev-parse --show-prefix) && '
            'hb_rec="$(git rev-parse --absolute-git-dir)/hpc-hub/built" && '
            f"hb_left=$({{ printf %s {shlex.quote(keep)}; {listed}"
            f'[ ! -f "$hb_rec" ] || {_each("m")} "$hb_rec"; printf "%s\\n" "$hb_new" | {_each("u")}; '
            # no renames: a made file like one you deleted is new all the same
            f"git diff --cached --name-only --no-renames --diff-filter=A -z | {LINES} | {_each('a')}; }} | "
            f"{env} LC_ALL=C awk {shlex.quote(PICK)}) && "
            '{ [ -z "$hb_left" ] || { printf "%s\\n" "$hb_left" | '
            "LC_ALL=C tr '\\n\\001' '\\000\\n' | git -C \"$hb_top\" update-index -z --force-remove --stdin && "
            f'printf "%s\\n" "$hb_left" | hb_pre="$hb_pre" LC_ALL=C awk '
            + shlex.quote('{ if (index($0, ENVIRON["hb_pre"]) == 1) $0 = substr($0, length(ENVIRON["hb_pre"]) + 1); '
                          f'print "{LEFT_OUT}" $0 }}') + "; }; }")


# a merge is committed even when no file is staged
ONLY_MADE = ('[ -n "$hb_left" ] && git diff --cached --quiet && '
             '[ ! -e "$(git rev-parse --absolute-git-dir)/MERGE_HEAD" ]')


def left_out(output: str) -> list[str]:
    """The files that stayed out, from the output."""
    return [x[len(LEFT_OUT):].replace("\x01", "\n") for x in output.split("\n") if x.startswith(LEFT_OUT)]


def committed(output: str) -> bool:
    """False when only files a build made were left, so there was no commit to make."""
    return NOTHING not in output.split("\n")
