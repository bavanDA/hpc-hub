"""Papers build with the files they link to, in the paper's folder. Runs the real latexmk and engines when the
machine has them, each time in a made-up home."""

import os
import shutil
import subprocess
import sys

import pytest

from hpc_hub.core.config import LatexSettings
from hpc_hub.latex import build, pdfdiff, saved
from tests.helpers import LocalShell

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the build runs on the cluster, never on Windows")
HAS_TEX = bool(shutil.which("latexmk") and shutil.which("pdflatex"))
needs_tex = pytest.mark.skipif(not HAS_TEX, reason="needs latexmk and pdflatex")
needs_lua = pytest.mark.skipif(not (HAS_TEX and shutil.which("lualatex")), reason="needs lualatex")


def has_box():
    if not (shutil.which("unshare") and shutil.which("mount")):
        return False
    return subprocess.run(["unshare", "-rm", "mount", "-n", "-t", "tmpfs", "none", "/mnt"],
                          capture_output=True).returncode == 0


BOX = has_box()
needs_box = pytest.mark.skipif(not BOX, reason="this machine gives no mount namespace to a plain user")
both = pytest.mark.parametrize("box", [pytest.param(True, marks=needs_box), False], ids=["box", "no box"])

HEAD = "\\documentclass{article}\n\\newwrite\\to\n"
WRITE = "\\immediate\\openout\\to=NAME \\immediate\\write\\to{WRITTEN}\\immediate\\closeout\\to\n"
BODY = "\\begin{document}\nHello.\n\\end{document}\n"


def g(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout


class Paper:
    """A paper in a repository of its own (or in a folder of one), a home and a shared folder beside it."""

    def __init__(self, tmp_path, sub=""):
        self.tmp, self.home, self.shared = tmp_path, tmp_path / "home", tmp_path / "shared"
        self.top = tmp_path / "repo"
        self.folder = self.top / sub if sub else self.top
        for d in (self.home, self.shared, self.folder):
            d.mkdir(parents=True, exist_ok=True)
        (self.shared / "refs.bib").write_text("@misc{a, title={A}, author={B}}\n")
        for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"]):
            g(self.top, *args)
        self.main = self.folder / "main.tex"
        self.main.write_text(HEAD + BODY)

    def link(self, name, to, track=True):
        at = self.folder / name
        at.parent.mkdir(parents=True, exist_ok=True)
        at.symlink_to(to)
        if track:
            g(self.top, "add", str(at))

    def env(self, box=True):
        env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
               "XDG_CACHE_HOME": str(self.home / ".cache"), "GIT_CEILING_DIRECTORIES": str(self.tmp)}
        if not box:
            bin_ = self.tmp / "nobox"
            bin_.mkdir(exist_ok=True)
            (bin_ / "unshare").write_text("#!/bin/sh\nexit 1\n")
            (bin_ / "unshare").chmod(0o755)
            env["PATH"] = f"{bin_}{os.pathsep}{env['PATH']}"
        return env

    def run(self, script, box=True):
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=self.env(box), timeout=300)

    def build(self, box=True, engine="pdf", main=None, setup=""):
        return self.run(build.build_script(str(main or self.main), LatexSettings(engine=engine, setup=setup)), box)

    def stand_in(self, does):
        """A latexmk that only runs `does`, for what needs no TeX."""
        bin_ = self.tmp / "fake"
        bin_.mkdir(exist_ok=True)
        (bin_ / "latexmk").write_text(f"#!/bin/sh\n{does}\n")
        (bin_ / "latexmk").chmod(0o755)
        return f'export PATH="{bin_}:$PATH"'

    def shell(self):
        paper = self

        class Shell(LocalShell):
            def run(self, command, timeout=60, fast=None):
                return paper.run(command)
        return Shell()


@pytest.fixture
def paper(tmp_path):
    return Paper(tmp_path)


@needs_tex
@pytest.mark.parametrize("engine", ["pdf", "xelatex", "lualatex"])
@needs_box
def test_what_a_link_leads_to_outside_can_still_be_read(paper, engine):
    if not shutil.which(engine if engine != "pdf" else "pdflatex"):
        pytest.skip(f"needs {engine}")
    (paper.shared / "figures").mkdir()
    (paper.shared / "figures" / "part.tex").write_text("From the shared folder.\n")
    paper.link("refs.bib", str(paper.shared / "refs.bib"))
    paper.link("figures", "../shared/figures", track=False)
    paper.main.write_text("\\documentclass{article}\\begin{document}\\input{figures/part}\\cite{a}"
                          "\\bibliographystyle{plain}\\bibliography{refs}\\end{document}\n")
    res = paper.build(engine=engine)
    assert res.returncode == 0 and (paper.folder / "main.pdf").exists(), res.stdout[-3000:] + res.stderr[-2000:]
    assert "bibitem{a}" in (paper.folder / "main.bbl").read_text()
    assert "@misc" in (paper.shared / "refs.bib").read_text()


