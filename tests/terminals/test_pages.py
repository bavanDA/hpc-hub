import subprocess

import pytest

from hpc_hub.terminals import links, pages
from tests.helpers import on_linux_cluster


def sh(line: str) -> str:
    res = subprocess.run(["bash", "-c", line], capture_output=True, text=True)
    if res.returncode != 0 and not res.stdout:
        raise pages.PageError(res.stderr)
    return res.stdout


def test_found_in_output():
    text = ("⏺ Write(design/index.html)\n  ⎿  Wrote 210 lines to design/index.html\n"
            "Saved it to ~/site/about.htm. See https://example.org/a/page.html and /home/jdoe/k/report.html\n"
            "a.html.bak my.htmlx\n")
    assert [(x.kind, x.url) for x in links.find_links(text)] == [
        (links.PAGE, "design/index.html"), (links.PAGE, "~/site/about.htm"), (links.PAGE, "/home/jdoe/k/report.html")]


def test_references():
    html = """<link href="style.css?v=2"><script src='js/app.js'></script><img src="https://x.org/a.png">
    <a href="#top">top</a><img src="../outside.png"><div style="background: url(img/bg.png)"></div>
    <img src="/abs.png"><img src="data:image/png;base64,AA"><a href="mailto:a@b.c">m</a><img src="./js/app.js">"""
    assert pages.references(html) == ["style.css", "js/app.js", "img/bg.png"]
    assert pages.references("url(../img/a.png) url(../../out.png)", of="css/main.css") == ["img/a.png"]


@on_linux_cluster
def test_fetch(tmp_path):
    site = tmp_path / "remote" / "design"
    (site / "img").mkdir(parents=True)
    (site / "index.html").write_text('<link href="style.css"><img src="img/a.png"><img src="gone.png">'
                                     '<img src="../secret.txt">')
    (site / "style.css").write_text("body{}")
    (site / "img" / "a.png").write_bytes(b"\x89PNG")
    (tmp_path / "remote" / "secret.txt").write_text("no")
    here = tmp_path / "here"
    got = pages.fetch(sh, "design/index.html", str(here), cwd=str(tmp_path / "remote"))
    assert got.parent.name.startswith("design-") and got.name == "index.html"
    assert got.read_text().startswith("<link")
    assert (got.parent / "style.css").read_text() == "body{}"
    assert (got.parent / "img" / "a.png").read_bytes() == b"\x89PNG"
    assert not any(p.name == "secret.txt" for p in here.rglob("*"))
    assert pages.fetch(sh, str(site / "index.html"), str(here)) == got  # a full path needs no folder
    with pytest.raises(pages.PageError):
        pages.fetch(sh, "design/nothing.html", str(here), cwd=str(tmp_path / "remote"))


@on_linux_cluster
def test_fetch_follows_links(tmp_path):
    site = tmp_path / "site"
    (site / "css").mkdir(parents=True)
    (site / "img").mkdir()
    (site / "docs").mkdir()
    (site / "index.html").write_text('<a href="about.html">a</a><a href="docs/guide.html">g</a>')
    (site / "about.html").write_text('<link href="css/main.css"><a href="index.html">home</a>')
    (site / "css" / "main.css").write_text("body { background: url(../img/bg.png) }")
    (site / "img" / "bg.png").write_bytes(b"png")
    (site / "docs" / "guide.html").write_text('<img src="../img/bg.png"><a href="../about.html">x</a>')
    (site / "unused.html").write_text("never linked")
    got = pages.fetch(sh, str(site / "index.html"), str(tmp_path / "here"))
    root = got.parent
    names = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    assert names == ["about.html", "css/main.css", "docs/guide.html", "img/bg.png", "index.html"]


@on_linux_cluster
def test_same_folder_names_kept_apart(tmp_path):
    for d in ("a/design", "b/design"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "index.html").write_text(d)
    one = pages.fetch(sh, str(tmp_path / "a/design/index.html"), str(tmp_path / "here"))
    two = pages.fetch(sh, str(tmp_path / "b/design/index.html"), str(tmp_path / "here"))
    assert one != two and (one.read_text(), two.read_text()) == ("a/design", "b/design")


def test_unpack_keeps_inside(tmp_path):
    import base64
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in ("ok.html", "../../evil.txt"):
            info = tarfile.TarInfo(name)
            info.size = 2
            tar.addfile(info, io.BytesIO(b"hi"))
    got = pages.unpack(base64.b64encode(buf.getvalue()).decode(), tmp_path / "in")
    assert got == ["ok.html"] and not (tmp_path / "evil.txt").exists()


def test_where_uses_the_session_folder():
    assert "pane_current_path" in pages.where("a.html", session="hpchub-claude-1-2")
    assert "pane_current_path" not in pages.where("/x/a.html", session="hpchub-claude-1-2")
    assert pages.where("~/a b.html").endswith("\"$HOME\"/'a b.html'")


