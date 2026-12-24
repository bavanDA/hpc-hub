"""PDFs of other versions, built in a throwaway worktree under .git so your files are never touched."""

import hashlib
import posixpath
import re
import secrets
import shlex
import subprocess

from ..core import applog
from ..core.config import LatexSettings
from ..core.ssh import SshMaster
from ..core.text import Text, t
from . import box, saved
from . import build as latex
from .git import ENV, GitError
from .git_shell import g, marks, rev, run
from .lacks import SECONDS, lacks

# the script's exit codes when latexdiff is missing, and when its folders or the PDF can't be made in .git
NO_LATEXDIFF, NO_FOLDER = 7, 8
WHY = re.compile(r"^(?:\S*/)?(?:mkdir|chmod|cp|mv|fatal|error): *(.+)", re.M)
# files a paper may use though git ignores them (figures a script makes), at most this much of them
USED = ("pdf", "png", "jpg", "jpeg", "eps", "mps", "tex", "tikz", "pgf", "bib", "bst", "sty", "cls", "csv",
        "dat", "txt")
USED_FILE, USED_ALL = 50_000_000, 500_000_000
LOOK = SECONDS + 10  # the look for the note ends by itself; git's list before it may not
USED_COUNT = 3000  # making new files is what takes the time: 20,000 took 20 to 130 s on GPFS
# the names of the PDFs kept in the shared folder "pdf" before each person got a folder
OLD_NAME = r"^(?:diff-[0-9a-f]{12}-[0-9a-f]{12}|[0-9a-f]{16})(?:-[0-9a-f]{12})?\.(?:pdf|synctex\.gz)\z"
OLD_GO = (f"opendir my $d, $ARGV[0] or exit; for (readdir $d) {{ next if !m!{OLD_NAME}!; my $f = qq($ARGV[0]/$_); "
          "my @s = lstat $f or next; unlink $f if -f _ && $s[4] == $> } rmdir $ARGV[0]")


def where(ssh: SshMaster, folder: str, main: str) -> dict:
    """The repository's top, its git dir, main as a path from the top, and your login there."""
    m = marks()
    p = m.parts(run(ssh, f"{g(folder)} rev-parse --show-toplevel; echo {m.sep}; "
                         f"{g(folder)} rev-parse --absolute-git-dir; echo {m.sep}; id -un 2>/dev/null || id -u; "
                         f"echo {m.sep}; "
                         f"cd {shlex.quote(posixpath.dirname(main))} && {ENV} git rev-parse --show-prefix"), 4)
    return {"root": p[0].strip(), "git_dir": p[1].strip(), "login": p[2].strip(),
            "main": p[3].strip() + posixpath.basename(main)}


def _own_folder(path: str) -> str:
    """Shell that is true once path is a folder of yours that only you can enter. A folder of somebody
    else's, or a link, is not taken.
    With chmod: a file system with access lists (GPFS) doesn't go by the mode asked for."""
    q = shlex.quote(path)
    return (f"{{ mkdir -p {shlex.quote(posixpath.dirname(path))} && {{ mkdir -m 700 {q} 2>/dev/null; "
            f"[ ! -L {q} ] && [ -d {q} ] && [ -O {q} ] && chmod 700 {q}; }}; }}")


