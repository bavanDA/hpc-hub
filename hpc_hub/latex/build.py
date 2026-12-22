import posixpath
import re
import shlex
from dataclasses import asdict, dataclass

from ..core import remote
from ..core.config import LatexSettings
from ..core.text import t
from . import box, built
from .git import ENV

ERROR_RE = re.compile(r"^(?:\./)?([^:\s][^:\n]*\.(?:tex|sty|cls|bib|bbl)):(\d{1,9}): (.+)$", re.M)
# errors with no file:line of TeX's: "! text", where <*> file means that the file ended too soon; bibtex's and biber's
BANG_RE = re.compile(r"^! ?(?![!\s])(.+)$(?:\n<\*> *(\S.*)$)?", re.M)
BIBTEX_RE = re.compile(r"^(.*[^-\n])\n?---(?:line (\d+) of|while reading) file (.+)$", re.M)
BIBER_RE = re.compile(r"^.*?\bERROR - (?:BibTeX subsystem: (.+?)(?:_\d+\.utf8)?, line (\d+), )?(.+)$", re.M)
RUN_RE = re.compile(r"^This is (?!BibTeX)\S*TeX, Version", re.M)  # one run of the engine starts
WARN_RE = re.compile(r"^(?:LaTeX|Package (?P<package>\S+)|Class (?P<class>\S+)) Warning: "
                     r"(?P<said>.+?)(?: on input line (?P<line>\d+))?\.?$")
# the warnings of HPC Hub's own scripts (box.py, built.py)
OURS_RE = re.compile(r"^warning: (this build could write outside .+|HPC Hub can't note .+)$", re.M)
BOX_RE = re.compile(r"^((?:Over|Under)full \\[hv]box \([^)]*\)) (?:in paragraph|detected|has occurred while "
                    r"\\output is active)?(?: at lines? (\d+))?")
WARNING_LIMIT = 5000  # characters of one warning
BRACKET_RE = re.compile(r"[()]")
FILE_RE = re.compile(r"\(((?:\.{0,2}/)?[^\s()]+\.tex)")


@dataclass(frozen=True)
class LatexIssue:
    file: str
    line: int
    message: str


def with_setup(script: str, setup: str, run: str = "") -> str:
    """The build setup ("module load ...") first, which needs a login shell. run: what remote.stop_script ends, which
    begins after the setup."""
    if run:
        script = f"{remote.mark(run)} && {script}"
    return f"bash -lc {shlex.quote(f'{setup.strip()} && {script}')}" if setup.strip() else script


# The paper's repository is someone else's. latexmk runs ./latexmkrc and ./.latexmkrc, which are Perl: -norc turns
# off every rc file, then your own comes back (latexmk's choice of it: $XDG_CONFIG_HOME/latexmk/latexmkrc, else
# ~/.latexmkrc) unless the paper's repository tracks it. TeX writes nothing outside the folder
# (openout_any=p, as TeX Live's default, now whatever the cluster's texmf.cnf says, and box.py) and runs no
# command (shell_escape=f, which latexmk's engine runs read from the environment too). Sets "$@" to latexmk's rc
# arguments.
RC = ('set -- -norc; rc="${XDG_CONFIG_HOME:-$HOME/.config}/latexmk/latexmkrc"; [ -f "$rc" ] || rc="$HOME/.latexmkrc"; '
      'if [ -f "$rc" ] && ! git ls-files --error-unmatch -- "$rc" >/dev/null 2>&1; then set -- "$@" -r "$rc"; fi; ')
SAFE_TEX = "export openout_any=p shell_escape=f; "
# says so when the paper has a latexmkrc of its own, which the build leaves out
REPO_RC_NOTE = ('for f in latexmkrc .latexmkrc; do if [ -f "$f" ] && ! [ "$f" -ef "$rc" ]; then '
                'echo "note: ./$f is not used: HPC Hub runs latexmk with your own latexmkrc only. Settings you trust '
                'go in ~/.latexmkrc (or ~/.config/latexmk/latexmkrc)."; fi; done; ')
# the output folders your own latexmkrc sets, one a line: the build may write there (box.py)
RC_DIRS = RC + ('[ ! -f "$rc" ] || ! command -v latexmk >/dev/null 2>&1 || latexmk "$@" -dir-report-only NAME '
                '</dev/null 2>/dev/null | perl -ne "if (\\$on) { print qq(\\$1\\n) while /\\x27([^\\x27]*)\\x27/g; '
                'exit } \\$on = /Normalized aux dir/"')


