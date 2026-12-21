import posixpath
import secrets
import shlex
from dataclasses import dataclass, field

from ..core.ssh import SshMaster
from ..core.text import t

# git's settings that change what it prints, pinned to its defaults for every command the Papers run, whatever the
# user's ~/.gitconfig says (git -c in the environment; a git too old for a key leaves it): the readers parse that
# output, and git apply takes the a/ and b/ of a patch
PINNED = ("diff.noprefix=false", "diff.mnemonicPrefix=false", "diff.srcPrefix=a/", "diff.dstPrefix=b/",
          "diff.relative=false", "diff.renames=true", "status.renames=true", "status.showUntrackedFiles=normal",
          "log.showSignature=false", "color.ui=false", "i18n.logOutputEncoding=UTF-8")
ENV = ("GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND='ssh -o BatchMode=yes' "
       "GIT_CONFIG_PARAMETERS=\"" + " ".join(f"'{p}'" for p in PINNED) + "\"")
LOG_FORMAT = "%h{FS}%ad{FS}%an{FS}%s"


@dataclass(frozen=True)
class Marks:
    """The markers that split one trip's outputs (sep) and a commit's fields (fs, rs, es), with a token made new for
    each trip (marks()), so that no file text, commit message, branch, folder or file name can hold one."""
    token: str

    @property
    def sep(self) -> str:
        return f"@@hpchub-{self.token}@@"

    @property
    def fs(self) -> str:
        return "\x1f" + self.token

    @property
    def rs(self) -> str:
        return "\x1e" + self.token

    @property
    def es(self) -> str:
        return "\x1d" + self.token

    def fmt(self, text: str) -> str:
        """A --format with {FS}, {RS} and {ES} in it, as git's log takes it."""
        return text.format(FS="%x1f" + self.token, RS="%x1e" + self.token, ES="%x1d" + self.token)

    def ref_fmt(self, text: str) -> str:
        """fmt() for for-each-ref, whose hex escape is %1f, not %x1f."""
        return text.format(FS="%1f" + self.token, RS="%1e" + self.token, ES="%1d" + self.token)

    def parts(self, text: str, n: int) -> list[str]:
        """The outputs of a script whose commands are joined by `echo {sep}`."""
        return (text.split(self.sep + "\n") + [""] * n)[:n]


def marks() -> Marks:
    return Marks(secrets.token_hex(8))


