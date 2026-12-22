"""PDFs of other versions, built in a throwaway worktree under .git so your files are never touched."""

import hashlib
import posixpath
import re
import shlex

from ..core.config import LatexSettings
from ..core.ssh import SshMaster
from ..core.text import Text, t
from . import box, saved
from . import build as latex
from .git import ENV, GitError
from .git_shell import g, marks, rev, run

NO_LATEXDIFF = 7  # the script's exit code when latexdiff is missing
# files a paper may use though git ignores them (figures a script makes), at most this much of them
USED = ("pdf", "png", "jpg", "jpeg", "eps", "mps", "tex", "tikz", "pgf", "bib", "bst", "sty", "cls", "csv",
        "dat", "txt")
USED_FILE, USED_ALL = 50_000_000, 500_000_000
USED_COUNT = 3000  # making new files is what takes the time: 20,000 took 20 to 130 s on GPFS
# the names of the PDFs kept in the shared folder "pdf" before each person got a folder
OLD_NAME = r"^(?:diff-[0-9a-f]{12}-[0-9a-f]{12}|[0-9a-f]{16})(?:-[0-9a-f]{12})?\.(?:pdf|synctex\.gz)$"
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
    """Shell that is true once path is a folder of yours that only you can enter: a kept PDF can hold what git
    ignores, from files or folders that others can't read. A folder of somebody else's, or a link, is not taken.
    With chmod: a file system with access lists (GPFS) doesn't go by the mode asked for."""
    q = shlex.quote(path)
    return (f"{{ mkdir -p {shlex.quote(posixpath.dirname(path))} && {{ mkdir -m 700 {q} 2>/dev/null; "
            f"[ ! -L {q} ] && [ -d {q} ] && [ -O {q} ] && chmod 700 {q}; }}; }}")


def _kept(ssh: SshMaster, cache: str, pdf: str) -> bool:
    """Is this PDF there already? Makes its folder first, and clears yours from the shared folder of before."""
    old, q = shlex.quote(posixpath.join(posixpath.dirname(cache), "pdf")), shlex.quote(cache)
    said = ssh.run(f"[ -L {old} ] || [ ! -d {old} ] || perl -e {shlex.quote(OLD_GO)} -- {old}; "
                   f"if {_own_folder(cache)}; then if test -s {shlex.quote(pdf)}; then echo kept; fi; "
                   f"elif [ -L {q} ] || {{ [ -e {q} ] && [ ! -O {q} ]; }}; then echo taken; fi", timeout=30).stdout
    if "taken" in said.split():
        raise GitError(t("backend.latex.versionPdf.folderTaken", path=cache))
    return "kept" in said.split()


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


def ignored(root: str, main: str, then: str) -> str:
    """Shell that gives such files, NUL after each, to the command then, in the repository's top: the paper's folder
    first, without the paper's own PDF. Says LEFT_OUT on stderr when some were too large or too many."""
    globs = " ".join(shlex.quote(f":(top,icase,glob)**/*.{e}") for e in USED)
    perl = (f"my ($in, $own) = splice @ARGV, 0, 2; my @f = <STDIN>; chomp @f; my ($n, $c, $out) = (0, 0, 0); "
            f"for (grep({{ !index $_, $in }} @f), grep({{ index $_, $in }} @f)) {{ "
            f"next if $_ eq $own; my $s = (stat)[7]; next if !-f _; "
            f"if ($s > {USED_FILE} || $n + $s > {USED_ALL} || $c >= {USED_COUNT}) {{ $out = 1; next }} "
            f"$n += $s; ++$c; print qq(./$_\\0) }} "
            f"print STDERR qq({LEFT_OUT}\\n) if $out")
    folder = posixpath.dirname(main)
    return (f"(cd {shlex.quote(root)} && {ENV} git ls-files -z -o -i --exclude-standard -- {globs} | "
            f"perl -0 -e {shlex.quote(perl)} -- {shlex.quote(folder and folder + '/')} "
            f"{shlex.quote(posixpath.splitext(main)[0] + '.pdf')} | {then})")


def plan(ssh: SshMaster, folder: str, main: str, version: str, against: str | None, s: LatexSettings) -> dict:
    """What to build: {pdf (where it is kept), cached, script}. against None: version's own PDF; otherwise
    latexdiff from `against` to `version` ("" = the files now)."""
    w = where(ssh, folder, main)
    cache = posixpath.join(w["git_dir"], "hpc-hub", "pdf-" + re.sub(r"[^\w.-]", "_", w["login"]))
    new_commit, new_tree = tree_of(ssh, folder, version)
    old_commit, old_tree = tree_of(ssh, folder, against) if against is not None else ("", "")
    # what else makes the PDF another one: with the files' contents, as a figure can change and keep its size and time
    seen = "" if version else run(ssh, ignored(w["root"], w["main"], "xargs -0 cksum 2>/dev/null") + " | cksum")
    how = hashlib.sha256("\0".join((w["main"], s.engine, s.setup, seen)).encode()).hexdigest()[:12]
    key = (f"diff-{old_tree[:12]}-{new_tree[:12]}" if against is not None else new_tree[:16]) + f"-{how}"
    pdf = posixpath.join(cache, key + ".pdf")
    if _kept(ssh, cache, pdf):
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
    body = (f"export {ENV}; trap {shlex.quote(clean)} EXIT; {_own_folder(cache)} && "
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

