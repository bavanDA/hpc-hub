"""A paper's repository is someone else's: its latexmkrc is Perl that latexmk runs, and TeX's shell escape runs
commands. The build (and the PDF of any version, pdfdiff) reads only your own latexmkrc and never lets TeX run a
command (review of #65, N1). Runs the real latexmk and pdflatex when the machine has them."""

import os
import shutil
import subprocess
import sys

import pytest

from hpc_hub.core.config import LatexSettings
from hpc_hub.latex import build
from tests.helpers import LocalShell

HAS_TEX = bool(shutil.which("latexmk") and shutil.which("pdflatex")) and sys.platform != "win32"
needs_tex = pytest.mark.skipif(not HAS_TEX, reason="needs latexmk and pdflatex")
PAPER = ("\\documentclass{article}\n\\begin{document}\nHello.\n\\immediate\\write18{touch PWNED_shell}\n"
         "\\end{document}\n")


def paper(tmp_path, rc_name=".latexmkrc"):
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / "main.tex").write_text(PAPER)
    (folder / rc_name).write_text(f'system("touch {tmp_path}/PWNED_rc");\n')
    return folder


def run(script, home, path=None):
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    if path is not None:
        env["PATH"] = path
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=300)


def test_the_script_turns_off_the_repositorys_rc_and_shell_escape():
    script = build.build_script("/p/main.tex", LatexSettings())
    assert "-norc" in script and "openout_any=p" in script and "shell_escape=f" in script
    assert "-no-shell-escape" in script.split("else", 1)[1]  # the engine by hand, without latexmk


@needs_tex
@pytest.mark.parametrize("rc_name", [".latexmkrc", "latexmkrc"])
def test_a_repositorys_latexmkrc_does_not_run(tmp_path, rc_name):
    folder, home = paper(tmp_path, rc_name), tmp_path / "home"
    home.mkdir()
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home)
    assert (folder / "main.pdf").exists(), res.stdout[-2000:] + res.stderr[-2000:]
    assert not (tmp_path / "PWNED_rc").exists(), "the repository's latexmkrc ran"
    assert not (folder / "PWNED_shell").exists(), "TeX ran a shell command"


@needs_tex
def test_your_own_latexmkrc_still_counts_unless_the_repository_has_it(tmp_path):
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    (home / ".latexmkrc").write_text(f'system("touch {tmp_path}/MINE_home");\n')
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home)
    assert res.returncode == 0, res.stderr[-2000:]
    assert (tmp_path / "MINE_home").exists() and not (tmp_path / "PWNED_rc").exists()
    # as latexmk itself: $XDG_CONFIG_HOME/latexmk/latexmkrc when there is one, instead of ~/.latexmkrc
    (home / ".config" / "latexmk").mkdir(parents=True)
    (home / ".config" / "latexmk" / "latexmkrc").write_text(f'system("touch {tmp_path}/MINE_xdg");\n')
    (tmp_path / "MINE_home").unlink()
    run(build.build_script(str(folder / "main.tex"), LatexSettings()), home)
    assert (tmp_path / "MINE_xdg").exists() and not (tmp_path / "MINE_home").exists()
    (home / ".config" / "latexmk" / "latexmkrc").unlink()
    # a paper whose repository is your home folder: its tracked ~/.latexmkrc is the repository's, not yours
    subprocess.run(["git", "init", "-q", str(home)], check=True)
    subprocess.run(["git", "-C", str(home), "add", ".latexmkrc"], check=True)
    (tmp_path / "MINE_home").unlink()
    run(build.build_script(str(folder / "main.tex"), LatexSettings()), home)
    assert (tmp_path / "MINE_home").exists()  # paper/ is not in that repository: still yours
    inner = home / "paper"
    shutil.copytree(folder, inner)
    (tmp_path / "MINE_home").unlink()
    run(build.build_script(str(inner / "main.tex"), LatexSettings()), home)
    assert not (tmp_path / "MINE_home").exists(), "a latexmkrc the paper's repository tracks ran"


@needs_tex
def test_without_latexmk_the_engine_runs_without_shell_escape(tmp_path):
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for tool in ("pdflatex", "bibtex", "kpsewhich"):
        if shutil.which(tool):
            (bin_ / tool).symlink_to(shutil.which(tool))
    path = f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin"
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home, path)
    assert (folder / "main.pdf").exists(), res.stdout[-2000:] + res.stderr[-2000:]
    assert not (folder / "PWNED_shell").exists()


@needs_tex
def test_the_pdf_of_a_version_does_not_run_its_latexmkrc(tmp_path):
    from hpc_hub.latex import pdfdiff
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=jdoe", "-c", "user.email=j@example.edu", "commit",
                                                 "-qm", "paper"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)

    class Shell(LocalShell):
        def run(self, command, timeout=60, fast=None):
            return run(command, home)
    p = pdfdiff.plan(Shell(), str(folder), str(folder / "main.tex"), "HEAD", None, LatexSettings())
    res = run(p["script"], home)
    assert res.returncode == 0 and os.path.exists(p["pdf"]), res.stderr[-2000:]
    assert not (tmp_path / "PWNED_rc").exists()
