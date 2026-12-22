"""A build writes in the paper's folder and nowhere else, wherever the links in it lead; what they lead to can still
be read. Runs the real latexmk and engines when the machine has them, each time in a made-up home."""

import os
import shutil
import subprocess
import sys

import pytest

from hpc_hub.core.config import LatexSettings
from hpc_hub.latex import build, git, pdfdiff, saved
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
        (self.home / "notes").write_text("mine\n")
        (self.shared / "refs.bib").write_text("@misc{a, title={A}, author={B}}\n")
        for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"]):
            g(self.top, *args)
        self.main = self.folder / "main.tex"
        self.main.write_text(HEAD + BODY)

    def writes(self, name):
        self.main.write_text(HEAD + WRITE.replace("NAME", name) + BODY)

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


def told(res):
    """The errors the app shows for this build."""
    return [i["message"] for i in build.issues(res.stdout) if i["level"] == "error"]


@needs_tex
@both
@pytest.mark.parametrize("name, to", [
    ("c.tex", ".git/config"), ("c.tex", ".git/new"), ("d", ".git"), ("a.tex", "b.tex"), ("sec/c.tex", "../.GIT/x")])
def test_a_link_into_gits_folder_stops_the_build_and_is_named(paper, box, name, to):
    if to == "b.tex":  # a chain
        paper.link("b.tex", "sub/../.git/config")
        (paper.folder / "sub").mkdir()
    paper.link(name, to)
    paper.writes("d/config" if name == "d" else name)
    before = (paper.top / ".git" / "config").read_bytes()
    res = paper.build(box)
    assert (paper.top / ".git" / "config").read_bytes() == before and not (paper.top / ".git" / "new").exists()
    assert res.returncode != 0 and not (paper.folder / "main.pdf").exists()
    assert any(name in m and "git's own folder" in m and "Remove" in m for m in told(res)), res.stdout


@needs_tex
@both
@pytest.mark.parametrize("name, to, writes", [
    ("b.tex", "../home/notes", "b.tex"), ("new.tex", "../home/made", "new.tex"), ("d", "../home", "d/notes"),
    ("main.aux", "../home/notes", ""), ("main.log", "../home/notes", ""), ("main.fls", "../home/notes", ""),
    ("main.synctex(busy)", "../home/notes", ""), ("main.fdb_latexmk", "../home/notes", ""),
    ("main.pdf", "../home/notes", ""), ("x.tex", "later/../../home/notes", "x.tex")])
def test_a_build_writes_through_no_link_that_leads_outside(paper, box, name, to, writes):
    paper.link(name, to)
    if writes:
        paper.writes(writes)
    res = paper.build(box)
    assert (paper.home / "notes").read_bytes() == b"mine\n", res.stdout[-2000:]
    assert not (paper.home / "made").exists()
    if not box:
        assert res.returncode != 0
        assert any(name in m and "outside the paper's folder" in m and "copy" in m for m in told(res)), res.stdout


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
def test_a_link_to_a_file_you_cant_write_is_no_reason_to_stop(paper):
    (paper.shared / "refs.bib").chmod(0o444)
    if os.access(paper.shared / "refs.bib", os.W_OK):
        pytest.skip("root writes any file")
    paper.link("refs.bib", str(paper.shared / "refs.bib"))
    paper.link("gone.tex", "../../no/such/folder/x.tex")
    res = paper.build(box=False)
    assert res.returncode == 0, res.stdout[-2000:]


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
def test_a_chain_through_the_repository_is_followed_to_its_end(tmp_path, box):
    p = Paper(tmp_path, sub="paper")
    p.link("up", "..")
    (p.top / "far").symlink_to("../home")
    g(p.top, "add", "far")
    p.writes("up/far/notes")
    res = p.build(box)
    assert (p.home / "notes").read_text() == "mine\n" and res.returncode != 0


@needs_tex
@both
def test_a_link_git_does_not_have_leads_nowhere_beyond_the_folder(tmp_path, box):
    p = Paper(tmp_path, sub="paper")
    (p.top / "script.py").write_text("mine\n")
    p.link("s.tex", "../script.py", track=False)
    p.writes("s.tex")
    p.build(box)
    assert (p.top / "script.py").read_text() == "mine\n"


@needs_tex
@both
@pytest.mark.parametrize("exists", [True, False])
def test_a_link_to_a_hidden_file_of_the_paper_is_not_written_through(paper, box, exists):
    if exists:
        (paper.folder / ".settings").write_text("mine\n")
    paper.link("c.tex", ".settings")
    paper.writes("c.tex")
    paper.build(box)
    assert (paper.folder / ".settings").exists() == exists
    assert not exists or (paper.folder / ".settings").read_text() == "mine\n"