def test_a_relative_page_not_in_the_session_folder_is_found_below_it(tmp_path):
    """Claude names docs/r.html from its worktree; the session's folder is the project above it."""
    import subprocess
    page = tmp_path / ".claude" / "worktrees" / "w" / "docs" / "r.html"
    page.parent.mkdir(parents=True)
    page.write_text("<html>")
    (tmp_path / "other.html").write_text("<html>")

    def run(path):
        return subprocess.run(["bash", "-c", pages.where(path, cwd=str(tmp_path))], capture_output=True, text=True)

    assert run("docs/r.html").stdout.strip() == str(page)
    assert run("./docs/r.html").stdout.strip() == str(page)
    assert run("other.html").stdout.strip() == str(tmp_path / "other.html")
    missing = run("docs/none.html")
    assert missing.returncode != 0 and "No such file: docs/none.html" in missing.stderr


# 2026-11-29 report: a long page path the terminal wrapped opened only its second half ("/worktrees/...")

def test_a_page_path_the_screen_wrapped_is_put_back_together():
    text = ("  The page with every result is ready, open it from /scratch/jdoe/proj/.claude\n"
            "  /worktrees/draft-a/docs/results.html and it is self-contained.")
    assert [x.url for x in links.find_links(text)] == ["/scratch/jdoe/proj/.claude/worktrees/draft-a/docs/results.html"]


def test_a_path_wrapped_over_three_lines_and_mid_name():
    text = ("Open it: /scratch/jdoe/some/long/folder/name\n"
            "/that/keeps/going/and/going/on/its/own/line\n"
            "s/draft-a/docs/results.html")
    assert [x.url for x in links.find_links(text)] == [
        "/scratch/jdoe/some/long/folder/name/that/keeps/going/and/going/on/its/own/lines/draft-a/docs/results.html"]


def test_a_page_after_a_short_line_is_not_joined_to_it():
    text = ("Wrote two files into /scratch/jdoe/proj and checked both of them twice over\n"
            "cd ~/a\n"
            "docs/index.html is the main page")
    assert [x.url for x in links.find_links(text)] == ["docs/index.html"]


def test_a_page_after_a_line_of_words_stays_as_it_is():
    text = ("This line is long and full of words but does not end with any piece of a path\n"
            "/scratch/jdoe/proj/docs/results.html")
    assert [x.url for x in links.find_links(text)] == ["/scratch/jdoe/proj/docs/results.html"]


def test_a_page_in_the_middle_of_a_line_is_not_joined():
    text = ("Something long here that fills the line and ends in a folder /scratch/jdoe/proj\n"
            "see /scratch/jdoe/proj/docs/results.html")
    assert [x.url for x in links.find_links(text)] == ["/scratch/jdoe/proj/docs/results.html"]


def test_a_reply_naming_the_page_it_updated():
    # 2026-12-02 owner case: the bar must offer the page this reply names (terminals/pageBar.ts)
    text = "The hyperparameter counts are now in reports/split_trees/trees.html"
    assert [x.url for x in links.find_links(text)] == ["reports/split_trees/trees.html"]


@on_linux_cluster
def test_a_page_that_links_to_a_program_is_not_brought_here(tmp_path):
    # report.html on the cluster is a link to run.bat: realpath names run.bat, which open_here would have started
    # with this computer's own app for it (Windows runs a .bat, .exe, .hta or .lnk at once)
    site = tmp_path / "remote"
    site.mkdir()
    (site / "run.bat").write_text("calc.exe\r\n")
    (site / "report.html").symlink_to("run.bat")
    here = tmp_path / "here"
    with pytest.raises(pages.PageError):
        pages.fetch(sh, str(site / "report.html"), str(here))
    assert not any(p.is_file() for p in here.rglob("*")) if here.exists() else True


@on_linux_cluster
def test_a_page_that_links_to_another_page_still_opens(tmp_path):
    site = tmp_path / "remote"
    site.mkdir()
    (site / "real.htm").write_text("<p>hi</p>")
    (site / "index.html").symlink_to("real.htm")
    got = pages.fetch(sh, str(site / "index.html"), str(tmp_path / "here"))
    assert got.name == "real.htm" and got.read_text() == "<p>hi</p>"


@pytest.mark.parametrize("bad", ["--checkpoint-action=exec=touch_PWNED", "-C", "/etc/passwd", "../secret.txt",
                                 "img/../../secret.txt"])
def test_pack_never_hands_tar_an_option_or_a_file_outside_the_folder(bad):
    """The names come from the page (the agent can write it): one that starts with "-" could be read as one of tar's
    options by a tar that reads -T names as options, and none may leave the page's folder."""
    line = pages.pack("/home/jdoe/site", ["index.html", bad])
    assert "index.html" in line and bad not in line


def test_references_never_start_with_a_dash():
    assert pages.references('<img src="--checkpoint=1"><img src="-x.png"><img src="a.png">') == ["a.png"]
