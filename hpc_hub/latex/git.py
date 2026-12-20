import shlex
from dataclasses import dataclass, field

from ..core.ssh import SshMaster
from ..core.text import t

ENV = "GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND='ssh -o BatchMode=yes'"
LOG_FORMAT = "%h%x09%ad%x09%an%x09%s"


class GitError(Exception):
    pass


@dataclass
class Commit:
    hash: str
    date: str
    author: str
    subject: str


@dataclass
class RepoInfo:
    root: str = ""
    branch: str = ""
    remotes: dict[str, str] = field(default_factory=dict)
    changes: list[str] = field(default_factory=list)
    history: list[Commit] = field(default_factory=list)


def _git(ssh: SshMaster, folder: str, args: str, timeout: float = 120) -> str:
    res = ssh.run(f"{ENV} git -C {shlex.quote(folder)} {args}", timeout=timeout)
    if res.returncode != 0:
        raise GitError(res.stderr.strip() or res.stdout.strip()
                       or t("backend.latex.gitCommandFailed", command=args.split()[0]))
    return res.stdout


def parse_remotes(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            out.setdefault(parts[0], parts[1])
    return out


def parse_log(text: str) -> list[Commit]:
    return [Commit(*line.split("\t", 3)) for line in text.splitlines() if line.count("\t") >= 3]


def info(ssh: SshMaster, folder: str) -> RepoInfo:
    sep = "@@hpchub@@"
    script = (f"{ENV} git -C {shlex.quote(folder)} rev-parse --show-toplevel || exit 3; echo {sep}; "
              f"git -C {shlex.quote(folder)} branch --show-current; echo {sep}; "
              f"git -C {shlex.quote(folder)} remote -v; echo {sep}; "
              f"git -C {shlex.quote(folder)} status --porcelain; echo {sep}; "
              f"git -C {shlex.quote(folder)} log --date=short --pretty=format:{shlex.quote(LOG_FORMAT)} -n 200"
              " 2>/dev/null; true")  # a new repository has no commits yet: no history, not an error
    res = ssh.run(script, timeout=60)
    if res.returncode == 3:
        return RepoInfo()
    if res.returncode != 0:
        raise GitError(res.stderr.strip() or t("backend.latex.gitFailed"))
    parts = (res.stdout.split(sep + "\n") + [""] * 5)[:5]
    return RepoInfo(root=parts[0].strip(), branch=parts[1].strip(), remotes=parse_remotes(parts[2]),
                    changes=[c for c in parts[3].splitlines() if c.strip()], history=parse_log(parts[4]))


BUILD_FILES = ("aux", "log", "out", "toc", "fls", "fdb_latexmk", "synctex.gz", "bbl", "blg", "lof", "lot", "nav", "snm")


LEFT_OUT = "hpc-hub-left-out: "
# The files the last build wrote (the OUTPUT lines of each .fls, latexmk's and the engine's by hand), but PDFs, stay
# out of a commit of everything: the build makes them, and one you want in the repository you commit by name. A
# relative OUTPUT is from the run's PWD. Prints LEFT_OUT and the name for each one it unstaged.
LEAVE_OUT_BUILT = (
    'h=$(git rev-parse -q --verify HEAD); '
    "find . -name .git -prune -o -name '*.fls' -type f -print | while IFS= read -r fls; do "
    'd=$(sed -n "s/^PWD //p" "$fls" | head -n 1); '
    'case "$fls" in ./*/*) r="${fls#./}"; r="${r%/*}/";; *) r="";; esac; '
    'sed -n "s/^OUTPUT //p" "$fls" | sort -u | while IFS= read -r o; do '
    'case "$o" in *.pdf) continue;; /*) p=$o; r=;; *) [ -n "$d" ] || continue; p="$d/$o";; esac; '
    'git diff --cached --quiet -- "$p" 2>/dev/null; [ $? -eq 1 ] || continue; '  # staged and not as in HEAD
    '{ if [ -n "$h" ]; then git reset -q -- "$p"; else git update-index --force-remove -- "$p"; fi; } '
    f'|| exit 1; echo "{LEFT_OUT}$r$o"; done || exit 1; done')


def left_out(output: str) -> list[str]:
    """The files commit_all left out, from its output."""
    return [line[len(LEFT_OUT):] for line in output.splitlines() if line.startswith(LEFT_OUT)]


def commit_all(ssh: SshMaster, folder: str, message: str) -> str:
    """Stage everything except LaTeX build files and what the last build wrote (LEAVE_OUT_BUILT), then commit."""
    skip = " ".join(shlex.quote(f":!*.{ext}") for ext in BUILD_FILES)
    res = ssh.run(f"cd {shlex.quote(folder)} && export {ENV} && git add -A -- . {skip} && {{ {LEAVE_OUT_BUILT}; }} "
                  f"&& git commit -m {shlex.quote(message)}", timeout=120)
    if res.returncode != 0:
        raise GitError(res.stderr.strip() or res.stdout.strip()
                       or t("backend.latex.gitCommandFailed", command="commit"))
    return res.stdout


def commit_paths(ssh: SshMaster, folder: str, message: str, paths: list[str]) -> str:
    """Commit only these files (paths from the repository's top), new and deleted ones too; the rest stays as it
    is. For a change split into several commits."""
    if not paths or any(p.startswith("/") or ".." in p.split("/") for p in paths):
        raise GitError(t("backend.latex.badPath"))
    specs = " ".join(shlex.quote(f":(top,literal){p}") for p in paths)
    return _git(ssh, folder, f"add -A -- {specs} && {ENV} git -C {shlex.quote(folder)} commit -q "
                             f"-m {shlex.quote(message)} -- {specs}")


def _net(ssh: SshMaster, folder: str, args: str) -> str:
    from . import github  # it builds on this module
    res = ssh.run(github.net(folder, args), timeout=300)
    if res.returncode != 0:
        err = res.stderr.strip() or res.stdout.strip()
        raise github.explain(ssh, folder, "", err) or GitError(
            err or t("backend.latex.gitCommandFailed", command=args.split()[0]))
    return res.stdout


def pull(ssh: SshMaster, folder: str) -> str:
    return _net(ssh, folder, "pull --ff-only")


def push(ssh: SshMaster, folder: str) -> str:
    return _net(ssh, folder, "push")


def show(ssh: SshMaster, folder: str, commit: str) -> str:
    if not all(c in "0123456789abcdef" for c in commit):
        raise GitError(t("backend.latex.badCommitId"))
    return _git(ssh, folder, f"show --stat --patch --no-color {shlex.quote(commit)} | head -c 400000")
