"""The build (and the PDF of any version, pdfdiff) reads your own latexmkrc but not one in the paper's repository,
and runs TeX with shell escape off. Runs the real latexmk and pdflatex when the machine has them."""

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
PAPER = ("\\documentclass{article}\n\\begin{document}\nHello.\n\\immediate\\write18{touch MARK_shell}\n"
         "\\end{document}\n")


def paper(tmp_path, rc_name=".latexmkrc"):
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / "main.tex").write_text(PAPER)
    (folder / rc_name).write_text(f'system("touch {tmp_path}/MARK_rc");\n')
    return folder


def run(script, home, path=None):
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
           "XDG_CACHE_HOME": str(home / ".cache")}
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
    assert not (tmp_path / "MARK_rc").exists(), "the repository's latexmkrc was read"
    assert not (folder / "MARK_shell").exists(), "shell escape was on"


@needs_tex
def test_your_own_latexmkrc_still_counts_unless_the_repository_has_it(tmp_path):
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    (home / ".latexmkrc").write_text(f'system("touch {tmp_path}/MINE_home");\n')
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home)
    assert res.returncode == 0, res.stderr[-2000:]
    assert (tmp_path / "MINE_home").exists() and not (tmp_path / "MARK_rc").exists()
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
    assert not (folder / "MARK_shell").exists()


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
    assert not (tmp_path / "MARK_rc").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for latexmk")
def test_the_build_says_a_repositorys_latexmkrc_is_not_used(tmp_path):
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "latexmk").write_text("#!/bin/sh\nexit 0\n")
    (bin_ / "latexmk").chmod(0o755)
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home, f"{bin_}{os.pathsep}/usr/bin:/bin")
    assert "latexmkrc" in res.stdout and "~/.latexmkrc" in res.stdout
    (folder / ".latexmkrc").unlink()
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home, f"{bin_}{os.pathsep}/usr/bin:/bin")
    assert "latexmkrc" not in res.stdout


def fake_lualatex(tmp_path, lets_lua_write_anywhere):
    """lualatex -ini runs the probe's Lua, which prints when it could write next to its folder: an old LuaTeX ran
    io.open on any path, whatever openout_any said."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(parents=True)
    said = 'echo hpc-hub-lua-wrote; ' if lets_lua_write_anywhere else ''
    (bin_ / "lualatex").write_text(f'#!/bin/sh\ncase "$*" in *-ini*) {said}exit 0;; esac\nexit 0\n')
    (bin_ / "lualatex").chmod(0o755)
    return f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin"


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for lualatex")
@pytest.mark.parametrize("old", [True, False])
def test_a_luatex_that_lets_lua_write_anywhere_is_named_in_the_build(tmp_path, old):
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings(engine="lualatex")), home,
              fake_lualatex(tmp_path, old))
    assert ("warning: this TeX Live's LuaTeX" in res.stdout) == old, res.stdout + res.stderr
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home, fake_lualatex(tmp_path / "x", True))
    assert "LuaTeX" not in res.stdout  # only the lualatex engine is asked


@pytest.mark.skipif(not (HAS_TEX and shutil.which("lualatex")), reason="needs lualatex")
def test_this_tex_lives_luatex_keeps_lua_in_the_folder(tmp_path):
    folder, home = paper(tmp_path), tmp_path / "home"
    home.mkdir()
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings(engine="lualatex")), home)
    assert res.returncode == 0 and (folder / "main.pdf").exists(), res.stdout[-2000:] + res.stderr[-2000:]
    assert "warning: this TeX Live's LuaTeX" not in res.stdout
    assert not list(home.glob("**/hpc-hub-lua-probe")) and (home / ".cache" / "hpc-hub" / "lua-probe" / "w").is_dir()
    # the probe itself, where Lua may write anywhere (as an old LuaTeX let it): it says so, and leaves no file
    env = {**os.environ, "HOME": str(home), "XDG_CACHE_HOME": str(home / ".cache"), "openout_any": "a"}
    res = subprocess.run(["bash", "-c", build.LUA_PROBE], capture_output=True, text=True, env=env, timeout=120)
    assert "warning: this TeX Live's LuaTeX" in res.stdout and not list(home.glob("**/hpc-hub-lua-probe"))


COPIES = ("\\documentclass{{article}}\n\\newread\\from \\newwrite\\to\n"
          "\\immediate\\openin\\from={src}\n\\immediate\\openout\\to=copied.tex\n\\endlinechar=-1\n"
          "\\loop\\unless\\ifeof\\from \\readline\\from to\\line \\immediate\\write\\to{{\\line}}\\repeat\n"
          "\\immediate\\closeout\\to\n\\begin{{document}}\nHello.\n\\end{{document}}\n")


@needs_tex
@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("latexmk", [True, False])
def test_commit_all_leaves_out_what_the_last_build_wrote(tmp_path, first, latexmk):
    from hpc_hub.latex import git
    home = tmp_path / "home"
    home.mkdir()
    (home / ".netrc").write_text("machine example.org login jdoe password s3cret\n")
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / "main.tex").write_text(COPIES.format(src=home / ".netrc"))
    (folder / "refs.bib").write_text("@misc{a, title={A}}\n")
    for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True)
    if not first:
        subprocess.run(["git", "-C", str(folder), "add", "refs.bib"], check=True)
        subprocess.run(["git", "-C", str(folder), "commit", "-qm", "refs"], check=True)
    path = None
    if not latexmk:  # the engine by hand: it keeps a list of what it wrote too
        bin_ = tmp_path / "bin"
        bin_.mkdir()
        for tool in ("pdflatex", "bibtex", "kpsewhich"):
            (bin_ / tool).symlink_to(shutil.which(tool))
        path = f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin"
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home, path)
    assert "s3cret" in (folder / "copied.tex").read_text(), res.stdout[-2000:] + res.stderr[-2000:]
    out = git.commit_all(LocalShell(), str(folder), "paper")
    files = subprocess.run(["git", "-C", str(folder), "ls-files"], capture_output=True, text=True).stdout.split()
    assert "main.tex" in files and "refs.bib" in files and "main.pdf" in files
    assert "copied.tex" not in files and git.left_out(out) == ["copied.tex"]
    status = subprocess.run(["git", "-C", str(folder), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert "?? copied.tex" in status  # still there, for you to add on purpose
