"""Where files from a cluster land to be opened here (Downloads/HPC Hub/<cluster>), and opening them.

Chosen here rather than by the window: Tauri finds no Downloads folder when the system's own setting names the home
folder itself (XDG_DOWNLOAD_DIR="$HOME/", which the XDG rules read as "none"), so it could neither save nor open."""

import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import applog, browser, ssh_bridge
from .text import t

APP_FOLDER = "HPC Hub"
XDG_LINE = re.compile(r'^[^\S\n]*XDG_DOWNLOAD_DIR\s*=\s*"(.*)"\s*$', re.M)


def downloads(home: Path | None = None, platform: str = sys.platform, env=os.environ) -> Path:
    """This computer's Downloads folder: on Linux the one the desktop names (even the home folder itself),
    else ~/Downloads."""
    home = home or Path.home()
    if platform.startswith("linux"):
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
        try:
            m = XDG_LINE.search(config.read_text(errors="replace"))
        except OSError:  # quiet: no desktop setting for it, so ~/Downloads, as on any other system
            m = None
        if m and m.group(1).strip():
            named = Path(m.group(1).replace("$HOME", str(home)).rstrip("/") or "/")
            if named.is_dir():
                return named
    return home / "Downloads"


def cluster_folder(cluster: str, **kw) -> Path:
    """Downloads/HPC Hub/<cluster>, made if needed."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", cluster) or "cluster"
    folder = downloads(**kw) / APP_FOLDER / safe
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def inside_app_folder(path: Path, **kw) -> bool:
    try:
        return path.resolve().is_relative_to((downloads(**kw) / APP_FOLDER).resolve())
    except OSError:  # quiet: a path that can't be resolved isn't one HPC Hub saved; the caller says so
        return False


def _start(argv: list[str], **kw) -> None:
    """Start this computer's opener (xdg-open, open, explorer). One that isn't installed is an error the window
    shows; one that ends with an error is logged. 2026-12-06: both were silent, so "Open" just did nothing."""
    try:
        kw = {"env": ssh_bridge.clean_env(), **kw}
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                **kw)
    except OSError as e:
        applog.note(f"couldn't start {argv[0]} to open a saved file: {type(e).__name__}: {e}")
        raise RuntimeError(t("backend.core.noOpener", program=argv[0])) from e
    if sys.platform != "win32":  # explorer /select, ends with 1 even when it worked
        threading.Thread(target=_said_when_done, args=(proc, argv[0]), daemon=True, name="opener").start()


def _said_when_done(proc, program: str) -> None:
    code = proc.wait()
    if code:
        applog.note(f"{program} couldn't open a saved file (exit code {code})")


# What "Open on this computer" opens with this computer's app for it: documents, pictures, media and data, whose apps
# don't run what is in them on their own. Anything else (.bat, .lnk, .hta, .exe, .command, .app, .sh, .py, .js,
# macro documents, a file with no extension...) can start a program when opened, and pages, pictures and documents
# whose apps run what is in them (.html .svg: script in the browser; .eps: PostScript; .xml and the OpenDocument
# types: macros) are left to you too: shown in its folder instead, where you decide. A page a terminal named opens
# in the browser through open_page.
DOCUMENTS = frozenset("""
.pdf .txt .text .md .markdown .rst .tex .bib .log .out .err .csv .tsv .json .yaml .yml .toml .ini .cfg .conf
.ipynb .png .jpg .jpeg .gif .webp .bmp .tif .tiff .heic .ico .mp4 .mov .m4v .webm .mkv .avi
.mp3 .wav .flac .ogg .m4a .docx .xlsx .pptx .rtf .epub
""".split())
PAGES = "pages"  # Downloads/HPC Hub/<cluster>/pages: what terminals.page fetched
MARK_OF_THE_WEB = b"[ZoneTransfer]\r\nZoneId=3\r\n"  # Zone.Identifier, as a browser writes it: from the internet


def is_document(p: Path) -> bool:
    """A file of a type in DOCUMENTS, or a plain folder (one with no extension: never an .app bundle); a link only
    when both its own name and what it leads to are (notes.pdf leading to run.command is not)."""
    try:
        real = p.resolve()
    except OSError:  # quiet: a link that can't be followed is not a document; the caller shows it in its folder
        return False
    return all((q.suffix == "" if real.is_dir() else q.suffix.lower() in DOCUMENTS) for q in (p, real))


def _as_downloaded(p: Path) -> None:
    """Mark a saved file as one from elsewhere, as a browser marks a download: no exec bit, and on Windows the
    Mark of the Web (Office opens it in Protected View, SmartScreen looks at it), on macOS the quarantine flag."""
    try:
        p = p.resolve()
        if not inside_app_folder(p):  # a link out of Downloads/HPC Hub: never touch what it leads to
            return
        if p.is_file() and p.stat().st_mode & 0o111:
            p.chmod(p.stat().st_mode & ~0o111)
        if sys.platform == "win32" and p.is_file():
            with open(f"{p}:Zone.Identifier", "wb") as fh:
                fh.write(MARK_OF_THE_WEB)
        elif sys.platform == "darwin":
            flag = f"0081;{int(time.time()):x};HPC Hub;"
            subprocess.run(["xattr", "-w", "com.apple.quarantine", flag, str(p)], capture_output=True, timeout=10,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:  # opened all the same: say why it wasn't marked
        applog.note(f"couldn't mark a saved file as downloaded ({p.name}): {type(e).__name__}: {e}")


def open_here(path: str, profile: str = "") -> str:
    """Open a file that came from a cluster with this computer's own app for it (an HTML page: your default Chrome
    profile when one is set, else the system browser): "opened". Only files under Downloads/HPC Hub, and only
    documents (DOCUMENTS): this is not a way to start any program, so anything else is shown in its folder:
    "shown"."""
    p = Path(path)
    if not inside_app_folder(p) or not p.exists():
        raise ValueError(t("backend.core.notSaved", path=path))
    _as_downloaded(p)  # shown or opened: as a browser marks what it saved
    if not is_document(p):
        applog.note(f"Open on this computer: {p.name} isn't a document HPC Hub opens, so it is shown in its folder")
        show_here(path)
        return "shown"
    _open(p, profile)
    return "opened"


def open_page(path: str, profile: str = "") -> None:
    """Open a page a terminal named, which terminals.page fetched into Downloads/HPC Hub/<cluster>/pages, in the
    browser (your default Chrome profile when one is set). Nothing else: other files go through open_here."""
    p = Path(path)
    try:
        rel = p.resolve().relative_to((downloads() / APP_FOLDER).resolve())
    except (OSError, ValueError):  # quiet: not one HPC Hub saved; said below
        rel = None
    if rel is None or len(rel.parts) < 3 or rel.parts[1] != PAGES or not p.is_file() \
            or p.suffix.lower() not in browser.HTML_EXTS or p.resolve().suffix.lower() not in browser.HTML_EXTS:
        raise ValueError(t("backend.core.notSaved", path=path))
    _as_downloaded(p)
    _open(p, profile)


def _open(p: Path, profile: str) -> None:
    if profile and browser.open_file(p, profile):
        return
    if sys.platform == "win32":
        os.startfile(str(p))  # noqa: S606 - a document's own app, as a double click would (DOCUMENTS or a page)
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    _start([opener, str(p)], start_new_session=True)


def show_here(path: str) -> None:
    """Show a file HPC Hub saved in this computer's file manager: picked out in its folder on Windows and macOS,
    its folder opened on Linux. Only files under Downloads/HPC Hub, as for open_here."""
    p = Path(path)
    if not inside_app_folder(p) or not p.exists():
        raise ValueError(t("backend.core.notSaved", path=path))
    if sys.platform == "win32":
        argv = ["explorer", "/select,", str(p)]  # the path apart from /select,: so a space in it still works
    elif sys.platform == "darwin":
        argv = ["open", "-R", str(p)]
    else:
        argv = ["xdg-open", str(p.parent)]
    _start(argv, start_new_session=sys.platform != "win32")