def _kept(ssh: SshMaster, cache: str, pdf: str) -> bool:
    """Is this PDF there already? Makes its folder first, and clears the PDFs an older HPC Hub kept."""
    top = posixpath.dirname(cache)
    old, q, up = (shlex.quote(p) for p in (posixpath.join(top, "pdf"), cache, top))
    res = ssh.run(f"[ -L {old} ] || [ ! -d {old} ] || perl -e {shlex.quote(OLD_GO)} -- {old}; "
                  f"if {_own_folder(cache)}; then if test -s {shlex.quote(pdf)}; then echo kept; "
                  f"elif [ ! -w {up} ]; then echo closed; fi; "
                  f"elif [ -L {q} ] || {{ [ -e {q} ] && [ ! -O {q} ]; }}; then echo taken; "
                  f"elif [ -e {q} ] && [ ! -d {q} ]; then echo file; "
                  f"elif [ -e {up} ] && [ ! -d {up} ]; then echo file above; "
                  f"elif [ -d {up} ] && [ ! -w {up} ]; then echo closed; else echo failed; fi", timeout=30)
    said = res.stdout.split()
    if "taken" in said:
        raise GitError(t("backend.latex.versionPdf.folderTaken", path=cache))
    if "file" in said:
        raise GitError(t("backend.latex.versionPdf.fileInTheWay", path=top if "above" in said else cache))
    if "closed" in said:
        raise GitError(t("backend.latex.versionPdf.folderClosed", path=top))
    if "failed" in said:
        raise GitError(_not_written(res.stderr, res.returncode))
    return "kept" in said


def _not_written(output: str, code: int) -> Text:
    why = WHY.findall(output)
    return t("backend.latex.versionPdf.notWritten", error=why[-1] if why else f"exit code {code}")


def tree_of(ssh: SshMaster, folder: str, version: str) -> tuple[str, str]:
    """(commit, tree) of a version; "" is the files now (kept as a commit on no ref, so a worktree can hold it)."""
    if not version:
        s = saved.snapshot(ssh, folder, "Files now, for a PDF")
        return s["commit"], s["tree"]
    out = run(ssh, f"{g(folder)} rev-parse {shlex.quote(rev(version))} {shlex.quote(rev(version))}^{{tree}}").split()
    return out[0], out[1]


# gives each copy its file's mode: tar takes it that a new file has the mode it asked for, which access lists change
MODES = ('BEGIN { $to = shift } chomp; my @from = stat or next; my @copy = stat "$to/$_" or next; '
         'chmod $from[2] & 0777, "$to/$_" if ($from[2] ^ $copy[2]) & 0777')
LEFT_OUT = "note: files that git ignores were left out of this PDF for their size or number"
CHANGED = "note: the files that git ignores changed while this PDF was made"


# Which of them, when they are too many or too large together. In this order: the ones that a TeX file of the repository
# names (with or without its ending); the ones in the paper's folder; TeX's own kinds, then figures, then data; and
# the ones from folders with few of them. perl -0 reads a whole text file at once.
CHOOSE = r"""
my ($in, $own, $file_most, $all_most, $count_most, $note) = splice @ARGV, 0, 6;
my (%size, %folder, %crowd, %named);
my $all = 0;
my @files = <STDIN>;
chomp @files;
for (@files) {
    my $s = (stat)[7];
    next if $_ eq $own || !-f _;
    $size{$_} = $s;
    $all += $s;
    ++$crowd{$folder{$_} = m!^(.*/)!s ? $1 : ""};
}
@files = grep { exists $size{$_} } @files;
sub stem { my $n = shift; $n =~ s!^.*/!!s; $n =~ s!\.[^.]*\z!!s; $n }
if (@files > $count_most || $all > $all_most) {
    my $read = 0;
    open my $list, "-|", qw(git ls-files -z -c -o --), map { ":(top,icase,glob)**/*.$_" } qw(tex tikz sty cls);
    for my $tex (<$list>) {
        chomp $tex;
        next if !-f $tex || -s _ > 5_000_000;
        last if ($read += -s _) > 100_000_000;
        open my $h, "<", $tex or next;
        my $text = <$h> // "";
        for my $word (split(/[{}\[\],;="\n]+/, $text), split(/[{}\[\],;="\s]+/, $text)) {
            $word =~ s/^\s+|\s+$//g;
            next if $word eq "" || length $word > 1000;
            $named{stem($word)} = 1;
            $named{$1} = 1 if $word =~ m!([^/]+)\z!;
        }
    }
}
sub names { my $stem = stem($_[0]); my ($name) = $_[0] =~ m!([^/]+)\z!; !($named{$stem} || $named{$name}) }
sub kind { $_[0] =~ /\.(?:tex|tikz|pgf|bib|bst|sty|cls)\z/i ? 0 : $_[0] =~ /\.(?:csv|dat|txt)\z/i ? 2 : 1 }
my %rank = map { $_ => [names($_) ? 1 : 0, index($_, $in) ? 1 : 0, kind($_), $crowd{$folder{$_}}] } @files;
my ($n, $c, $out) = (0, 0, 0);
for (sort {
    my ($x, $y) = @rank{$a, $b};
    $x->[0] <=> $y->[0] || $x->[1] <=> $y->[1] || $x->[2] <=> $y->[2] || $x->[3] <=> $y->[3] || $a cmp $b
} @files) {
    my $s = $size{$_};
    if ($s > $file_most || $n + $s > $all_most || $c >= $count_most) { $out = 1; next }
    $n += $s;
    ++$c;
    print "./$_\0";
}
print STDERR "$note\n" if $out;
"""


