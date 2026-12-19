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
    """TM-L02: a file that can start a program is shown in its folder, never opened: you decide there."""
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
    """TM-L02: documents still open with this computer's app for them; a saved copy never keeps an exec bit."""
    monkeypatch.setattr(downloads, "downloads", lambda **_: tmp_path / "Downloads")
    monkeypatch.setattr(downloads.sys, "platform", "linux")
    started = []
    monkeypatch.setattr(downloads.subprocess, "Popen", lambda argv, **_: started.append(argv) or Done())
    f = downloads.cluster_folder("wulver") / name
    f.write_text("x")
    f.chmod(0o755)
    assert downloads.open_here(str(f)) == "opened" and started == [["xdg-open", str(f)]]
    assert f.stat().st_mode & 0o111 == 0


@pytest.mark.xfail(strict=True, reason="sibling of TM-L02: open_here looks at the link's name, so notes.pdf that is a "
                   "link to run.command is opened, and the opener runs what it leads to")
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
