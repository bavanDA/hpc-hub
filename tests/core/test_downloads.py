import re
from pathlib import Path

import pytest

from hpc_hub.core import applog, downloads


class Done:
    """A started opener that ended with code."""

    def __init__(self, code: int = 0):
        self.code = code

    def wait(self, timeout=None):
        return self.code


class Now:
    """A thread that runs at start(), so its log line is there when the call returns."""

    def __init__(self, target, args=(), **_):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def setting(tmp_path, line):
    (tmp_path / ".config").mkdir(exist_ok=True)
    (tmp_path / ".config" / "user-dirs.dirs").write_text(f"# written by xdg-user-dirs-update\n{line}\n")


def test_downloads_folder(tmp_path):
    kw = {"home": tmp_path, "platform": "linux", "env": {}}
    assert downloads.downloads(**kw) == tmp_path / "Downloads"  # no setting
    setting(tmp_path, 'XDG_DOWNLOAD_DIR="$HOME/"')  # Downloads is home itself: Tauri finds none, we take it
    assert downloads.downloads(**kw) == tmp_path
    (tmp_path / "Dl").mkdir()
    setting(tmp_path, 'XDG_DOWNLOAD_DIR="$HOME/Dl"')
    assert downloads.downloads(**kw) == tmp_path / "Dl"
    setting(tmp_path, 'XDG_DOWNLOAD_DIR="$HOME/gone"')  # named but not there
    assert downloads.downloads(**kw) == tmp_path / "Downloads"
    assert downloads.downloads(home=tmp_path, platform="darwin", env={}) == tmp_path / "Downloads"


def test_cluster_folder_and_open_guard(tmp_path, monkeypatch):
    kw = {"home": tmp_path, "platform": "linux", "env": {}}
    folder = downloads.cluster_folder("wulver", **kw)
    assert folder == tmp_path / "Downloads" / "HPC Hub" / "wulver" and folder.is_dir()
    assert downloads.cluster_folder("../x", **kw).parent == tmp_path / "Downloads" / "HPC Hub"
    assert downloads.inside_app_folder(folder / "a.html", **kw)
    assert not downloads.inside_app_folder(tmp_path / "a.html", **kw)
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", "linux")  # xdg-open; Windows opens with os.startfile
    opened = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: opened.append(argv) or Done())
    page = folder / "a.html"
    page.write_text("hi")
    downloads.open_here(str(page))
    assert opened and opened[0][-1] == str(page)
    with pytest.raises(ValueError):
        downloads.open_here(str(tmp_path / "elsewhere.sh"))


@pytest.mark.parametrize(("platform", "want"), [
    ("linux", lambda p: ["xdg-open", str(p.parent)]),
    ("darwin", lambda p: ["open", "-R", str(p)]),
    ("win32", lambda p: ["explorer", "/select,", str(p)]),
])
def test_show_in_folder(tmp_path, monkeypatch, platform, want):
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", platform)
    shown = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: shown.append(argv) or Done())
    pdf = downloads.cluster_folder("wulver") / "thesis (1).pdf"
    pdf.write_bytes(b"%PDF-1.5")
    downloads.show_here(str(pdf))
    assert shown == [want(pdf)]
    with pytest.raises(ValueError):  # only what HPC Hub saved, and only while it is there
        downloads.show_here(str(tmp_path / "elsewhere.pdf"))
    with pytest.raises(ValueError):
        downloads.show_here(str(pdf.parent / "gone.pdf"))