@needs_tex
@both
def test_links_inside_the_paper_and_its_repository_work(tmp_path, box):
    p = Paper(tmp_path, sub="paper")
    (p.top / "chapters").mkdir()
    (p.top / "chapters" / "one.tex").write_text("One.\n")
    (p.folder / "real").mkdir()
    p.link("chapters", "../chapters")
    p.link("same.tex", "real/there.tex")
    p.main.write_text(HEAD + WRITE.replace("NAME", "same.tex")
                      + "\\begin{document}\\include{chapters/one}\\end{document}\n")
    res = p.build(box)
    assert res.returncode == 0, res.stdout[-3000:] + res.stderr
    assert (p.top / "chapters" / "one.aux").exists() and "WRITTEN" in (p.folder / "real/there.tex").read_text()


@needs_tex
@both
def test_a_project_folder_that_is_a_link_builds(paper, box):
    link = paper.tmp / "project"
    link.symlink_to(paper.folder)
    res = paper.build(box, main=link / "main.tex")
    assert res.returncode == 0 and (paper.folder / "main.pdf").exists(), res.stdout[-2000:] + res.stderr


@needs_tex
@needs_box
def test_your_own_output_folders_still_work(paper):
    (paper.home / ".latexmkrc").write_text(f'$aux_dir = "{paper.tmp}/aux files";\n')
    res = paper.build()
    assert res.returncode == 0 and (paper.folder / "main.pdf").exists(), res.stdout[-3000:]
    assert (paper.tmp / "aux files" / "main.aux").exists()


@both
def test_the_build_keeps_its_code_output_and_temporary_files(paper, box):
    code = 'echo said; d=$(mktemp -d) && echo x > "$d/f" && echo tmp-ok; echo x > /dev/null && echo null-ok; exit 12'
    res = paper.build(box, setup=paper.stand_in(code))
    assert res.returncode == 12 and res.stdout.split() == ["said", "tmp-ok", "null-ok"]


def test_the_scripts_hold_no_single_quote():
    from hpc_hub.latex import box
    assert "'" not in box.LINKS + box.BOX + box.GUARD  # each time they are quoted would make it four


def test_the_command_stays_short_enough_to_send(paper):
    import shlex
    script = build.build_script(str(paper.main), LatexSettings(setup="module load texlive", engine="lualatex"))
    script = f"srun --overlap bash -c {shlex.quote(script)}"
    assert len(f"bash -c {shlex.quote(script)}") < 100_000  # one argument is at most 128 KiB on Linux


def commit(paper, message="first"):
    g(paper.top, "add", "-A")
    g(paper.top, "commit", "-qm", message)


@needs_lua
def test_the_pdf_of_a_version_builds_with_lualatex_too(paper):
    commit(paper)
    p = pdfdiff.plan(paper.shell(), str(paper.folder), str(paper.main), "HEAD", None, LatexSettings(engine="lualatex"))
    res = paper.run(p["script"])
    assert res.returncode == 0 and os.path.exists(p["pdf"]), res.stdout[-2000:] + res.stderr[-2000:]


def test_saved_versions_leave_out_what_builds_made(paper):
    commit(paper)
    bare = paper.tmp / "origin.git"
    g(paper.tmp, "init", "-q", "--bare", str(bare))
    g(paper.top, "remote", "add", "origin", str(bare))
    paper.build(setup=paper.stand_in("echo x > made.tex"))
    (paper.folder / "mine.tex").write_text("mine\n")
    saved.setting(paper.shell(), str(paper.folder), "backup")
    now = saved.versions(paper.shell(), str(paper.folder))[0]
    files = g(paper.top, "ls-tree", "-r", "--name-only", now["hash"]).split()
    assert "mine.tex" in files and "main.tex" in files and "made.tex" not in files
    assert "made.tex" not in now["files"]
    paper.main.write_text("changed\n")
    # restoring leaves the made file where it is, and the PDF of "the files now" still has it
    saved.restore(paper.shell(), str(paper.folder), now["hash"])
    assert (paper.folder / "made.tex").exists()
    snap = saved.snapshot(paper.shell(), str(paper.folder), "now")["commit"]
    assert "made.tex" in g(paper.top, "ls-tree", "-r", "--name-only", snap).split()
