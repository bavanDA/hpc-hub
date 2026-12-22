"""edge-tts and PyMuPDF get their own Python environment, so the app's Python stays untouched."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from ...core import applog, ssh_bridge
from ...core.paths import no_window
from ...core.text import t

PACKAGES = ["edge-tts==7.3.1",  # 7.2.8 now gets 403 from the service
            "pymupdf==1.28.2"]  # reading order of two-column papers


def clean() -> dict[str, str]:
    """This environment for the voice's own Python: without what the app's bundle sets for its Python and libraries
    (the AppImage's PYTHONHOME, PYTHONPATH and LD_LIBRARY_PATH), which stop any other Python from starting."""
    env = {k: v for k, v in ssh_bridge.clean_env().items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    bundle = os.environ.get("APPDIR") or getattr(sys, "_MEIPASS", "")
    if bundle and "LD_LIBRARY_PATH" in env:
        kept = [d for d in env["LD_LIBRARY_PATH"].split(":") if d and not d.startswith(bundle)]
        env["LD_LIBRARY_PATH"] = ":".join(kept)
        if not kept:
            del env["LD_LIBRARY_PATH"]
    return env


def folder() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "hpc-hub" / "tts"


def _program(name: str) -> Path:
    if sys.platform == "win32":
        return folder() / "Scripts" / f"{name}.exe"
    return folder() / "bin" / name


def python() -> Path | None:
    py = _program("python")
    return py if (folder() / _marker()).exists() and py.exists() else None


def _system_python() -> list[str]:
    """Windows has the py launcher, or python; elsewhere python3."""
    for cmd in ((["py", "-3"], ["python"]) if sys.platform == "win32" else (["python3"],)):
        if shutil.which(cmd[0]):
            return cmd
    raise RuntimeError(t("backend.readAloud.needsPython"))


def _marker() -> str:
    return ".ok-" + "+".join(PACKAGES)


def _step(argv: list[str], what: str, timeout: float) -> None:
    """One step of setting the voice up. 2026-12-06: a failed venv said only "returned non-zero exit status 1" and
    its reason was lost (Debian without python3-venv; Windows' Store stand-in for python; macOS' python3 that asks
    for the developer tools first). Now the log keeps what it said, and you see its last line."""
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=clean(), **no_window())
    except FileNotFoundError as e:  # what readaloud's _trouble knows as "no Python here": kept as it is
        applog.note(f"Read aloud: {what} couldn't start, {argv[0]} is missing: {e}")
        raise
    except subprocess.TimeoutExpired:
        applog.note(f"Read aloud: {what} took over {timeout:.0f} s and was stopped")
        raise RuntimeError(t("backend.readAloud.setupTimedOut")) from None
    except OSError as e:
        applog.note(f"Read aloud: {what} couldn't start: {type(e).__name__}: {e}")
        raise RuntimeError(t("backend.readAloud.setupFailed", error=str(e))) from e
    if res.returncode != 0:
        said = (res.stderr or res.stdout or "").strip()
        applog.note(f"Read aloud: {what} failed (exit code {res.returncode})" + (f":\n{said}" if said else ""))
        last = said.splitlines()[-1] if said else f"exit code {res.returncode}"
        raise RuntimeError(t("backend.readAloud.setupFailed", error=last))


def install() -> Path:
    d = folder()
    _step([*_system_python(), "-I", "-m", "venv", str(d)], "making its Python environment", 300)
    _step([str(_program("pip")), "install", "-q", *PACKAGES], "installing edge-tts and PyMuPDF", 600)
    (d / _marker()).touch()
    return _program("python")