def _saved(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    page = downloads.cluster_folder("wulver") / "a.html"
    page.write_text("hi")
    return page


def test_no_opener_installed_is_an_error_the_window_shows(tmp_path, monkeypatch):
    """2026-12-06: a Linux without xdg-open raised a bare FileNotFoundError; now it says what is missing, and logs."""
    page = _saved(tmp_path, monkeypatch)
    lines = []
    monkeypatch.setattr(applog, "note", lines.append)

    def missing(argv, **_):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(downloads.subprocess, "Popen", missing)
    with pytest.raises(RuntimeError, match="xdg-open isn't installed"):
        downloads.open_here(str(page))
    assert len(lines) == 1 and "xdg-open" in lines[0] and "FileNotFoundError" in lines[0]


def test_an_opener_that_fails_is_logged(tmp_path, monkeypatch):
    """2026-12-06: xdg-open finding no app for the file ended with an error code nobody saw: Open did nothing."""
    page = _saved(tmp_path, monkeypatch)
    lines = []
    monkeypatch.setattr(applog, "note", lines.append)
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: Done(4))
    monkeypatch.setattr(downloads.threading, "Thread", Now)
    downloads.open_here(str(page))
    assert lines == ["xdg-open couldn't open a saved file (exit code 4)"]


def test_open_here_uses_chosen_chrome_profile_for_html_pages(tmp_path, monkeypatch):
    page = _saved(tmp_path, monkeypatch)
    pdf = page.parent / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.5")
    chrome_calls, sys_calls = [], []
    monkeypatch.setattr(downloads.browser, "open_file",
                        lambda p, prof: chrome_calls.append((p, prof)) or p.suffix == ".html")
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: sys_calls.append(argv) or Done())
    downloads.open_here(str(page), profile="Work")
    assert chrome_calls == [(page, "Work")] and sys_calls == []
    # non-HTML files still use the system app, and an empty profile skips Chrome
    downloads.open_here(str(pdf), profile="Work")
    downloads.open_here(str(page), profile="")
    assert [c[-1] for c in sys_calls] == [str(pdf), str(page)]


RUNS = ["run.bat", "x.cmd", "a.lnk", "page.hta", "s.vbs", "s.js", "s.ps1", "setup.exe", "i.msi", "tool.command",
        "t.tool", "script.sh", "train.py", "Invoice.pdf.scr", "report.docm", "no-extension", "README"]


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("name", RUNS)
def test_open_here_never_starts_a_file_that_can_run_a_program(tmp_path, monkeypatch, platform, name):
    """a file that can start a program is shown in its folder, never opened: you decide there."""
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", platform)
    started = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: started.append(argv) or Done())
    monkeypatch.setattr(downloads.os, "startfile", lambda p, *a: started.append(["startfile", p]), raising=False)
    f = downloads.cluster_folder("wulver") / name
    f.write_text("echo hi")
    got = downloads.open_here(str(f))
    assert got == "shown" and all(str(f) not in argv or argv[:2] in (["open", "-R"], ["explorer", "/select,"])
                                  for argv in started), started
    assert started, "shown in its folder"


@pytest.mark.parametrize("name", ["thesis.pdf", "plot.PNG", "notes.md", "data.csv", "a.html", "slides.pptx",
                                  "run.ipynb", "log.txt"])
def test_open_here_opens_documents_without_their_exec_bit(tmp_path, monkeypatch, name):
    """documents still open with this computer's app for them; a saved copy never keeps an exec bit."""
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    started = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: started.append(argv) or Done())
    f = downloads.cluster_folder("wulver") / name
    f.write_text("x")
    f.chmod(0o755)
    assert downloads.open_here(str(f)) == "opened" and started == [["xdg-open", str(f)]]
    assert f.stat().st_mode & 0o111 == 0


def test_a_link_named_as_a_document_to_a_program_is_shown_not_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", "darwin")
    started = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: started.append(argv) or Done())
    monkeypatch.setattr(downloads.subprocess, "run", lambda *a, **k: None)
    folder = downloads.cluster_folder("wulver")
    (folder / "run.command").write_text("echo hi")
    (folder / "notes.pdf").symlink_to(folder / "run.command")
    assert downloads.open_here(str(folder / "notes.pdf")) == "shown"
    assert started == [["open", "-R", str(folder / "notes.pdf")]]