def build_script(main_tex: str, s: LatexSettings, note_made: bool = True, run: str = "") -> str:
    """latexmk if the cluster has it, else pdflatex and bibtex by hand; never the repository's latexmkrc, no shell
    escape, and nothing written outside the paper's folder (box.py). note_made: note the files the build made,
    which Commit leaves out (built.py). run: for with_setup."""
    folder, name = posixpath.split(main_tex)
    flag, binary = {"xelatex": ("-pdfxe", "xelatex"), "lualatex": ("-pdflua", "lualatex")}.get(
        s.engine, ("-pdf", "pdflatex"))
    q, base = shlex.quote(name), shlex.quote(posixpath.splitext(name)[0])
    # -recorder: the .fls lists the files it wrote, as latexmk's does (built.py)
    once = (f"{binary} -no-shell-escape -recorder -interaction=nonstopmode -file-line-error -synctex=1 "
            f"-halt-on-error {q}")
    tool = (f"{SAFE_TEX}if command -v latexmk >/dev/null 2>&1; then {RC}{REPO_RC_NOTE}"
            f'latexmk "$@" {flag} -interaction=nonstopmode -file-line-error -synctex=1 -halt-on-error {q}; '
            f"else {once} && {{ ! grep -q '\\\\citation' {base}.aux 2>/dev/null || bibtex {base}; }} "
            f"&& {once} && {once}; fi")
    tool = box.keep_inside(tool, RC_DIRS.replace("NAME", q), s.engine == "lualatex", note_made)
    if note_made:
        tool = built.recorded(main_tex, tool)
    return with_setup(f"{remote.cd_part(folder or '.')} && export {ENV} && {{ {tool}; }}", s.setup, run)


def pdf_path(main_tex: str) -> str:
    return posixpath.splitext(main_tex)[0] + ".pdf"


def parse_issues(log: str) -> list[LatexIssue]:
    out = [LatexIssue(posixpath.basename(m[1]), int(m[2]), m[3].strip()) for m in ERROR_RE.finditer(log)]
    more = [LatexIssue(posixpath.basename(m[3].strip()), int(m[2] or 0), m[1].strip()) for m in BIBTEX_RE.finditer(log)]
    more += [LatexIssue(posixpath.basename(m[1] or ""), int(m[2] or 0), m[3].strip()) for m in BIBER_RE.finditer(log)]
    if not out:
        more += [LatexIssue(posixpath.basename(m[2] or ""), 0, t("backend.latex.build.noEnd") if m[2] else m[1].strip())
                 for m in BANG_RE.finditer(log)]
    return list(dict.fromkeys([*out, *more]))


def _whole_warnings(log: str) -> list[str]:
    """The log's lines, a package's warning with its next lines, which start with (package), as one."""
    out, name = [], ""
    for raw in log.splitlines():
        if name and raw.startswith(f"({name})") and raw[len(name) + 2:].strip():
            if len(out[-1]) < WARNING_LIMIT:
                out[-1] += " " + raw[len(name) + 2:].strip()
            continue
        m = WARN_RE.match(raw)
        name = (m["package"] or m["class"] or "") if m else ""
        out.append(raw)
    return out


def issues(log: str) -> list[dict]:
    """Errors first, then the warnings and bad boxes of the last pass (an earlier one lacks what it still had to
    find out, such as citations), each in the file TeX was reading then."""
    out = [{"file": posixpath.basename(link), "line": 0, "message": said, "level": "error"}
           for link, said in box.refused(log)]
    out += [{**asdict(i), "level": "error"} for i in parse_issues(log)]
    out += [{"file": "", "line": 0, "message": said, "level": "warning"}
            for said in dict.fromkeys(OURS_RE.findall(log))]
    seen, files = set(), []  # the .tex file TeX reads within each bracket that is open in its log
    last = max((m.start() for m in RUN_RE.finditer(log)), default=0)
    for raw in _whole_warnings(log[last:]):
        w = WARN_RE.match(raw)
        m = w or BOX_RE.match(raw)
        if m:
            level = "warning" if w else "box"
            msg, line = (w["said"], w["line"]) if w else m.groups()
            msg, line = msg.strip(), int(line or 0)
            key = (level, msg, line)
            if key not in seen:
                seen.add(key)
                out.append({"file": posixpath.basename(files[-1]) if files else "", "line": line, "message": msg,
                            "level": level})
        for b in BRACKET_RE.finditer(raw):
            if b.group() == "(":
                fm = FILE_RE.match(raw, b.start())
                files.append(fm.group(1) if fm else files[-1] if files else "")
            elif files:
                files.pop()
    return out[:200]