def _list() -> str:
    """Shell that lists the files git ignores of the kinds a paper may use, NUL after each, in the folder it runs in."""
    globs = " ".join(shlex.quote(f":(top,icase,glob)**/*.{e}") for e in USED)
    return f"{ENV} git ls-files -z -o -i --exclude-standard -- {globs}"


def ignored(root: str, main: str, then: str) -> str:
    """Shell that gives such files, NUL after each, to the command then, in the repository's top, without the paper's
    own PDF. Says LEFT_OUT on stderr when some were too large or too many."""
    folder = posixpath.dirname(main)
    given = (folder and folder + "/", posixpath.splitext(main)[0] + ".pdf", str(USED_FILE), str(USED_ALL),
             str(USED_COUNT), LEFT_OUT)
    return (f"(cd {shlex.quote(root)} && {_list()} | "
            f"{ENV} perl -0 -e {shlex.quote(CHOOSE)} -- {shlex.join(given)} | {then})")


def _lacks(ssh: SshMaster, w: dict, commit: str, text: bool = False) -> bool:
    """Whether to say that this version is without a file it names. Only for that word: when the look fails or takes too
    long, there is no word and the PDF is made all the same."""
    try:
        res = ssh.run(lacks(w["root"], commit, w["main"], _list(), ENV, text) + " 2>/dev/null", timeout=LOOK,
                      fast=False)  # not in the shell that is kept open: a look that is cut off would break it
    except (OSError, subprocess.SubprocessError) as e:
        applog.note(f"latex: could not look for files that git ignores: {type(e).__name__}")
        return False
    return res.returncode == 0 and bool(res.stdout.strip())


