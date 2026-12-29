"""Safe push: pull first, with your changes not committed yet put aside, push, then bring your changes back."""

import posixpath
import shlex
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ...core import applog
from ...core.file_names import shown_name
from ...core.ssh import SshMaster
from ...core.text import Text, message, t, tn
from ...files import remote_fs
from .. import github
from ..files_now import Moved, Refused
from ..git import ENV, GitError
from ..git_shell import LostConnection, feed, g, marks, run
from ..saved import to_bytes, to_text
from . import aside
from .record import clear, load, save, where
from .spots import blocks, resolve
from .status import status, unmerged, why, why_not_pushed
from .stop import listed, release

Step = Callable[[str], None]


class WhereTo(GitError):
    """Your branch follows a branch with another name: which of the two the push goes to is your choice."""
    kind = "push-where"

    def __init__(self, branch: str, target: str, remote: str):
        super().__init__(t("backend.latex.sync.pushWhere", branch=branch, target=target, remote=remote))
        self.details = {"branch": branch, "target": target, "remote": remote}


def start(ssh: SshMaster, folder: str, push: bool, step: Step, to: str = "") -> dict:
    """Push (or with push False, Get the latest) safely. Returns the end ({done: True, ...}) or, paused on spots to
    settle, the status. to: for a branch that follows one with another name, push to "own" (a branch with its name)
    or "upstream" (the one it follows); "" raises WhereTo."""
    if st := load(ssh, folder):
        if st.get("paused"):
            return status(ssh, folder) or {}
        if st["stage"] in ("push", "back"):
            return go_on(ssh, folder, step)
        with _minding(ssh, st):  # the last one was cut off in the pull: everything back, then again
            _undo(ssh, st)
    written = st["written"] if st else []
    with _minding(ssh, {"written": written}):
        st = {**_look(ssh, folder, push, to), "written": written}
    with _minding(ssh, st):
        return _pull(ssh, st, step)


def _one_line(e: Exception) -> str:
    """What an error says, git's own words cut to the reason."""
    said = message(e)
    return said if isinstance(said, Text) else why(said)


@contextmanager
def _minding(ssh: SshMaster, st: dict) -> Iterator[None]:
    """An error says where text is that is in no file any more. A sync whose branch or commits changed outside the
    app ends here, with everything as it is."""
    try:
        yield
    except Moved as e:
        raise GitError(release(ssh, st)) from e
    except GitError as e:
        if isinstance(e, LostConnection) and st.get("aside"):
            e.args = (t("backend.latex.sync.lost"),)
        if st["written"] and getattr(message(e), "key", "") != "backend.latex.sync.alsoKept":
            e.args = (t("backend.latex.sync.alsoKept", error=_one_line(e), version=listed(st["written"])),)
        raise


def _undo(ssh: SshMaster, st: dict) -> None:
    """Everything as it was before the pull, and the sync is over; st["written"] names what is not in the files."""
    end = aside.undo(ssh, st)
    st["written"] = [*st["written"], *([st["version"]] if end["kept"] else []), *end["written"]]
    clear(ssh, st)


