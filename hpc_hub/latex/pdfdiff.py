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


def ignored(root: str, main: str, then: str) -> str:
    """Shell that lists such files from the repository's top, NUL after each, but for the paper's own PDF. then: Perl
    for each, $_ its path and @s its stat."""
    globs = " ".join(shlex.quote(f":(top,icase,glob)**/*.{e}") for e in USED)
    perl = (f"chomp; next if $_ eq $ENV{{OWN}}; my @s = stat; next if !-f _ || $s[7] > {USED_FILE} || "
            f"($n += $s[7]) > {USED_ALL}; {then}")
    return (f"(cd {shlex.quote(root)} && {ENV} git ls-files -z -o -i --exclude-standard -- {globs} | "
            f"OWN={shlex.quote(posixpath.splitext(main)[0] + '.pdf')} perl -0 -ne {shlex.quote(perl)})")


def plan(ssh: SshMaster, folder: str, main: str, version: str, against: str | None, s: LatexSettings) -> dict:
    """What to build: {pdf (where it is kept), cached, script}. against None: version's own PDF; otherwise
    latexdiff from `against` to `version` ("" = the files now)."""
    w = where(ssh, folder, main)
    cache = posixpath.join(w["git_dir"], "hpc-hub", "pdf")
    new_commit, new_tree = tree_of(ssh, folder, version)
    old_commit, old_tree = tree_of(ssh, folder, against) if against is not None else ("", "")
    # what else makes the PDF another one
    seen = "" if version else run(ssh, ignored(w["root"], w["main"], 'print "$_ $s[7] $s[9]\\0"') + " | cksum")
    how = hashlib.sha256("\0".join((w["main"], s.engine, s.setup, seen)).encode()).hexdigest()[:12]
    key = (f"diff-{old_tree[:12]}-{new_tree[:12]}" if against is not None else new_tree[:16]) + f"-{how}"
    pdf = posixpath.join(cache, key + ".pdf")
    if ssh.run(f"test -s {shlex.quote(pdf)}", timeout=30).returncode == 0:
        return {"pdf": pdf, "cached": True, "script": ""}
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
                f"git -C {root} worktree add -f --detach -q {shlex.quote(old_wt)} {shlex.quote(old_commit)} && "
                f"rm -f {tex} && "
                f"latexdiff --flatten {shlex.quote(old_main)} {shlex.quote(new_main)} > {tex} && ")
    build = latex.build_script(posixpath.join(new_wt, main_dir, tex), plain, note_made=False)  # cd there && ...
    work = posixpath.join(new_wt, main_dir)
    clean = (f"cd / ; git -C {root} worktree remove --force {shlex.quote(new_wt)} >/dev/null 2>&1; "
             f"git -C {root} worktree remove --force {shlex.quote(old_wt)} >/dev/null 2>&1; "
             f"rm -rf {shlex.quote(new_wt)} {shlex.quote(old_wt)}; git -C {root} worktree prune")
    body = (f"export {ENV}; trap {shlex.quote(clean)} EXIT; mkdir -p {shlex.quote(cache)} && "
            f"rm -rf {shlex.quote(new_wt)} {shlex.quote(old_wt)} && "
            f"git -C {root} worktree add -f --detach -q {shlex.quote(new_wt)} {shlex.quote(new_commit)} && "
            + ("" if version else f"{{ {ignored(w['root'], w['main'], 'print qq($_\\0)')} | "
               f"tar -C {root} -chf - --null -T - | tar -C {shlex.quote(new_wt)} -xf -; }} 2>/dev/null; ")
            + f"{box.folder_in(new_wt, main_dir)} && {prep}{build} && "
            f"cp {shlex.quote(posixpath.join(work, base + '.pdf'))} {shlex.quote(pdf)} && "
            f"{{ cp {shlex.quote(posixpath.join(work, base + '.synctex.gz'))} "
            f"{shlex.quote(pdf[:-4] + '.synctex.gz')} 2>/dev/null; true; }}")
    return {"pdf": pdf, "cached": False, "script": latex.with_setup(body, s.setup)}


def explain(code: int, output: str, cluster: str, diff: bool) -> Text:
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