def plan(ssh: SshMaster, folder: str, main: str, version: str, against: str | None, s: LatexSettings,
         run_id: str = "") -> dict:
    """What to build: {pdf (where it is kept), cached, note (what to say beside the PDF, or ""), script, clean, part}.
    against None: version's own PDF; otherwise latexdiff from `against` to `version` ("" = the files now). run_id: hex,
    new for each: the script's folders have it in their names, as the same PDF can be built twice at once. part: where
    the PDF is instead, and isn't kept, when the script says CHANGED: what it copied isn't what this look saw."""
    run_id = run_id or secrets.token_hex(6)
    w = where(ssh, folder, main)
    cache = posixpath.join(w["git_dir"], "hpc-hub", "pdf-" + re.sub(r"[^\w.-]", "_", w["login"]))
    new_commit, new_tree = tree_of(ssh, folder, version)
    old_commit, old_tree = tree_of(ssh, folder, against) if against is not None else ("", "")
    # what else makes the PDF another one: with the files' contents, as a figure can change and keep its size and time
    seen = "" if version else run(
        ssh, f"{{ {ignored(w['root'], w['main'], 'xargs -0 cksum 2>/dev/null')} | cksum; }} 2>&1")
    left = LEFT_OUT in seen
    seen = seen.strip().rpartition("\n")[2]
    how = hashlib.sha256("\0".join((w["main"], s.engine, s.setup, seen)).encode()).hexdigest()[:12]
    key = (f"diff-{old_tree[:12]}-{new_tree[:12]}" if against is not None else new_tree[:16]) + f"-{how}"
    # one without some of the files is never taken for the whole one, and what it lacks is said each time it is shown
    pdf = posixpath.join(cache, key + ("-part" if left else "") + ".pdf")
    note = t("backend.latex.versionPdf.madeWithout") if left else ""
    if version and _lacks(ssh, w, new_commit):
        note = t("backend.latex.versionPdf.onlyKept")
    elif against and not note and _lacks(ssh, w, old_commit, text=True):
        note = t("backend.latex.versionPdf.oldOnlyKept")
    if _kept(ssh, cache, pdf):
        return {"pdf": pdf, "cached": True, "note": note, "script": "", "clean": "", "part": ""}
    root, gd = shlex.quote(w["root"]), w["git_dir"]
    new_wt, old_wt = (posixpath.join(gd, "hpc-hub", f"wt-{run_id}{x}") for x in ("", "-old"))
    main_dir, main_name = posixpath.split(w["main"])
    plain = LatexSettings(engine=s.engine)
    if against is None:
        tex, base = main_name, posixpath.splitext(main_name)[0]
        prep = ""
    else:
        tex, base = "hpc-hub-diff.tex", "hpc-hub-diff"
        old_main, new_main = posixpath.join(old_wt, w["main"]), posixpath.join(new_wt, w["main"])
        prep = (f"{{ command -v latexdiff >/dev/null 2>&1 || exit {NO_LATEXDIFF}; }} && "
                f"{{ {_private(root, old_wt, old_commit)} || exit {NO_FOLDER}; }} && "
                f"rm -f {tex} && "
                f"latexdiff --flatten {shlex.quote(old_main)} {shlex.quote(new_main)} > {tex} && ")
    build = latex.build_script(posixpath.join(new_wt, main_dir, tex), plain, note_made=False)  # cd there && ...
    work = posixpath.join(new_wt, main_dir)
    # a copy gets its name in one step: another run, or the app, reads the PDF as it was or the whole new one
    parts = [(posixpath.join(work, base + end), posixpath.join(cache, f"new-{run_id}{end}"), end)
             for end in (".synctex.gz", ".pdf")]
    put = [f'cp {shlex.quote(made)} {shlex.quote(new)} && mv -f {shlex.quote(new)} "$hh_to"{end}'
           for made, new, end in parts]
    part = "" if version else posixpath.join(cache, f"new-{run_id}-part.pdf")
    to = f"hh_to={shlex.quote(pdf[:-4])}; " + (
        f'case $hh_said in *"{CHANGED}"*) hh_to={shlex.quote(part[:-4])} ;; esac; ' if part else "")
    names = posixpath.join(cache, f"new-{run_id}-files")  # those copied
    # The files can change since they were looked at above: go, grow past the limit, or be written just now. Then the
    # PDF isn't the one this name stands for. So the copies are read, not the files.
    n, wt = shlex.quote(names), shlex.quote(new_wt)
    copy = "" if version else (
        f"hh_said=$({{ {ignored(w['root'], w['main'], f'cat > {n}')}; "
        f"(cd {root} && tar -chf - --null -T {n} 2>/dev/null) | tar -C {wt} -xf - 2>/dev/null; "
        f"(cd {root} && perl -0 -ne {shlex.quote(MODES)} -- {wt} < {n}); }} 2>&1 | sort -u); "
        f"hh_sum=$(cd {wt} && {{ xargs -0 cksum < {n} 2>/dev/null | cksum; }}); [ \"$hh_sum\" = {shlex.quote(seen)} ]"
        + ("" if left else f" && case $hh_said in *\"{LEFT_OUT}\"*) false ;; esac")
        + f" || hh_said=\"$hh_said {CHANGED}\"; [ -z \"$hh_said\" ] || printf '%s\\n' \"$hh_said\"; ")
    clean = (f"cd / ; git -C {root} worktree remove --force {shlex.quote(new_wt)} >/dev/null 2>&1; "
             f"git -C {root} worktree remove --force {shlex.quote(old_wt)} >/dev/null 2>&1; "
             f"rm -rf {shlex.join([new_wt, old_wt, names, *(new for _, new, _ in parts)])}; "
             f"git -C {root} worktree prune")
    body = (f"export {ENV}; trap {shlex.quote(clean)} EXIT; {{ {_own_folder(cache)} && "
            # what a build that was cut off left (15 minutes at the most), and PDFs that aren't kept
            f"{{ find {shlex.quote(posixpath.join(gd, 'hpc-hub'))} -maxdepth 1 -type d -name 'wt-*' -mmin +60 "
            f"-exec rm -rf {{}} + ; find {shlex.quote(cache)} -maxdepth 1 -type f -name 'new-*' -mmin +60 "
            f"-exec rm -f {{}} + ; git -C {root} worktree prune; "
            f"{_private(root, new_wt, new_commit)}; }}; }} || exit {NO_FOLDER}; "
            f"{copy}{to}{box.folder_in(new_wt, main_dir)} && {prep}{build} && "
            f"{{ {{ {put[0]}; }} 2>/dev/null; {put[1]} || exit {NO_FOLDER}; }}")
    return {"pdf": pdf, "cached": False, "note": note, "script": latex.with_setup(body, s.setup, run_id),
            "clean": f"export {ENV}; {clean}", "part": part}