@needs_tex
@both
def test_a_project_folder_that_is_a_link_builds(paper, box):
    link = paper.tmp / "project"
    link.symlink_to(paper.folder)
    res = paper.build(box, main=link / "main.tex")
    assert res.returncode == 0 and (paper.folder / "main.pdf").exists(), res.stdout[-2000:] + res.stderr


@needs_tex
@both
@pytest.mark.parametrize("kind", ["worktree", "submodule", "no repository", "separate folder"])
def test_every_kind_of_repository(paper, box, kind):
    g(paper.top, "add", "-A")
    g(paper.top, "commit", "-qm", "first")
    where, config = paper.tmp / "other", paper.top / ".git" / "config"
    if kind == "worktree":
        g(paper.top, "worktree", "add", "-q", str(where))
    elif kind == "submodule":
        g(paper.tmp, "init", "-q", "outer")
        g(paper.tmp / "outer", "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(paper.top), "sub")
        where, config = paper.tmp / "outer" / "sub", paper.tmp / "outer" / ".git" / "modules" / "sub" / "config"
    elif kind == "separate folder":
        g(paper.tmp, "clone", "-q", "--separate-git-dir", str(where / "data"), str(paper.top), str(where / "x"))
        where, config = where / "x", where / "data" / "config"
    else:
        shutil.copytree(paper.top, where, ignore=shutil.ignore_patterns(".git"))
    res = paper.build(box, main=where / "main.tex")
    assert res.returncode == 0, res.stdout[-2000:] + res.stderr
    if kind == "no repository":
        config = paper.home / "notes"
    before = config.read_text()
    (where / "c.tex").symlink_to(os.path.relpath(config, where))
    dot = (where / ".git").read_text() if (where / ".git").is_file() else ""
    (where / "e.tex").symlink_to(".git")
    (where / "main.tex").write_text(HEAD + WRITE.replace("NAME", "c.tex") + WRITE.replace("NAME", "e.tex") + BODY)
    res = paper.build(box, main=where / "main.tex")
    assert config.read_text() == before and res.returncode != 0
    assert not dot or (where / ".git").read_text() == dot
    assert (where / ".git").is_file() == bool(dot)


@needs_tex
@both
def test_a_repository_inside_the_paper_keeps_its_settings(paper, box):
    g(paper.folder, "init", "-q", "code")
    before = (paper.folder / "code" / ".git" / "config").read_text()
    paper.link("c.tex", "code/.git/config", track=False)
    paper.writes("c.tex")
    res = paper.build(box)
    assert (paper.folder / "code" / ".git" / "config").read_text() == before and res.returncode != 0


@needs_box
def test_a_link_moved_during_the_build_leads_nowhere_new(paper):
    (paper.folder / "s" / "t").mkdir(parents=True)
    paper.link("s/t/l.tex", "../../home/notes")  # inside the paper, until it is moved
    (paper.folder / "home").mkdir()
    setup = paper.stand_in("mv s/t/l.tex s/l.tex; echo WRITTEN > s/l.tex; echo x > made.txt")
    paper.build(setup=setup)
    assert (paper.folder / "made.txt").exists() and (paper.home / "notes").read_text() == "mine\n"


@needs_box
def test_lualatex_changes_no_hidden_file_of_the_folder(paper):
    (paper.folder / ".profile").write_text("mine\n")
    paper.build(engine="lualatex", setup=paper.stand_in("echo WRITTEN > .profile"))
    assert (paper.folder / ".profile").read_text() == "mine\n"


@needs_box
def test_a_link_that_arrives_during_the_build_leads_nowhere(paper):
    setup = paper.stand_in(f"ln -s {paper.home}/notes late.tex; echo WRITTEN > late.tex; echo x > made.txt; "
                           "ln -s .git/config c.tex; echo WRITTEN > c.tex")
    before = (paper.top / ".git" / "config").read_bytes()
    paper.build(setup=setup)
    assert (paper.folder / "made.txt").exists() and (paper.home / "notes").read_bytes() == b"mine\n"
    assert (paper.top / ".git" / "config").read_bytes() == before


@both
def test_a_git_file_that_a_build_makes_is_set_aside(tmp_path, box):
    p = Paper(tmp_path, sub="paper")
    res = p.build(box, engine="lualatex", setup=p.stand_in('echo "gitdir: other" > .git'))
    assert not (p.folder / ".git").exists() and (p.folder / "git-file-from-the-build").exists()
    assert "the build made ./.git" in res.stdout


@needs_lua
def test_without_a_box_the_build_says_what_lua_could_do(paper):
    res = paper.build(box=False, engine="lualatex")
    assert "warning:" in res.stdout and "Lua" in res.stdout and (paper.folder / "main.pdf").exists()
    if BOX:
        assert "warning:" not in paper.build(engine="lualatex").stdout


@needs_tex
@needs_box
def test_your_own_output_folders_still_work(paper):
    (paper.home / ".latexmkrc").write_text(f'$aux_dir = "{paper.tmp}/aux files";\n')
    res = paper.build()
    assert res.returncode == 0 and (paper.folder / "main.pdf").exists(), res.stdout[-3000:]
    assert (paper.tmp / "aux files" / "main.aux").exists()


@needs_box
def test_folders_named_in_the_build_setup_are_written(paper):
    setup = paper.stand_in(f"echo x > {paper.shared}/yes; echo x > {paper.home}/no; exit 0")
    paper.build(setup=setup)
    assert not (paper.shared / "yes").exists() and not (paper.home / "no").exists()
    paper.build(setup=setup + f' && export HPCHUB_BUILD_DIRS="{paper.shared}"')
    assert (paper.shared / "yes").exists() and not (paper.home / "no").exists()


@both
def test_the_build_keeps_its_code_output_and_temporary_files(paper, box):
    code = 'echo said; d=$(mktemp -d) && echo x > "$d/f" && echo tmp-ok; echo x > /dev/null && echo null-ok; exit 12'
    res = paper.build(box, setup=paper.stand_in(code))
    assert res.returncode == 12 and res.stdout.split() == ["said", "tmp-ok", "null-ok"]


def test_names_with_odd_characters(paper):
    odd = "a 'b\" $(touch HACKED)&\\1.tex"
    paper.link(odd, "../home/no\ntes")
    res = paper.build(box=False, setup=paper.stand_in("exit 0"))
    assert res.returncode != 0 and any(odd in m for m in told(res)), res.stdout
    assert not (paper.folder / "HACKED").exists()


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


@needs_tex
@both
def test_the_pdf_of_a_version_stays_inside_too(paper, box):
    paper.link("c.tex", "../../config")  # from the version's own folder in .git/hpc-hub
    paper.link("d.tex", "../../../../home/notes")
    paper.writes("c.tex")
    commit(paper)
    before = (paper.top / ".git" / "config").read_bytes()
    p = pdfdiff.plan(paper.shell(), str(paper.folder), str(paper.main), "HEAD", None, LatexSettings())
    res = paper.run(p["script"], box)
    assert (paper.top / ".git" / "config").read_bytes() == before and (paper.home / "notes").read_bytes() == b"mine\n"
    assert res.returncode != 0
    said = pdfdiff.explain(res.returncode, res.stdout + res.stderr, "wulver", False)
    assert "c.tex" in said and "link" in said


@needs_lua
def test_the_pdf_of_a_version_builds_with_lualatex_too(paper):
    commit(paper)
    p = pdfdiff.plan(paper.shell(), str(paper.folder), str(paper.main), "HEAD", None, LatexSettings(engine="lualatex"))
    res = paper.run(p["script"])
    assert res.returncode == 0 and os.path.exists(p["pdf"]), res.stdout[-2000:] + res.stderr[-2000:]


@pytest.mark.parametrize("name, to", [("hpc-hub-diff.tex", "../../../../home/notes"), ("sub", "../../../../home")])
def test_comparing_versions_writes_through_no_link(tmp_path, name, to):
    p = Paper(tmp_path, sub="sub" if name == "sub" else "")
    commit(p)
    main = str(p.main)
    if name == "sub":  # the older version has a link where the paper's folder is now
        g(p.top, "rm", "-rq", "--cached", "sub")
        shutil.move(p.folder, p.top / "aside")
        (p.top / "sub").symlink_to(to)
        g(p.top, "add", "sub")
        g(p.top, "commit", "-qm", "link")
        (p.top / "sub").unlink()
        shutil.move(p.top / "aside", p.folder)
        g(p.top, "add", "-A")
        g(p.top, "commit", "-qm", "folder")
        versions = ("HEAD~1", "HEAD")
    else:
        p.link(name, to)
        commit(p, "second")
        versions = ("HEAD", "HEAD~1")
    bin_ = p.tmp / "ld"
    bin_.mkdir()
    (bin_ / "latexdiff").write_text("#!/bin/sh\necho WRITTEN\n")
    (bin_ / "latexdiff").chmod(0o755)
    setup = p.stand_in("exit 0") + f' && export PATH="{bin_}:$PATH"'
    plan = pdfdiff.plan(p.shell(), str(p.folder), main, *versions, LatexSettings(setup=setup))
    p.run(plan["script"])
    assert (p.home / "notes").read_text() == "mine\n" and [f.name for f in p.home.iterdir()
                                                          if f.name != ".cache"] == ["notes"]


def test_reading_a_repository_starts_none_of_its_programs(paper):
    commit(paper)
    marker = paper.tmp / "RAN"
    prog = paper.tmp / "prog"
    prog.write_text(f"#!/bin/sh\ntouch {marker}\n")
    prog.chmod(0o755)
    g(paper.top, "config", "core.fsmonitor", str(prog))
    paper.main.write_text("changed\n")
    git.info(paper.shell(), str(paper.folder))
    saved.save(paper.shell(), str(paper.folder), force=True)
    paper.build(setup=paper.stand_in("exit 0"))
    from hpc_hub.api.methods.projects_git import git_command
    paper.run(git_command([str(paper.folder)]))
    assert not marker.exists()


def test_a_folder_that_only_looks_like_a_repository_is_not_one(paper):
    marker = paper.tmp / "RAN"
    inner = paper.folder / "data"
    for d in ("objects", "refs"):
        (inner / d).mkdir(parents=True)
    (inner / "HEAD").write_text("ref: refs/heads/main\n")
    (inner / "config").write_text(f'[core]\n\tbare = false\n\tworktree = .\n\tfsmonitor = "touch {marker};"\n'
                                  "\trepositoryformatversion = 0\n")
    from hpc_hub.api.methods.projects_git import git_command
    paper.run(git_command([str(inner)]))
    try:
        git.info(paper.shell(), str(inner))
    except git.GitError:
        pass
    assert not marker.exists()


# --- what builds made, in Commit and in saved versions ---------------------------------------------------------------

def test_a_file_made_by_a_build_that_was_stopped_stays_out(paper):
    commit(paper)
    env = paper.env()
    script = build.build_script(str(paper.main), LatexSettings(setup=paper.stand_in(
        "[ -f made.tex ] || echo x > made.tex; touch ready; sleep 60")))
    import signal
    import time
    proc = subprocess.Popen(["bash", "-c", script], env=env, start_new_session=True, stdout=subprocess.DEVNULL)
    for _ in range(200):
        if (paper.folder / "ready").exists():
            break
        time.sleep(0.1)
    # a commit while it runs
    out = git.commit_all(paper.shell(), str(paper.folder), "during", str(paper.main))
    assert "made.tex" in git.left_out(out)
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    paper.build(setup=paper.stand_in("exit 0"))  # the next one makes nothing
    (paper.folder / "main.tex").write_text("v2\n")
    out = git.commit_all(paper.shell(), str(paper.folder), "after", str(paper.main))
    assert "made.tex" in git.left_out(out) and "made.tex" not in g(paper.top, "ls-files")


def test_a_build_you_stop_notes_what_it_made_and_no_more(paper):
    commit(paper)
    script = build.build_script(str(paper.main), LatexSettings(setup=paper.stand_in(
        "echo x > made.tex; touch ready; sleep 60")))
    import signal
    import time
    proc = subprocess.Popen(["bash", "-c", script], env=paper.env(), start_new_session=True,
                            stdout=subprocess.DEVNULL)
    for _ in range(200):
        if (paper.folder / "ready").exists():
            break
        time.sleep(0.1)
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait()
    time.sleep(1)
    (paper.folder / "mine.tex").write_text("written after it\n")
    out = git.commit_all(paper.shell(), str(paper.folder), "after", str(paper.main))
    assert "made.tex" in git.left_out(out) and "mine.tex" in g(paper.top, "ls-files").split()


def test_a_note_that_cant_be_kept_is_said(paper):
    commit(paper)
    if os.geteuid() == 0:
        pytest.skip("root writes any file")
    (paper.top / ".git" / "hpc-hub").mkdir()
    (paper.top / ".git" / "hpc-hub").chmod(0o555)
    res = paper.build(setup=paper.stand_in("echo x > made.tex"))
    assert "warning:" in res.stdout and "Commit" in res.stdout and res.returncode == 0


def test_a_file_made_above_the_papers_folder_stays_out(tmp_path):
    p = Paper(tmp_path, sub="paper")
    p.link("up", "..")
    commit(p)
    p.build(setup=p.stand_in("echo x > up/made.tex; echo x > here.tex"))
    p.main.write_text("v2\n")
    out = git.commit_all(p.shell(), str(p.top), "all", str(p.main))
    assert sorted(git.left_out(out)) == ["made.tex", "paper/here.tex"]


def test_a_made_name_with_control_characters_stays_out(paper):
    commit(paper)
    names = ["a\x01b.tex", "a\x02b.tex", "a\x02ac.tex", "two\nlines.tex"]
    if sys.platform == "darwin":
        names = names[-1:]
    does = "; ".join(f"printf x > \"$(printf '{''.join(f'{chr(92)}{ord(c):03o}' for c in n)}')\"" for n in names)
    paper.build(setup=paper.stand_in(does))
    paper.main.write_text("v2\n")
    out = git.commit_all(paper.shell(), str(paper.folder), "all", str(paper.main))
    assert sorted(git.left_out(out)) == sorted(names)
    assert g(paper.top, "ls-files", "-z").split("\0")[:-1] == ["main.tex"]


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
