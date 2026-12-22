import posixpath
import re
import shlex
from dataclasses import asdict, dataclass

from ..core import remote
from ..core.config import LatexSettings
from . import box, built
from .git import ENV

ERROR_RE = re.compile(r"^(?:\./)?([^:\s][^:]*\.(?:tex|sty|cls|bib|bbl)):(\d+): (.+)$", re.M)
WARN_RE = re.compile(r"^(?:LaTeX|Package \S+|Class \S+) Warning: (.+?)(?: on input line (\d+))?\.?$")
BOX_RE = re.compile(r"^((?:Over|Under)full \\[hv]box \([^)]*\)) (?:in paragraph|detected|has occurred while "
                    r"\\output is active)?(?: at lines? (\d+))?")
BRACKET_RE = re.compile(r"[()]")
FILE_RE = re.compile(r"\(((?:\.{0,2}/)?[^\s()]+\.tex)")


@dataclass
class LatexIssue:
    file: str
    line: int
    message: str


def with_setup(script: str, setup: str) -> str:
    """The build setup ("module load ...") first, which needs a login shell."""
    return f"bash -lc {shlex.quote(f'{setup.strip()} && {script}')}" if setup.strip() else script


# The paper's repository is someone else's. latexmk runs ./latexmkrc and ./.latexmkrc, which are Perl: -norc turns
# off every rc file, then your own comes back (latexmk's choice of it: $XDG_CONFIG_HOME/latexmk/latexmkrc, else
# ~/.latexmkrc) unless the paper's repository tracks it. TeX takes no name outside the folder to write
# (openout_any=p, as TeX Live's default, now whatever the cluster's texmf.cnf says; box.py has the rest) and runs no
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
# Lua code in a document is not held to openout_any=p everywhere; said where no box keeps the build in its folder
LUA_NOTE = ('echo "warning: Lua code in a document can write files outside its folder here. Build only documents you '
            'trust with lualatex, or use the pdf or xelatex engine."; ')


def build_script(main_tex: str, s: LatexSettings, note_made: bool = True) -> str:
    """latexmk if the cluster has it, else pdflatex and bibtex by hand; never the repository's latexmkrc, no shell
    escape, and nothing written outside the paper's folder (box.py). note_made: note the files the build made,
    which Commit leaves out (built.py)."""
    folder, name = posixpath.split(main_tex)
    flag, binary = {"xelatex": ("-pdfxe", "xelatex"), "lualatex": ("-pdflua", "lualatex")}.get(
        s.engine, ("-pdf", "pdflatex"))
    q, base = shlex.quote(name), shlex.quote(posixpath.splitext(name)[0])
    # -recorder: the .fls lists the files it wrote, as latexmk's does (built.py)
    once = (f"{binary} -no-shell-escape -recorder -interaction=nonstopmode -file-line-error -synctex=1 "
            f"-halt-on-error {q}")
    lua = s.engine == "lualatex"
    tool = (f"{SAFE_TEX}if command -v latexmk >/dev/null 2>&1; then {RC}{REPO_RC_NOTE}"
            f'latexmk "$@" {flag} -interaction=nonstopmode -file-line-error -synctex=1 -halt-on-error {q}; '
            f"else {once} && {{ ! grep -q '\\\\citation' {base}.aux 2>/dev/null || bibtex {base}; }} "
            f"&& {once} && {once}; fi")
    tool = box.keep_inside(tool, RC_DIRS.replace("NAME", q), LUA_NOTE if lua else "", lua, note_made)
    if note_made:
        tool = built.recorded(main_tex, tool)
    return with_setup(f"{remote.cd_part(folder or '.')} && export {ENV} && {{ {tool}; }}", s.setup)


def pdf_path(main_tex: str) -> str:
    return posixpath.splitext(main_tex)[0] + ".pdf"


def parse_issues(log: str) -> list[LatexIssue]:
    seen, out = set(), []
    for m in ERROR_RE.finditer(log):
        key = (m.group(1), m.group(2), m.group(3))
        if key not in seen:
            seen.add(key)
            out.append(LatexIssue(posixpath.basename(m.group(1)), int(m.group(2)), m.group(3).strip()))
    return out


def issues(log: str) -> list[dict]:
    """Errors first, then warnings and bad boxes, each in the file TeX was reading then."""
    out = [{"file": posixpath.basename(link), "line": 0, "message": said, "level": "error"}
           for link, said in box.refused(log)]
    out += [{**asdict(i), "level": "error"} for i in parse_issues(log)]
    seen, files = set(), []  # what TeX has open, by the brackets in its log
    for raw in log.splitlines():
        m = WARN_RE.match(raw) or BOX_RE.match(raw)
        if m:
            level = "warning" if raw.startswith(("LaTeX", "Package", "Class")) else "box"
            msg, line = m.group(1).strip(), int(m.group(2) or 0)
            key = (level, msg, line)
            if key not in seen:
                seen.add(key)
                here = next((f for f in reversed(files) if f), "")
                out.append({"file": posixpath.basename(here), "line": line, "message": msg, "level": level})
        for b in BRACKET_RE.finditer(raw):
            if b.group() == "(":
                fm = FILE_RE.match(raw, b.start())
                files.append(fm.group(1) if fm else "")
            elif files:
                files.pop()
    return out[:200]