def _private(root: str, folder: str, commit: str) -> str:
    """Shell that puts a commit in a new folder that only you can enter. With chmod: a file system with access lists
    (GPFS) doesn't go by umask. git reads the entries of all such folders first, and stops at one that another git is
    just writing (its commondir is still empty): then it is asked again, for 4 seconds."""
    q = shlex.quote(folder)
    return (f"mkdir {q} && chmod 700 {q} && ( hh_n=0; "
            f"until hh_e=$(git -C {root} worktree add -f --detach -q {q} {shlex.quote(commit)} 2>&1); do "
            "hh_n=$((hh_n + 1)); case $hh_e in */worktrees/*/commondir*) [ $hh_n -lt 20 ] ;; *) false ;; esac || "
            "{ printf '%s\\n' \"$hh_e\" >&2; exit 1; }; sleep 0.2; done )")


def explain(code: int, output: str, cluster: str, diff: bool) -> Text:
    said = _explain(code, output, cluster, diff)
    return t("backend.latex.versionPdf.leftOut", error=said) if LEFT_OUT in output else said


def _explain(code: int, output: str, cluster: str, diff: bool) -> Text:
    if code == NO_LATEXDIFF:
        return t("backend.latex.versionPdf.noLatexdiff", cluster=cluster)
    if code == NO_FOLDER:
        return _not_written(output, code)
    for _, said in box.refused(output):
        return said
    issues = latex.parse_issues(output)
    if issues:
        i = issues[0]
        if not i.line:
            return (t("backend.latex.versionPdf.diffFailedWith", error=i.message) if diff
                    else t("backend.latex.versionPdf.versionFailedWith", error=i.message))
        if diff:
            return t("backend.latex.versionPdf.diffFailedAt", file=i.file, line=i.line, error=i.message)
        return t("backend.latex.versionPdf.versionFailedAt", file=i.file, line=i.line, error=i.message)
    return t("backend.latex.versionPdf.diffFailed") if diff else t("backend.latex.versionPdf.versionFailed")

