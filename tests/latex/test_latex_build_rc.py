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
    out = git.commit_all(LocalShell(), str(folder), "paper", str(folder / "main.tex"))
    files = subprocess.run(["git", "-C", str(folder), "ls-files"], capture_output=True, text=True).stdout.split()
    assert "main.tex" in files and "refs.bib" in files and "main.pdf" in files
    assert "copied.tex" not in files and git.left_out(out) == ["copied.tex"]
    status = subprocess.run(["git", "-C", str(folder), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert "?? copied.tex" in status  # still there, for you to add on purpose


def repo_with_edits(tmp_path):
    """A paper with main.tex, sec/a.tex and refs.bib committed, then each one changed and new.tex added."""
    folder = tmp_path / "paper"
    (folder / "sec").mkdir(parents=True)
    for name in ("main.tex", "sec/a.tex", "refs.bib"):
        (folder / name).write_text("v1\n")
    for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"],
                 ["add", "-A"], ["commit", "-qm", "first"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True)
    for name in ("main.tex", "sec/a.tex", "refs.bib"):
        (folder / name).write_text("v2: your edit\n")
    (folder / "new.tex").write_text("new\n")
    return folder


def committed(folder):
    return set(subprocess.run(["git", "-C", str(folder), "show", "--name-only", "--format=", "HEAD"],
                              capture_output=True, text=True).stdout.split())


EDITS = {"main.tex", "sec/a.tex", "refs.bib", "new.tex"}


@pytest.mark.parametrize("fls", [
    "OUTPUT main.tex\n",                      # a source of the paper named as written
    "OUTPUT {folder}/main.tex\n",
    "PWD .\nOUTPUT main.tex\nOUTPUT sec/a.tex\n",
    "PWD {folder}\nOUTPUT *.tex\n",           # names that git would read as patterns
    "PWD .\nOUTPUT *.tex\n",
    "OUTPUT *\n",
    "OUTPUT :(top)sec/a.tex\nOUTPUT :/\n",
])
@pytest.mark.parametrize("where", ["main.fls", "evil.fls", "sec/x.fls"])
def test_what_the_build_lists_never_keeps_your_edits_out_of_a_commit(tmp_path, fls, where):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    (folder / where).write_text(fls.format(folder=folder))
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert EDITS <= committed(folder), out
    assert git.left_out(out) == []


def test_a_list_the_repository_tracks_is_not_the_builds(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    (folder / "made.tex").write_text("made by the build\n")
    (folder / "main.fls").write_text(f"PWD {folder}\nINPUT main.tex\nOUTPUT made.tex\n")
    subprocess.run(["git", "-C", str(folder), "add", "-f", "main.fls"], check=True)
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert EDITS | {"made.tex"} <= committed(folder) and git.left_out(out) == []


def test_only_the_main_files_own_list_counts(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    (folder / "made.tex").write_text("made by the build\n")
    (folder / "other.fls").write_text(f"PWD {folder}\nOUTPUT made.tex\n")
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert "made.tex" in committed(folder) and git.left_out(out) == []
    (folder / "made2.tex").write_text("made by the build\n")
    (folder / "main.tex").write_text("v3: another edit\n")
    (folder / "main.fls").write_text(f"PWD {folder}\nINPUT main.tex\nOUTPUT made2.tex\nOUTPUT main.aux\n")
    out = git.commit_all(LocalShell(), str(folder), "more", str(folder / "main.tex"))
    assert "made2.tex" not in committed(folder) and git.left_out(out) == ["made2.tex"]
    out = git.commit_all(LocalShell(), str(folder), "no main", "")  # no main file given: nothing is left out
    assert "made2.tex" in committed(folder) and git.left_out(out) == []


WRITES_A_LIST = ("\\documentclass{{article}}\n\\newwrite\\to\n\\immediate\\openout\\to={name}\n"
                 "\\immediate\\write\\to{{PWD .}}\\immediate\\write\\to{{OUTPUT *.tex}}\n"
                 "\\immediate\\write\\to{{OUTPUT notes.tex}}\\immediate\\closeout\\to\n"
                 "\\begin{{document}}\nHello.\n\\end{{document}}\n")


@needs_tex
@pytest.mark.parametrize("latexmk", [True, False])
def test_a_document_that_writes_its_own_list_keeps_nothing_of_yours_out(tmp_path, latexmk):
    from hpc_hub.latex import git
    home = tmp_path / "home"
    home.mkdir()
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / "main.tex").write_text(WRITES_A_LIST.format(name="evil.fls"))
    (folder / "notes.tex").write_text("v1\n")
    for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"],
                 ["add", "-A"], ["commit", "-qm", "first"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True)
    (folder / "notes.tex").write_text("v2: your edit\n")
    path = None
    if not latexmk:
        bin_ = tmp_path / "bin"
        bin_.mkdir()
        for tool in ("pdflatex", "bibtex", "kpsewhich"):
            (bin_ / tool).symlink_to(shutil.which(tool))
        path = f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin"
    res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home, path)
    assert (folder / "evil.fls").exists(), res.stdout[-2000:] + res.stderr[-2000:]
    out = git.commit_all(LocalShell(), str(folder), "paper", str(folder / "main.tex"))
    assert {"notes.tex", "main.pdf"} <= committed(folder) and git.left_out(out) == []


def new_paper(tmp_path, main):
    """A repository with main.tex and refs.bib in it, not committed yet, and a home with a private file."""
    home, folder = tmp_path / "home", tmp_path / "paper"
    home.mkdir()
    folder.mkdir()
    (home / ".netrc").write_text("machine example.org login jdoe password s3cret\n")
    (folder / "main.tex").write_text(main.replace("SRC", str(home / ".netrc")))
    (folder / "refs.bib").write_text("@misc{a, title={A}}\n")
    for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True)
    return home, folder


COPY = ("\\immediate\\openin\\from=SRC\n\\immediate\\openout\\to=NAME\n\\begingroup\\endlinechar=-1\n"
        "\\loop\\unless\\ifeof\\from \\readline\\from to\\line \\immediate\\write\\to{\\line}\\repeat\n"
        "\\endgroup\\immediate\\closeout\\to\\immediate\\closein\\from\n")
HEAD = "\\documentclass{article}\n\\newread\\from \\newwrite\\to \\newread\\again\n"
BODY = "\\begin{document}\nHello.\n\\end{document}\n"
MADE = {
    "read again": ("copied.tex", HEAD + COPY.replace("NAME", "copied.tex")
                   + "\\immediate\\openin\\again=copied.tex \\immediate\\closein\\again\n" + BODY),
    "made only once": ("copied.tex", HEAD + "\\IfFileExists{copied.tex}{}{" + COPY.replace(
        "NAME", "copied.tex").replace("\\readline\\from to\\line", "\\read\\from to\\line")
                       + "}\n" + BODY.replace("Hello.", "\\label{a}\\ref{a}")),
    "named .pdf": ("copied.pdf", HEAD + COPY.replace("NAME", "copied.pdf") + BODY),
    "a package it loads": ("my.sty", "\\begin{filecontents*}{my.sty}\n\\ProvidesPackage{my}% s3cret\n"
                           "\\end{filecontents*}\n\\documentclass{article}\n\\usepackage{my}\n" + BODY),
}


@needs_tex
@pytest.mark.parametrize("how", MADE)
def test_a_file_the_build_made_stays_out_however_it_was_made(tmp_path, how):
    from hpc_hub.latex import git
    name, main = MADE[how]
    home, folder = new_paper(tmp_path, main)
    for _ in range(2):  # the second build finds the file there
        res = run(build.build_script(str(folder / "main.tex"), LatexSettings()), home)
        assert "s3cret" in (folder / name).read_text(), res.stdout[-2000:] + res.stderr[-2000:]
    assert res.returncode == 0 and (folder / "main.pdf").exists(), res.stdout[-2000:]
    out = git.commit_all(LocalShell(), str(folder), "paper", str(folder / "main.tex"))
    assert {"main.tex", "refs.bib", "main.pdf"} <= committed(folder)
    assert name not in committed(folder) and git.left_out(out) == [name]


def builds(folder, does, main="main.tex"):
    """Build main with a latexmk that only runs `does`; the result."""
    if sys.platform == "win32":
        pytest.skip("a shell script stands in for latexmk")
    bin_ = folder.parent / "fake"
    bin_.mkdir(exist_ok=True)
    (bin_ / "latexmk").write_text(f"#!/bin/sh\n{does}\n")
    (bin_ / "latexmk").chmod(0o755)
    return run(build.build_script(str(folder / main), LatexSettings()), folder.parent,
               f"{bin_}{os.pathsep}{os.environ['PATH']}")


def test_the_build_keeps_its_exit_code_and_its_output(tmp_path):
    folder = repo_with_edits(tmp_path)
    res = builds(folder, "echo said; exit 12")
    assert res.returncode == 12 and res.stdout == "said\n" and res.stderr == ""
    assert builds(folder, "exit 0").returncode == 0
    plain = tmp_path / "plain"  # not a repository
    plain.mkdir()
    res = builds(plain, "echo said; exit 12")
    assert res.returncode == 12 and res.stdout == "said\n" and res.stderr == ""


def test_what_was_there_before_a_build_is_yours(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    odd = ["a b.tex", "-x.tex", "$(touch HACKED).tex", "q\"uote.tex", "back\\slash.tex", "two\nlines.tex", "*.tex"]
    builds(folder, "echo x > made.tex; echo x > sec/made.tex; echo x > main.pdf; echo x > other.pdf")
    (folder / "later.tex").write_text("written after the build\n")
    builds(folder, "echo x >> later.tex; echo x >> new.tex; printf x > 'new\nname.tex'; printf x > '*.bib'")
    for name in odd:
        (folder / name).write_text("yours\n")
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert sorted(git.left_out(out)) == sorted(["made.tex", "sec/made.tex", "other.pdf", "new\nname.tex", "*.bib"])
    left = subprocess.run(["git", "-C", str(folder), "ls-files", "-o", "-z"], capture_output=True, text=True).stdout
    assert sorted(left.split("\0")[:-1]) == sorted(git.left_out(out))  # everything else is in the commit
    assert not (folder / "HACKED").exists()


def test_a_paper_in_a_folder_of_the_repository(tmp_path):
    from hpc_hub.latex import git
    top = repo_with_edits(tmp_path)
    folder = top / "my paper"
    folder.mkdir()
    (folder / "main.tex").write_text("x\n")
    builds(folder, "echo x > made.tex; echo x > main.pdf")
    (folder / "main.fls").write_text("OUTPUT ./listed.tex\nOUTPUT " + str(folder) + "/full.tex\n")
    (folder / "listed.tex").write_text("x\n")
    (folder / "full.tex").write_text("x\n")
    out = git.commit_all(LocalShell(), str(folder), "paper", str(folder / "main.tex"))
    assert sorted(git.left_out(out)) == ["full.tex", "listed.tex", "made.tex"]
    files = subprocess.run(["git", "-C", str(top), "ls-files", "-z"], capture_output=True, text=True).stdout.split("\0")
    assert "my paper/main.tex" in files and "my paper/main.pdf" in files and "my paper/made.tex" not in files


def test_a_made_file_like_one_you_deleted_stays_out_too(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    (folder / "long.tex").write_text("".join(f"line {i}\n" for i in range(50)))
    subprocess.run(["git", "-C", str(folder), "add", "long.tex"], check=True)
    subprocess.run(["git", "-C", str(folder), "commit", "-qm", "long", "--", "long.tex"], check=True)
    builds(folder, "cp long.tex made.tex")
    (folder / "long.tex").unlink()  # git would call the two a rename
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert git.left_out(out) == ["made.tex"]


def test_a_made_file_you_added_yourself_is_committed(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    builds(folder, "echo x > made.tex")
    subprocess.run(["git", "-C", str(folder), "add", "made.tex"], check=True)
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert git.left_out(out) == [] and "made.tex" in committed(folder)


def test_when_only_made_files_are_left_nothing_is_committed_and_they_are_named(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    builds(folder, "echo x > made.tex")
    first = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert git.committed(first) and git.left_out(first) == ["made.tex"]
    out = git.commit_all(LocalShell(), str(folder), "again", str(folder / "main.tex"))
    assert not git.committed(out) and git.left_out(out) == ["made.tex"]
    log = subprocess.run(["git", "-C", str(folder), "log", "--format=%s"], capture_output=True, text=True).stdout
    assert log.split() == ["edits", "first"]
    (folder / "made.tex").unlink()
    with pytest.raises(git.GitError):  # no change at all is still git's own answer
        git.commit_all(LocalShell(), str(folder), "again", str(folder / "main.tex"))


def test_a_merge_with_only_made_files_left_is_still_committed(tmp_path):
    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)

    def g(*args):
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)
    g("add", "-A")
    g("commit", "-qm", "edits")
    g("checkout", "-qb", "other", "HEAD~1")
    g("commit", "-q", "--allow-empty", "-m", "other")
    g("merge", "--no-commit", "--no-ff", "-s", "ours", "-")
    builds(folder, "echo x > made.tex")
    out = git.commit_all(LocalShell(), str(folder), "merged", str(folder / "main.tex"))
    assert git.committed(out) and git.left_out(out) == ["made.tex"]


def test_a_very_long_list_from_the_build_takes_no_time(tmp_path):
    import time

    from hpc_hub.latex import git
    folder = repo_with_edits(tmp_path)
    (folder / "made.tex").write_text("x\n")
    (folder / "main.fls").write_text("OUTPUT made.tex\n" + "".join(f"OUTPUT f{i}.tex\n" for i in range(200_000)))
    start = time.monotonic()
    out = git.commit_all(LocalShell(), str(folder), "edits", str(folder / "main.tex"))
    assert EDITS <= committed(folder) and git.left_out(out) == ["made.tex"]
    assert time.monotonic() - start < 30


@pytest.fixture
def git_api(monkeypatch):
    from types import SimpleNamespace

    from hpc_hub.api.methods.latex import git as api
    monkeypatch.setattr(api, "hub", lambda: SimpleNamespace(connected=lambda c: SimpleNamespace(ssh=LocalShell())))
    return api


def test_a_split_commit_takes_the_files_named_last(tmp_path, git_api):
    folder = repo_with_edits(tmp_path)
    builds(folder, "echo x > made.tex; echo x > made2.tex")
    main = str(folder / "main.tex")
    got = git_api.git_commit_split("wulver", str(folder), [
        {"message": "all of yours", "files": sorted(EDITS)}, {"message": "made", "files": ["made.tex"]}], main)
    assert got == {"commits": 2, "left_out": ["made2.tex"]} and committed(folder) == {"made.tex"}


def test_a_split_commit_whose_rest_is_only_made_files_is_no_failure(tmp_path, git_api):
    folder = repo_with_edits(tmp_path)
    builds(folder, "echo x > made.tex")
    main = str(folder / "main.tex")
    got = git_api.git_commit_split("wulver", str(folder), [
        {"message": "all of yours", "files": sorted(EDITS)}, {"message": "the rest", "files": []}], main)
    assert got == {"commits": 1, "left_out": ["made.tex"]} and committed(folder) == EDITS
    got = git_api.git_commit("wulver", str(folder), "again", main)
    assert got["committed"] is False and got["left_out"] == ["made.tex"]
    (folder / "main.tex").write_text("v3\n")
    got = git_api.git_commit("wulver", str(folder), "again", main)
    assert got["committed"] is True and got["left_out"] == ["made.tex"]