def _look(ssh: SshMaster, folder: str, push: bool, to: str) -> dict:
    root, gitdir = where(ssh, folder)
    G, m, d = g(root), marks(), shlex.quote(gitdir)
    p = m.parts(run(ssh, f"; echo {m.sep}; ".join([
        f"b=$({G} branch --show-current); echo \"$b\"",
        f"{G} for-each-ref --format='%(upstream)' \"refs/heads/$b\"",
        f"{G} remote",
        f"{G} rev-parse -q --verify HEAD",
        f"ls -d {d}/rebase-merge {d}/rebase-apply {d}/MERGE_HEAD {d}/CHERRY_PICK_HEAD {d}/REVERT_HEAD 2>/dev/null",
        f"{G} config --get \"branch.$b.remote\"",
        f"{G} config --get \"branch.$b.merge\"",
        f"{G} config --get \"branch.$b.hpcHubPush\"; {G} config --get push.default",
        f"{G} rev-list --count '@{{u}}..HEAD' 2>/dev/null",
        f"{G} config --get \"branch.$b.pushRemote\" || {G} config --get remote.pushDefault"]) + "; true"), 10)
    branch, up, remotes, head, middle, remote, into, asked, ahead, to_remote = (x.strip() for x in p)
    if not branch:
        raise GitError(t("backend.latex.sync.notOnBranch"))
    if middle:
        raise GitError(t("backend.latex.sync.midMerge"))
    own = f"refs/heads/{branch}"
    # a branch that follows another one here (remote ".") has nothing on origin yet
    tracking = up.startswith("refs/remotes/") and remote in remotes.split() and into.startswith("refs/heads/")
    if not tracking:
        remote, into = "origin" if "origin" in remotes.split() else "", own
    if not remote:
        raise GitError(t("backend.latex.sync.noRemote"))
    if not head:
        raise GitError(t("backend.latex.sync.noCommitYet"))
    to_remote = to_remote or remote
    if to_remote != remote:  # you set another remote to push to, a fork: the branch has its own name there
        into = own
    if push and tracking and into != own and int(ahead or 0) and not {"upstream", "tracking"} & set(asked.split()):
        if to not in ("own", "upstream"):
            raise WhereTo(branch, into.removeprefix("refs/heads/"), remote)
        if to == "own":
            tracking, into = False, own
    if not tracking:
        up = f"refs/remotes/{remote}/{branch}"
    return {"push": push, "root": root, "git_dir": gitdir, "branch": branch, "remote": remote, "up": up,
            "upstream": up.removeprefix("refs/remotes/"), "into": into, "tracking": tracking, "orig": head,
            "aside": "", "stage": "aside", "paused": False, "changes": 0, "tip": "", "came": "",
            "written": [], "pulled": 0, "pulled_by": "", "pulled_at": 0, "pushed": 0, "said": "",
            "files": [], "whole": [], "kept": [], "left": "",
            "remember": to == "upstream" and into != own, "join": False, "yours": False, "marks": 7,
            "to_remote": to_remote, "at": "",
            "to_up": f"refs/remotes/{to_remote}/{branch}" if to_remote != remote else up,
            "version": "Before push" if push else "Before getting the latest"}


