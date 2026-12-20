import json
import subprocess
import tempfile
from pathlib import Path

from ...core import applog, bundled
from ...core.paths import no_window
from ...core.text import t
from . import env
from .text import Word

WORKER = Path(__file__).with_name("words_worker.py")


def extract(data: bytes, python: Path) -> list[Word]:
    """Every word of a PDF with its box, in reading order (PyMuPDF keeps two columns apart)."""
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete_on_close=False) as f:
            f.write(data)
            f.close()  # Windows lets the worker open it only once it is closed
            res = subprocess.run([str(python), bundled.pinned(WORKER), f.name], capture_output=True, text=True,
                                 timeout=120, env=env.clean(), **no_window())
        if res.returncode == 0:
            return [Word(i, w[0], w[1], tuple(w[2:6])) for i, w in enumerate(json.loads(res.stdout))]
        said = res.stderr.strip()  # PyMuPDF's own words, e.g. a damaged or encrypted PDF
        applog.note(f"Read aloud: reading the PDF's words failed (exit code {res.returncode})"
                    + (f": {said.splitlines()[-1]}" if said else ""))
    except subprocess.TimeoutExpired:
        applog.note("Read aloud: reading the PDF's words took over 120 s and was stopped")
    except (OSError, ValueError) as e:  # the voice's Python is gone, or its answer wasn't the word list
        applog.note(f"Read aloud: reading the PDF's words failed: {type(e).__name__}: {e}")
    raise ValueError(t("backend.readAloud.couldNotReadWords"))