_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def unquote(name: str) -> str:
    """A path as git prints it -> the path. git puts a name in double quotes with C escapes when it must (a TAB,
    a newline, a quote or a backslash always; each byte over 0x7f as \\ooo unless core.quotePath is false, which
    leaves the letters as they are); any other name is printed as it is (git-config(1) core.quotePath)."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name
    out, s, i = bytearray(), name[1:-1], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            d = s[i + 1]
            if d in _ESCAPES:
                out.append(_ESCAPES[d])
                i += 2
                continue
            if len(s) >= i + 4 and all(x in "01234567" for x in s[i + 1:i + 4]):
                out.append(int(s[i + 1:i + 4], 8) & 0xFF)
                i += 4
                continue
        out += _utf8(c)
        i += 1
    return out.decode("utf-8", "replace")


def _utf8(c: str) -> bytes:
    try:
        return c.encode("utf-8", "surrogateescape")  # a byte the output's decoding could not read goes back as is
    except UnicodeEncodeError:
        return "\ufffd".encode()


def quoted_end(s: str) -> int:
    """Where the quoted name at the start of s ends (the index after its closing quote), or -1."""
    i = 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
        elif s[i] == '"':
            return i + 1
        else:
            i += 1
    return -1


def names(text: str) -> list[str]:
    """Output with one path a line (--name-only, ls-files, merge-tree --name-only) -> the paths. A name with a
    newline in it comes quoted, so lines are names (split on \\n only: str.splitlines also splits on \\x1c-\\x1e and
    U+2028, which git leaves in a name)."""
    return [unquote(x) for x in text.split("\n") if x]


class GitError(Exception):
    pass


@dataclass
class Commit:
    hash: str
    date: str
    author: str
    subject: str


@dataclass(frozen=True)
class Change:
    """A file not committed yet, as git status says it: XY (its two status letters), its name, and for a rename or a
    copy the name it had."""
    status: str
    path: str
    old_path: str = ""


@dataclass
class RepoInfo:
    root: str = ""
    branch: str = ""
    remotes: dict[str, str] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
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


def parse_log(text: str, m: Marks) -> list[Commit]:
    return [Commit(*line.split(m.fs, 3)) for line in text.split("\n") if line.count(m.fs) == 3]


def porcelain(text: str) -> list[Change]:
    """git status --porcelain -z -> the changes, with the names as they are (-z gives a rename's or a copy's new
    name first, then the old one)."""
    out, items, i = [], text.split("\0"), 0
    while i < len(items):
        item = items[i]
        i += 1
        if len(item) < 4:
            continue
        if item[0] in "RC" or item[1] in "RC":
            old = items[i] if i < len(items) else ""
            i += 1
            out.append(Change(item[:2], item[3:], old))
        else:
            out.append(Change(item[:2], item[3:]))
    return out


def info(ssh: SshMaster, folder: str) -> RepoInfo:
    m = marks()
    sep, G = m.sep, f"{ENV} git -C {shlex.quote(folder)}"
    script = (f"{G} rev-parse --show-toplevel || exit 3; echo {sep}; "
              f"{G} branch --show-current; echo {sep}; "
              f"{G} remote -v; echo {sep}; "
              f"{G} status --porcelain -z; echo {sep}; "
              f"{G} log --date=short --pretty=format:{shlex.quote(m.fmt(LOG_FORMAT))} -n 200"
              " 2>/dev/null; true")  # a new repository has no commits yet: no history, not an error
    res = ssh.run(script, timeout=60)
    if res.returncode == 3:
        return RepoInfo()
    if res.returncode != 0:
        raise GitError(res.stderr.strip() or t("backend.latex.gitFailed"))
    parts = m.parts(res.stdout, 5)
    return RepoInfo(root=parts[0].strip(), branch=parts[1].strip(), remotes=parse_remotes(parts[2]),
                    changes=porcelain(parts[3].rstrip("\n")), history=parse_log(parts[4], m))


BUILD_FILES = ("aux", "log", "out", "toc", "fls", "fdb_latexmk", "synctex.gz", "bbl", "blg", "lof", "lot", "nav", "snm")


LEFT_OUT = "hpc-hub-left-out: "


def _new_built(main_tex: str) -> str:
    """Shell that sets $new to the files the last build of main_tex wrote that git doesn't have yet, a line each.

    Only the main file's own <base>.fls next to it counts, and only while git doesn't track it: that is the list TeX
    keeps of what it read (INPUT) and wrote (OUTPUT). A file in it may still be one of yours, so only a new file, not
    a PDF, not one git tracks and not one the build also read, is a candidate. Every name is a literal path, and a
    relative one is from the main file's folder, where the build runs."""
    fls = posixpath.splitext(main_tex)[0] + ".fls"
    return (f"fls={shlex.quote(fls)}; d={shlex.quote(posixpath.dirname(main_tex))}; new=; "
            'if [ -f "$fls" ] && ! git ls-files --error-unmatch -- ":(literal)$fls" >/dev/null 2>&1; then '
            'new=$(sed -n "s/^OUTPUT //p" "$fls" | sort -u | while IFS= read -r o; do '
            # no case: macOS's bash 3.2 reads its pattern's ) as the end of $(
            '{ [ -n "$o" ] && [ "${o%.pdf}" = "$o" ]; } || continue; '
            'if [ "${o#/}" != "$o" ]; then p=$o; else p="$d/$o"; fi; '
            'grep -qxF -e "INPUT $o" -e "INPUT $p" "$fls" && continue; '
            '[ -f "$p" ] || continue; '
            'git ls-files --error-unmatch -- ":(literal)$p" >/dev/null 2>&1 && continue; '
            'printf "%s\\n" "$p"; done); fi; ')


def _leave_out(folder: str) -> str:
    """Shell, after git add: unstage each file in $new that the add staged as new (one outside the repository or
    already in HEAD is not), printing LEFT_OUT and its name from folder."""
    return ('printf "%s\\n" "$new" | while IFS= read -r p; do [ -n "$p" ] || continue; '
            '[ -n "$(git diff --cached --name-only --diff-filter=A -- ":(literal)$p" 2>/dev/null)" ] || continue; '
            f'git update-index --force-remove -- "$p" || exit 1; f={shlex.quote(folder.rstrip("/"))}; '
            f'echo "{LEFT_OUT}${{p#"$f"/}}"; done')


def left_out(output: str) -> list[str]:
    """The files commit_all left out, from its output."""
    return [line[len(LEFT_OUT):] for line in output.splitlines() if line.startswith(LEFT_OUT)]


def commit_all(ssh: SshMaster, folder: str, message: str, main_tex: str = "") -> str:
    """Stage everything except LaTeX build files, then commit. With main_tex, the new files its last build wrote
    stay out (_new_built): the build makes them, and one you want in the repository you commit by name."""
    skip = " ".join(shlex.quote(f":!*.{ext}") for ext in BUILD_FILES)
    built, leave = (_new_built(main_tex), f"{{ {_leave_out(folder)}; }} && ") if main_tex else ("", "")
    res = ssh.run(f"cd {shlex.quote(folder)} && export {ENV} && {built}git add -A -- . {skip} && {leave}"
                  f"git commit -m {shlex.quote(message)}", timeout=120)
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
