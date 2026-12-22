"""PDFs of other versions, built in a throwaway worktree under .git so your files are never touched."""

import hashlib
import posixpath
import shlex

from ..core.config import LatexSettings
from ..core.ssh import SshMaster
from ..core.text import Text, t
from . import box, saved
from . import build as latex
from .git import ENV
from .git_shell import g, marks, rev, run

NO_LATEXDIFF = 7  # the script's exit code when latexdiff is missing
# files a paper may use though git ignores them (figures a script makes), at most this much of them
USED = ("pdf", "png", "jpg", "jpeg", "eps", "mps", "tex", "tikz", "pgf", "bib", "bst", "sty", "cls", "csv",
        "dat", "txt")
USED_FILE, USED_ALL = 50_000_000, 500_000_000


def where(ssh: SshMaster, folder: str, main: str) -> dict:
    """The repository's top, its git dir, and main as a path from the top."""
    m = marks()
    p = m.parts(run(ssh, f"{g(folder)} rev-parse --show-toplevel; echo {m.sep}; "
                         f"{g(folder)} rev-parse --absolute-git-dir; echo {m.sep}; "
                         f"cd {shlex.quote(posixpath.dirname(main))} && {ENV} git rev-parse --show-prefix"), 3)
    return {"root": p[0].strip(), "git_dir": p[1].strip(), "main": p[2].strip() + posixpath.basename(main)}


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
LEFT_OUT = "note: files that git ignores were left out of this PDF for their size"


def ignored(root: str, main: str, then: str) -> str:
    """Shell that gives such files, NUL after each, to the command then, in the repository's top: the paper's folder
    first, without the paper's own PDF. Says LEFT_OUT on stderr when some were too large."""
    globs = " ".join(shlex.quote(f":(top,icase,glob)**/*.{e}") for e in USED)
    perl = (f"my ($in, $own) = splice @ARGV, 0, 2; my @f = <STDIN>; chomp @f; my ($n, $out) = (0, 0); "
            f"for (grep({{ !index $_, $in }} @f), grep({{ index $_, $in }} @f)) {{ "
            f"next if $_ eq $own; my $s = (stat)[7]; next if !-f _; "
            f"if ($s > {USED_FILE} || $n + $s > {USED_ALL}) {{ $out = 1; next }} $n += $s; print qq(./$_\\0) }} "
            f"print STDERR qq({LEFT_OUT}\\n) if $out")
    folder = posixpath.dirname(main)
    return (f"(cd {shlex.quote(root)} && {ENV} git ls-files -z -o -i --exclude-standard -- {globs} | "
            f"perl -0 -e {shlex.quote(perl)} -- {shlex.quote(folder and folder + '/')} "
            f"{shlex.quote(posixpath.splitext(main)[0] + '.pdf')} | {then})")