def _run(ssh: SshMaster, command: str) -> subprocess.CompletedProcess:
    """A long command; LostConnection when nobody can say how it ended."""
    try:
        res = ssh.run(command, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise LostConnection(t("backend.latex.sync.noAnswer")) from e
    if res.returncode == 255:
        raise LostConnection(res.stderr.strip() or t("backend.latex.sync.noAnswer"))
    return res


def _has(ssh: SshMaster, st: dict, ref: str) -> bool:
    return _run(ssh, f"{g(st['root'])} rev-parse -q --verify {shlex.quote(ref)}").returncode == 0


def _pull(ssh: SshMaster, st: dict, step: Step) -> dict:
    G, up = g(st["root"]), shlex.quote(st["up"])
    step(t("backend.latex.sync.getLatest"))
    try:
        res = _run(ssh, github.net(st["root"], f"fetch -q {shlex.quote(st['remote'])}"))
        said, failed = res.stderr, res.returncode != 0
    except LostConnection as e:
        said, failed = str(e), True
    if failed:  # no file was touched yet
        error = said.strip().splitlines()[-1] if said.strip() else t("backend.latex.sync.noAnswer")

        def reach(error):
            return t("backend.latex.sync.couldNotReach", remote=st["remote"], error=error)
        raise github.explain(ssh, st["root"], st["remote"], said, reach) or GitError(reach(error))
    if not _has(ssh, st, st["up"]):  # a new branch: nothing to pull
        return _push(ssh, st, step)
    m = marks()
    p = m.parts(run(ssh, f"{G} rev-list --count HEAD..{up}; echo {m.sep}; {G} rev-list --count {up}..HEAD; "
                         f"echo {m.sep}; {G} log -1 --format={shlex.quote(m.fmt('%an{FS}%ct{FS}%H'))} {up}"), 3)
    incoming, ahead = int(p[0].strip() or 0), int(p[1].strip() or 0)
    who = p[2].strip("\n").split(m.fs)
    if len(who) == 3:
        st.update(pulled_by=who[0], pulled_at=int(who[1]), came=who[2])
    st["pulled"] = incoming
    if not incoming:
        return _push(ssh, st, step)  # your changes stay where they are
    try:
        if ahead:
            st["join"] = _to_join(ssh, st, ahead)
        _put_aside(ssh, st, step)
        if ahead:
            if not _replay(ssh, st, _first(st)):
                return _pause(ssh, st)
        else:
            res = _run(ssh, _git(st, f"merge -q --ff-only --no-overwrite-ignore {shlex.quote(st['came'])}"))
            if res.returncode != 0:
                raise GitError(t("backend.latex.sync.notIn", error=why(res.stderr)))
    except LostConnection as e:
        if st["stage"] == "aside":  # no file was touched yet: nothing to finish or to put back
            clear(ssh, st)
        raise GitError(t("backend.latex.sync.lost")) from e
    except Refused:  # no file was touched, so what is in them stays
        clear(ssh, st)
        raise
    except Exception as e:
        _put_back(ssh, st, e)
        raise
    return _push(ssh, st, step)


def _to_join(ssh: SshMaster, st: dict, ahead: int) -> bool:
    """Your commits are merged with what came in, not put on top of it: a rebase drops what was written in a merge
    commit, and changes commits that are on the remote you push to already."""
    G, new = g(st["root"]), f"{shlex.quote(st['up'])}..HEAD"
    if int(run(ssh, f"{G} rev-list --count --merges {new}")):
        return True
    return st["to_up"] != st["up"] and _has(ssh, st, st["to_up"]) and \
        int(run(ssh, f"{G} rev-list --count {new} {shlex.quote('^' + st['to_up'])}")) < ahead


def _first(st: dict) -> str:
    """The command that joins your commits with what came in. A rebase otherwise: they were never pushed, and the
    history stays one line; --merge, as git before 2.26 has another way that can drop a change without a word."""
    if not st["join"]:
        return "rebase -q --merge " + shlex.quote(st["came"])
    # the commit that was looked at, as origin's branch can move any time; the message is git's own for that branch
    into = "" if st["branch"] in ("main", "master") else f" into {st['branch']}"
    said = shlex.quote(f"Merge remote-tracking branch '{st['upstream']}'{into}")
    return f"merge -q --no-ff --commit --no-edit -m {said} {shlex.quote(st['came'])}"


def _next(st: dict) -> str:
    return "commit -q --no-edit --no-verify" if st["join"] else "rebase --continue"


def _put_aside(ssh: SshMaster, st: dict, step: Step) -> None:
    written = st["written"]
    try:
        for _ in range(3):
            n = aside.put(ssh, st)
            if n:
                step(tn("backend.latex.sync.putAside", n))
            # noted before the files are touched, so that a later try says it too
            st.update(stage="pull", written=[*written, *st["held"]])
            save(ssh, st)
            if not st["aside"] or aside.clear(ssh, st):
                st["marks"] = aside.marks(ssh, st)
                return
            st["stage"] = "aside"  # something wrote in the files just now: a new copy
        raise Refused(t("backend.latex.sync.stillChanging"))
    except Refused:
        st["written"] = written  # nothing was taken out
        raise


def _put_back(ssh: SshMaster, st: dict, error: Exception) -> None:
    """Everything as it was, after an error in the pull."""
    try:
        if load(ssh, st["root"]):
            _undo(ssh, st)
        clear(ssh, st)
    except Moved:
        raise
    except Exception as e:  # noqa: BLE001 (the first error is the one to say, with where the changes are)
        getattr(ssh, "log", applog.note)(f"Sync: putting everything back in {st['root']} failed: {message(e)}")
        raise GitError(_waiting(st, _one_line(error))) from error


def _waiting(st: dict, error: str | Text) -> Text:
    error = str(error).removesuffix(".")  # the text goes on with a full stop of its own
    return t("backend.latex.sync.notBack", error=error, version=st["version"]) if st["aside"] \
        else t("backend.latex.sync.notBackClean", error=error)


def _note(ssh: SshMaster, st: dict) -> None:
    """Note where the sync stands once your changes are out of the files."""
    try:
        save(ssh, st)
    except GitError as e:
        raise GitError(_waiting(st, _one_line(e))) from e


def _git(st: dict, args: str) -> str:
    # with git's own log of the branch on: aside.STANDS reads in it who moved the branch
    longer = f"-c core.attributesFile={shlex.quote(st['git_dir'] + '/hpc-hub/attributes')} " if st["marks"] > 7 else ""
    return (f"cd {shlex.quote(st['root'])} && LC_ALL=C {ENV} GIT_EDITOR=true GIT_REFLOG_ACTION='{aside.BY}' "
            f"git -c core.logAllRefUpdates=true -c merge.conflictStyle=diff3 {longer}{args}")


# "yes" while git's rebase or merge goes on, "yes" for files to settle, HEAD when the last to move it was a rebase, and
# "yes" when git's log has a commit of yours since the sync's rebase began
WHERE = aside.HEAD + r"""
{ [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ] || [ -e "$gd/MERGE_HEAD" ]; } &&
  printf 'yes\0' || printf 'no\0'
[ -z "$(git ls-files -u | head -c 1)" ] || printf yes
printf '\0'
case $(git log -g -1 --format=%gs HEAD -- 2> /dev/null) in rebase*) git rev-parse HEAD | tr -d '\n' ;; esac
printf '\0'
git log -g --format=%gs HEAD -- 2> /dev/null | awk -v by="BY" '
  index($0, by " (start)") == 1 { printf "%s", yours; exit } index($0, by) != 1 && !/^checkout:/ { yours = "yes" }'
printf '\0'
""".replace("BY", aside.BY)


def _replay(ssh: SshMaster, st: dict, args: str) -> bool:
    """Put your commits on top of the latest; False when git stopped on files to settle."""
    for _ in range(1000):
        res = _run(ssh, _git(st, args))
        going, unsettled, st["at"], yours = feed(ssh, WHERE, [st["root"]])
        st["yours"] = st["yours"] or bool(yours)
        if going == "no":
            if res.returncode != 0:
                raise GitError(t("backend.latex.sync.notOnTopWhy", error=why(res.stderr)))
            return True
        if unsettled:
            return False
        said = "" if st["join"] else res.stdout + res.stderr
        empty = any(x in said for x in ("No changes", "nothing to commit", "is now empty"))
        if not empty and args != _first(st):
            break
        args = "rebase --skip" if empty else _next(st)  # empty: your commit is in what came in
    raise GitError(t("backend.latex.sync.notOnTopWhy", error=why(res.stderr)))


def _pause(ssh: SshMaster, st: dict) -> dict:
    st.update(paused=True, left=aside.tree(ssh, st), as_came=aside.sums(ssh, st) if st["stage"] == "pull" else {})
    _note(ssh, st)
    return status(ssh, st["root"]) or {}


def _push(ssh: SshMaster, st: dict, step: Step) -> dict:
    to_up, to_remote = st["to_up"] or st["up"], st["to_remote"] or st["remote"]
    G, up, remote = g(st["root"]), shlex.quote(to_up), shlex.quote(to_remote)
    if not st["push"]:
        return _back(ssh, st, step)
    if not st["tip"]:  # the commit to push: the branch may be another one, or have more of them, by the next try
        st["tip"] = aside.look(ssh, st)[1]
    tip = shlex.quote(st["tip"])
    known = _has(ssh, st, to_up)
    count = f"{up}..{tip}" if known else f"{tip} --not --remotes"
    ahead = int(run(ssh, f"{G} rev-list --count {count}").strip() or 0) or (0 if known else 1)
    if ahead:
        if st["aside"]:
            st["stage"] = "push"
            _note(ssh, st)
        step(tn("backend.latex.sync.pushYour", ahead))
        try:
            res = _run(ssh, github.net(st["root"], f"push -q {remote} {tip}:{shlex.quote(st['into'])}"))
        except LostConnection as e:
            raise GitError(t("backend.latex.sync.lost")) from e
        if res.returncode != 0:
            st["said"] = res.stderr.strip() or t("backend.latex.sync.pushFailed")
        else:
            st["pushed"] = ahead
            if not st["tracking"] and to_remote == st["remote"]:  # what push -u does for a branch
                key = shlex.quote("branch." + st["branch"])
                run(ssh, f"{G} config {key}.remote {remote} && {G} config {key}.merge {shlex.quote(st['into'])}")
            if st["remember"]:
                ssh.run(f"{G} config {shlex.quote('branch.' + st['branch'] + '.hpcHubPush')} upstream", timeout=30)
    return _back(ssh, st, step)


def _back(ssh: SshMaster, st: dict, step: Step) -> dict:
    if st["aside"]:
        step(t("backend.latex.sync.bringBack"))
        st.update(stage="back", paused=False)
        _note(ssh, st)
        try:
            st.update(aside.bring(ssh, st))
        except Moved:
            raise
        except GitError as e:
            raise GitError(_waiting(st, _one_line(e))) from e
        st["written"] += [*([st["version"]] if st["bare"] else []), *st["held"]]
        if st["files"] or st["whole"]:
            return _pause(ssh, st)
    return _end(ssh, st)


def _end(ssh: SshMaster, st: dict) -> dict:
    clear(ssh, st)
    kept = len(st["kept"])
    if st["said"]:
        back = bool(st["aside"]) and not kept
        said = github.explain(ssh, st["root"], st["to_remote"] or st["remote"], st["said"], lambda error: t(
            "backend.latex.sync.nothingPushedSaidBack" if back else "backend.latex.sync.nothingPushedSaid",
            error=error))
        if said:
            raise said
        error = why_not_pushed(st["said"])
        if kept:
            raise GitError(t("backend.latex.sync.nothingPushedKept", error=error, version=st["version"]))
        raise GitError(t("backend.latex.sync.nothingPushedBack", error=error) if back
                       else t("backend.latex.sync.nothingPushed", error=error))
    return {"done": True, "push": st["push"], "branch": st["branch"], "pulled": st["pulled"],
            "pulled_by": st["pulled_by"], "pushed": st["pushed"], "back": max(0, st["changes"] - kept), "kept": kept,
            "version": st["version"] if kept else "", "written": listed(st["written"])}


def settle(ssh: SshMaster, folder: str, path: str, picks: list[dict]) -> dict | None:
    """Settle every spot of one file; in the pull it is then marked settled for git."""
    st = load(ssh, folder)
    if not st:
        raise GitError(t("backend.latex.sync.nothingToSettle"))
    if path.startswith("/") or ".." in path.split("/"):
        raise GitError(t("backend.latex.badPath"))
    with _minding(ssh, st):
        if aside.look(ssh, st)[0] == "other":
            raise Moved(t("backend.latex.sync.movedOnClean"))
        return _settle(ssh, folder, st, path, picks)


def _settle(ssh: SshMaster, folder: str, st: dict, path: str, picks: list[dict]) -> dict | None:
    pull = st["stage"] == "pull"
    now = [s for s in (status(ssh, folder) or {}).get("spots", []) if s["path"] == path]
    if not now:  # nothing to settle in it: git add would take any file, an ignored one too
        raise GitError(t("backend.latex.sync.nothingToSettle"))
    if "whole" in now[0]:
        take = picks[0].get("take") if len(picks) == 1 else ""
        if take not in ("mine", "theirs"):
            raise GitError(t("backend.latex.sync.pickEverySpot"))
        sides = unmerged(ssh, st)[path] if pull else next(w for w in st["whole"] if w["path"] == path)
        if aside.settle(ssh, st, path, sides[take], sides["theirs" if take == "mine" else "mine"], pull):
            st["written"].append("Before settling")
        st["whole"] = [w for w in st["whole"] if w["path"] != path]
        save(ssh, st)
        return status(ssh, folder)
    seen: list = []  # the spots as first read: a pick is for the same spot, also when the file is read again
    for _ in range(5):
        was = remote_fs.read_bytes(ssh, posixpath.join(st["root"], path))
        text = to_text(was)
        seen.append([(b["mine"], b["theirs"]) for b in blocks(text, st["marks"], pull and st["join"])])
        if seen[-1] != seen[0]:
            raise GitError(t("backend.latex.saved.changedSince"))
        new = to_bytes(resolve(text, picks, st["marks"], pull and st["join"]))
        if aside.write(ssh, st, path, was, new, pull):
            return status(ssh, folder)
    raise GitError(t("backend.latex.saved.keepsChanging"))


# The files settled in the editor go in git too, and those that both sides took away. A file changed besides them is
# said: git would stop on it.
SETTLED = aside.HEAD + r"""
git ls-files -u -z | while IFS= read -r -d '' e; do printf '%s\0' "${e#*$'\t'}"; done | sort -zu > "$tmp/files"
while IFS= read -r -d '' f; do
  if exists "$f"; then lit add -f -- "$f"; else git update-index --force-remove -- "$f"; fi || exit 1
done < "$tmp/files"
git update-index -q --refresh > /dev/null 2>&1
git diff-files -z --name-only
"""


def go_on(ssh: SshMaster, folder: str, step: Step) -> dict:
    """After the spots are settled, or after it was cut off: finish the pull, push, bring your changes back."""
    st = load(ssh, folder)
    if not st:
        raise GitError(t("backend.latex.sync.nothingToContinue"))
    if not st.get("paused") and st["stage"] in ("aside", "pull"):
        return _again(ssh, folder, st, step)
    with _minding(ssh, st):
        how, tip = aside.look(ssh, st)
        pushed_on = st["tip"] and ssh.run(f"{g(st['root'])} merge-base --is-ancestor "
                                          f"{shlex.quote(st['tip'])} {shlex.quote(tip)}",
                                          timeout=30).returncode == 0
        if how == "other" or (st["stage"] != "pull" and (how == "rebase" or (st["tip"] and not pushed_on))):
            raise Moved(t("backend.latex.sync.movedOnClean"))
        if how == "added" and st["stage"] == "pull" and not st["yours"]:
            st["yours"] = True  # noted before git goes on: from here nothing goes back to before your commit
            save(ssh, st)
        return _go_on(ssh, folder, st, step)


def _again(ssh: SshMaster, folder: str, st: dict, step: Step) -> dict:
    return start(ssh, folder, st["push"], step, "upstream" if st["tracking"] else "own")


def _go_on(ssh: SshMaster, folder: str, st: dict, step: Step) -> dict:
    if not st.get("paused"):
        return _push(ssh, st, step) if st["stage"] == "push" else _back(ssh, st, step)
    if (status(ssh, folder) or {}).get("spots"):
        raise GitError(t("backend.latex.sync.settleFirst"))
    if st["stage"] == "back":
        return _end(ssh, st)
    if feed(ssh, WHERE, [st["root"]])[0] == "yes":
        wrote = feed(ssh, SETTLED, [st["root"]])
        if wrote:
            raise GitError(t("backend.latex.sync.wroteSince", file=shown_name(wrote[0])))
        if aside.ready(ssh, st):
            st["written"].append("Before going on")
            save(ssh, st)
        try:
            if not _replay(ssh, st, _next(st)):
                return _pause(ssh, st)
        except LostConnection as e:
            raise GitError(t("backend.latex.sync.lost")) from e
    elif ssh.run(f"{g(st['root'])} merge-base --is-ancestor {shlex.quote(st['came'] or st['up'])} HEAD",
                 timeout=30).returncode != 0:
        st["paused"] = False  # someone ended git's rebase in a terminal, without what came in: again from the start
        save(ssh, st)
        return _again(ssh, folder, st, step)
    st["paused"] = False
    return _push(ssh, st, step)