def _saved_file(tmp_path, monkeypatch, platform, name, mode=0o644):
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", platform)
    started, ran = [], []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: started.append(argv) or Done())
    monkeypatch.setattr(downloads.subprocess, "run", lambda argv, **_: ran.append(argv))
    monkeypatch.setattr(downloads.os, "startfile", lambda p, *a: started.append(["startfile", p]), raising=False)
    f = downloads.cluster_folder("wulver") / name
    f.write_text("x")
    f.chmod(mode)
    return f, started, ran


@pytest.mark.parametrize("name", ["fig.eps", "a.odt", "b.ods", "c.odp", "d.odg", "e.xml", "page.html", "p.htm",
                                  "plot.svg"])
@pytest.mark.xfail(strict=True, reason="these types are in the open list, though their apps run what is in them "
                   "(PostScript, macros, script in a page)")
def test_open_here_shows_files_whose_apps_run_what_is_in_them(tmp_path, monkeypatch, name):
    f, started, _ = _saved_file(tmp_path, monkeypatch, "linux", name)
    assert downloads.open_here(str(f)) == "shown" and started == [["xdg-open", str(f.parent)]]


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.xfail(strict=True, reason="a file that is shown, not opened, keeps its exec bit and gets no mark")
def test_a_file_shown_in_its_folder_is_marked_as_downloaded_too(tmp_path, monkeypatch, platform):
    f, _, ran = _saved_file(tmp_path, monkeypatch, platform, "run.command", 0o755)
    assert downloads.open_here(str(f)) == "shown"
    assert f.stat().st_mode & 0o111 == 0
    if platform == "win32":
        assert Path(f"{f}:Zone.Identifier").read_bytes() == b"[ZoneTransfer]\r\nZoneId=3\r\n"
    if platform == "darwin":
        assert len(ran) == 1 and ran[0][:3] == ["xattr", "-w", "com.apple.quarantine"] and ran[0][4] == str(f)
        assert re.fullmatch(r"0081;[0-9a-f]+;HPC Hub;", ran[0][3])


@pytest.mark.xfail(strict=True, reason="the Mark of the Web is written in text mode, so Windows writes \\r\\r\\n")
def test_the_mark_of_the_web_is_written_byte_for_byte(tmp_path, monkeypatch):
    f, started, _ = _saved_file(tmp_path, monkeypatch, "win32", "notes.pdf")
    monkeypatch.setattr(downloads, "open", lambda *a, **k: _text_mode_on_windows(*a, **k), raising=False)
    assert downloads.open_here(str(f)) == "opened" and started == [["startfile", str(f)]]
    assert Path(f"{f}:Zone.Identifier").read_bytes() == b"[ZoneTransfer]\r\nZoneId=3\r\n"


def _text_mode_on_windows(file, mode="r", *a, newline=None, **k):
    """open() as on Windows: text mode writes each \\n as \\r\\n unless newline is given."""
    if "b" in mode or newline is not None:
        return open(file, mode, *a, newline=newline, **k)
    return open(file, mode, *a, newline="\r\n", **k)


@pytest.mark.xfail(strict=True, reason="there is no way to open a page the terminal fetched once pages are shown")
def test_a_page_the_terminal_fetched_opens_in_the_browser(tmp_path, monkeypatch):
    """A page a terminal named (terminals.page puts it in Downloads/HPC Hub/<cluster>/pages) opens in the browser;
    open_page takes nothing else."""
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    started = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: started.append(argv) or Done())
    page = downloads.cluster_folder("wulver") / "pages" / "out-1a2b3c" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<p>hi</p>")
    downloads.open_page(str(page))
    assert started == [["xdg-open", str(page)]]
    other = downloads.cluster_folder("wulver") / "index.html"
    other.write_text("<p>hi</p>")
    script = page.parent / "run.command"
    script.write_text("echo hi")
    for bad in (other, script, tmp_path / "index.html"):
        with pytest.raises(ValueError):
            downloads.open_page(str(bad))