def plan(ssh: SshMaster, folder: str, main: str, version: str, against: str | None, s: LatexSettings) -> dict:
    """What to build: {pdf (where it is kept), cached, script}. against None: version's own PDF; otherwise
    latexdiff from `against` to `version` ("" = the files now)."""
    w = where(ssh, folder, main)
    cache = posixpath.join(w["git_dir"], "hpc-hub", "pdf")
    new_commit, new_tree = tree_of(ssh, folder, version)
    old_commit, old_tree = tree_of(ssh, folder, against) if against is not None else ("", "")
    # what else makes the PDF another one: with the files' contents, as a figure can change and keep its size and time
    seen = "" if version else run(ssh, ignored(w["root"], w["main"], "xargs -0 cksum 2>/dev/null") + " | cksum")
    how = hashlib.sha256("\0".join((w["main"], s.engine, s.setup, seen)).encode()).hexdigest()[:12]
    key = (f"diff-{old_tree[:12]}-{new_tree[:12]}" if against is not None else new_tree[:16]) + f"-{how}"
    pdf = posixpath.join(cache, key + ".pdf")
    if ssh.run(f"test -s {shlex.quote(pdf)}", timeout=30).returncode == 0:
        return {"pdf": pdf, "cached": True, "script": "", "clean": ""}
    root, gd = shlex.quote(w["root"]), w["git_dir"]
    new_wt, old_wt = posixpath.join(gd, "hpc-hub", f"wt-{key}"), posixpath.join(gd, "hpc-hub", f"wt-{key}-old")
    main_dir, main_name = posixpath.split(w["main"])
    plain = LatexSettings(engine=s.engine)
    if against is None:
        tex, base = main_name, posixpath.splitext(main_name)[0]
        prep = ""
    else:
        tex, base = "hpc-hub-diff.tex", "hpc-hub-diff"
        old_main, new_main = posixpath.join(old_wt, w["main"]), posixpath.join(new_wt, w["main"])
        prep = (f"{{ command -v latexdiff >/dev/null 2>&1 || exit {NO_LATEXDIFF}; }} && "
                f"{_private(root, old_wt, old_commit)} && "
                f"rm -f {tex} && "
                f"latexdiff --flatten {shlex.quote(old_main)} {shlex.quote(new_main)} > {tex} && ")
    build = latex.build_script(posixpath.join(new_wt, main_dir, tex), plain, note_made=False)  # cd there && ...
    work = posixpath.join(new_wt, main_dir)
    clean = (f"cd / ; git -C {root} worktree remove --force {shlex.quote(new_wt)} >/dev/null 2>&1; "
             f"git -C {root} worktree remove --force {shlex.quote(old_wt)} >/dev/null 2>&1; "
             f"rm -rf {shlex.quote(new_wt)} {shlex.quote(old_wt)}; git -C {root} worktree prune")
    body = (f"export {ENV}; trap {shlex.quote(clean)} EXIT; mkdir -p {shlex.quote(cache)} && "
            f"rm -rf {shlex.quote(new_wt)} {shlex.quote(old_wt)} && "
            # one left by a build that was cut off: a build takes 15 minutes at the most
            f"{{ find {shlex.quote(posixpath.join(gd, 'hpc-hub'))} -maxdepth 1 -type d -name 'wt-*' -mmin +60 "
            f"-exec rm -rf {{}} + ; git -C {root} worktree prune; "
            f"{_private(root, new_wt, new_commit)}; }} && "
            + ("" if version else f"{{ {ignored(w['root'], w['main'], 'tar -chf - --null -T - 2>/dev/null')} | "
               f"tar -C {shlex.quote(new_wt)} -xf - 2>/dev/null; "
               f"{ignored(w['root'], w['main'], f'perl -0 -ne {shlex.quote(MODES)} -- {shlex.quote(new_wt)}')}; "
               "} 2>&1 | sort -u; ")
            + f"{box.folder_in(new_wt, main_dir)} && {prep}{build} && "
            f"cp {shlex.quote(posixpath.join(work, base + '.pdf'))} {shlex.quote(pdf)} && "
            f"{{ cp {shlex.quote(posixpath.join(work, base + '.synctex.gz'))} "
            f"{shlex.quote(pdf[:-4] + '.synctex.gz')} 2>/dev/null; true; }}")
    return {"pdf": pdf, "cached": False, "script": latex.with_setup(body, s.setup), "clean": f"export {ENV}; {clean}"}


def _private(root: str, folder: str, commit: str) -> str:
    """Shell that puts a commit in a new folder that only you can enter. With chmod: a file system with access lists
    (GPFS) doesn't go by umask."""
    q = shlex.quote(folder)
    return f"mkdir {q} && chmod 700 {q} && git -C {root} worktree add -f --detach -q {q} {shlex.quote(commit)}"


def explain(code: int, output: str, cluster: str, diff: bool) -> Text:
    said = _explain(code, output, cluster, diff)
    return t("backend.latex.versionPdf.leftOut", error=said) if LEFT_OUT in output else said


def _explain(code: int, output: str, cluster: str, diff: bool) -> Text:
    if code == NO_LATEXDIFF:
        return t("backend.latex.versionPdf.noLatexdiff", cluster=cluster)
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

