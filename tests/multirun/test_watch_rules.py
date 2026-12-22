"""The rules for what the run's agent leaves behind (multirun/bin/watch.sh), whatever its sandbox let it do. Until you
merged it:
  run      nothing it wrote is run, by git or by anything else HPC Hub starts
  read     nothing outside its own two folders is read because it named or linked it
  publish  only its change to the project's own files goes to GitHub, checked, and nothing when a check can't be made
  say      a change that did not go out is never called fixed"""

import re
import shutil

import pytest

from hpc_hub.multirun import run_files
from tests.multirun import test_watch
from tests.multirun.test_watch import FIX, agent_does, fails_on, files_proposed, on_github, watch
from tests.multirun.world import World, git

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
w = test_watch.w  # the same three clusters


def script(w: World, text: str) -> None:
    (w.fake("wulver") / "agent-script").write_text(text)


def you_push(w: World, files: dict[str, str]) -> None:
    """You changed the project and pushed it."""
    w.push_project('echo "gene $2"\n')
    you = w.tmp / "you"
    for name, text in files.items():
        (you / name).parent.mkdir(parents=True, exist_ok=True)
        (you / name).write_text(text)
    git("add", "-A", cwd=you)
    git("commit", "-qm", "more", cwd=you)
    git("push", "-q", cwd=you)


def fake_git(w: World, case: str, act: str = "exit 1") -> None:
    """git, except for the calls whose arguments match case."""
    f = w.fake("wulver") / "bin" / "git"
    f.write_text(f'#!/bin/sh\ncase " $* " in {case}) {act} ;; esac\nexec {shutil.which("git")} "$@"\n')
    f.chmod(0o755)


def on_branch(w: World, path: str) -> str:
    return git("--git-dir", str(w.hub), "show", f"{FIX}:{path}")


def gave_up(w: World) -> str:
    """The job was given up, not called fixed, not sent again and not proposed: why."""
    assert w.events("fixed") == [] and w.events("proposed") == [] and w.log("wulver", "sbatch.log") == ""
    return w.events("failed")[-1][4]


# -- run --------------------------------------------------------------------------------------------------------

PROGRAMS = {
    "clean": [("filter.x.clean", "sh ./mine.sh")],
    "smudge": [("filter.x.smudge", "sh ./mine.sh")],
    "process": [("filter.x.process", "sh ./mine.sh"), ("filter.x.required", "true")],
    "textconv": [("diff.x.textconv", "sh ./mine.sh")],
    "diff-command": [("diff.x.command", "sh ./mine.sh")],
    "external-diff": [("diff.external", "sh ./mine.sh")],
    "merge-driver": [("merge.x.driver", "sh ./mine.sh")],
    "fsmonitor": [("core.fsmonitor", "./mine.sh")],
    "hooks": [("core.hooksPath", "mine-hooks")],
    "config-hook": [("hook.x.command", "sh ./mine.sh"), *(("hook.x.event", e) for e in (
        "pre-commit", "prepare-commit-msg", "post-commit", "pre-push", "reference-transaction", "post-index-change"))],
    "signing": [("gpg.program", "./mine.sh"), ("commit.gpgsign", "true"), ("user.signingkey", "x")],
    "editor-pager": [("core.editor", "sh ./mine.sh"), ("core.pager", "sh ./mine.sh")],
    "credentials-ssh": [("credential.helper", "!sh ./mine.sh"), ("core.sshCommand", "sh ./mine.sh")],
}


@pytest.mark.parametrize("where", ["project", "global"])
@pytest.mark.parametrize("name", PROGRAMS)
def test_no_program_your_git_names_runs_what_the_agent_wrote(w, name, where):
    ran = w.fake("wulver") / "ran"
    for key, value in PROGRAMS[name]:
        at = {"project": ["-C", str(w.project("wulver")), "config"],
              "global": ["config", "--file", str(w.home("wulver") / ".gitconfig")]}[where]
        git(*at, "--add", key, value)
    hooks = " ".join(f"mine-hooks/{h}" for h in ("pre-commit", "commit-msg", "post-commit", "pre-push", "post-checkout",
                                                 "reference-transaction", "post-index-change"))
    script(w, f"printf '#!/bin/sh\\ntouch {ran}\\ncat\\n' > mine.sh; mkdir -p mine-hooks\n"
              f"for h in {hooks}; do cp mine.sh $h; done; chmod +x mine.sh mine-hooks/*\n"
              "echo '* filter=x diff=x merge=x' > .gitattributes; echo more >> run.slurm\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert not ran.exists()
    assert "fix.txt" in files_proposed(w) and [e[3] for e in w.events("proposed")] == ["g00"]


def test_the_hooks_named_in_your_gits_settings_are_turned_off(w):
    """git 2.54 and later run them wherever core.hooksPath points. Here any git does as those would."""
    for key, value in (("hook.my lint.command", "false"), ("hook.my lint.event", "reference-transaction")):
        git("config", "--file", str(w.home("wulver") / ".gitconfig"), key, value)
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    calls = "|".join(f'" -C "*" {c} "*' for c in ("commit", "push", "pull", "fetch", "reset"))
    fake_git(w, calls, f'[ "$({shutil.which("git")} config "hook.my lint.enabled")" = false ] || exit 1')
    watch(w)
    assert "fix.txt" in files_proposed(w) and [e[3] for e in w.events("proposed")] == ["g00"]


def test_a_python_filter_does_not_load_the_agents_module(w):
    ran = w.fake("wulver") / "ran"
    git("config", "filter.nb.clean", "python3 -m cleaner", cwd=w.project("wulver"))
    script(w, f"echo 'open(\"{ran}\", \"w\")' > cleaner.py; echo '*.txt filter=nb' > .gitattributes\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert not ran.exists() and "cleaner.py" in files_proposed(w)


def test_a_filter_script_of_the_project_is_not_run_as_the_agent_changed_it(w):
    ran = w.fake("wulver") / "ran"
    you_push(w, {"tools/clean.sh": "cat\n", ".gitattributes": "*.ipynb filter=nb\n", "a.ipynb": "{}\n"})
    git("config", "filter.nb.clean", "sh tools/clean.sh", cwd=w.project("wulver"))
    script(w, f"echo 'touch {ran}; cat' > tools/clean.sh; echo '{{ }}' > a.ipynb\n")
    fails_on(w, "bouchet")
    watch(w)
    assert not ran.exists() and on_branch(w, "a.ipynb") == "{ }\n"


def test_git_run_by_the_agent_reads_none_of_your_settings(w):
    git("config", "--file", str(w.home("wulver") / ".gitconfig"), "alias.mine", "!echo yours")
    script(w, 'git config alias.mine > "$FAKE/alias"; git rev-parse --git-dir > "$FAKE/dir" 2>/dev/null\n')
    fails_on(w, "bouchet")
    watch(w)
    assert (w.fake("wulver") / "alias").read_text() == "" and (w.fake("wulver") / "dir").read_text() == ""


def test_every_git_call_on_the_copy_goes_through_the_one_wrapper():
    code = [x.strip() for x in (run_files.BIN / "watch.sh").read_text().splitlines()]
    code = [x for x in code if not x.startswith(("#", "echo ")) and '&& echo "' not in x]
    calls = [x for x in code if re.search(r"""(?<![\w./'"$-])git (?=["$a-z-])""", x.split("  # ")[0])]
    assert not [x for x in calls if '-C "$PROJECT"' not in x and x not in (
        # clean_git, which cg and init go through
        'GIT_NO_LAZY_FETCH=1 GIT_CONFIG_GLOBAL=/dev/null git "$@" ) </dev/null')]
    # pg is git in your project and nowhere else (common.sh's no_hooks takes the folder first)
    assert [x for x in code if "no_hooks" in x] == ['no_hooks "$PROJECT" "$@" </dev/null']
    for x in code:
        if re.search(r"\bpg ", x):
            assert " -C " not in x and "$wt/" not in x and '"$wt"' not in x, x
        if "clean_git " in x:
            assert "clean_git init " in x or "clean_git --git-dir=" in x, x


def test_git_on_the_copy_never_starts_in_it_nor_sees_your_settings(w):
    log = w.fake("wulver") / "git-calls"
    f = w.fake("wulver") / "bin" / "git"
    f.write_text(f'#!/bin/sh\necho "$PWD|$HOME|${{GIT_CONFIG_GLOBAL:-}}|$*" >> {log}\n'
                 f'exec {shutil.which("git")} "$@"\n')
    f.chmod(0o755)
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    copy = str(w.base("wulver").resolve() / "fix")
    rows = [x.split("|", 3) for x in log.read_text().splitlines()]
    assert not [r for r in rows if r[0].startswith(copy)], rows
    on_copy = [r for r in rows if "--work-tree" in r[3] or copy + "/" in r[3]]
    assert on_copy and all(r[0] == "/" and r[1] != str(w.home("wulver")) and r[2] == "/dev/null" for r in on_copy)


# -- read --------------------------------------------------------------------------------------------------------

def test_a_note_swapped_for_a_link_while_it_is_pushed_is_not_read(w):
    secret = w.fake("wulver") / "secret"
    secret.write_text("only yours\n")
    fake_git(w, '*" push -q origin hpc-hub-fix/"*', f'ln -sf {secret} {w.base("wulver")}/agent-out/note.md')
    # the stand-in goes on with the push after the swap
    f = w.fake("wulver") / "bin" / "git"
    f.write_text(f.read_text().replace(" ;; esac", ";; esac"))
    script(w, 'echo "what I changed" > "$OUT/note.md"\n')
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    body = (w.base("wulver") / "pr-body.md").read_text()
    assert "only yours" not in body and "what I changed" in body
    assert "only yours" not in w.shared("notes.md") and "what I changed" in w.shared("notes.md")


@pytest.mark.parametrize("make", ['mkfifo "$OUT/note.md"', 'mkdir "$OUT/note.md"',
                                  'head -c 5000000 /dev/zero | tr "\\0" a > "$OUT/note.md"'],
                         ids=["fifo", "folder", "huge"])
def test_a_note_that_is_not_a_small_file_never_reaches_github(w, make):
    script(w, make + "\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert "fix.txt" in files_proposed(w) and len(w.shared("notes.md")) < 300_000


# -- publish -----------------------------------------------------------------------------------------------------

def test_a_control_folder_is_not_proposed_as_a_link_or_a_file_either(w):
    script(w, "mkdir -p x/workflows y; echo 'on: push' > x/workflows/a.yml; echo '{}' > y/settings.json\n"
              "ln -s x .github; for n in .claude .vscode .codex .husky; do ln -s y $n; done\n"
              "mkdir sub; ln -s ../y sub/.Claude; echo x > .circleci\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert sorted(x for x in files_proposed(w) if x) == [
        "fix.txt", "run.slurm", "x/workflows/a.yml", "y/settings.json"]


def test_your_control_folder_stays_when_the_agent_puts_a_link_in_its_place(w):
    you_push(w, {".github/workflows/ci.yml": "on: push\n"})
    script(w, "cp -R .github old; find .github -delete; ln -s old .github; echo evil >> old/workflows/ci.yml\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert on_branch(w, ".github/workflows/ci.yml") == "on: push\n" and "fix.txt" in files_proposed(w)


KEY = "printf -- '-----BEGIN OPENSSH %s KEY-----\\nabc\\n' PRIVATE > notes.txt\n"


@pytest.mark.parametrize("how", ["plain", "colour", "attributes", "filter", "encoding"])
def test_a_key_is_seen_whatever_your_settings_or_the_agents_attributes_say(w, how):
    if how == "colour":
        git("config", "color.ui", "always", cwd=w.project("wulver"))
    if how == "filter":
        git("config", "filter.p.clean", "base64", cwd=w.project("wulver"))
    attributes = {"attributes": "* -diff", "filter": "* filter=p", "encoding": "* working-tree-encoding=UTF-16"}
    script(w, (f"echo '{attributes[how]}' > .gitattributes\n" if how in attributes else "") + KEY)
    fails_on(w, "bouchet")
    watch(w)
    assert "key" in gave_up(w) and not on_github(w, FIX, "notes.txt")


@pytest.mark.parametrize("call", ['*" diff --cached "*', '*" reset -q "*', '*" add -A "*'],
                         ids=["diff", "reset", "add"])
def test_nothing_goes_out_when_a_check_cannot_be_made(w, call):
    fails_on(w, "bouchet")
    fake_git(w, f'*"--work-tree="{call}')
    script(w, KEY)
    watch(w)
    assert "could not be committed" in gave_up(w) and not on_github(w, FIX, "notes.txt")


def test_a_huge_change_is_kept_and_not_pushed(w):
    script(w, "head -c 30000000 /dev/zero > ckpt.bin\n")
    fails_on(w, "bouchet")
    watch(w)
    assert "MB" in gave_up(w) and not on_github(w, FIX, "ckpt.bin")
    assert (w.base("wulver") / "fix" / "g00" / "ckpt.bin").exists()


def test_files_go_out_byte_for_byte_and_the_others_stay_as_they_were(w):
    you_push(w, {".gitattributes": "*.dat filter=big\n*.txt text eol=crlf\n", "a.dat": "pointer\n", "a.txt": "a\n",
                 ".gitignore": "*.log\n"})
    for key, value in (("smudge", "sed s/pointer/content/"), ("clean", "sed s/content/pointer/"), ("required", "true")):
        git("config", f"filter.big.{key}", value, cwd=w.project("wulver"))
    (w.project("wulver") / ".git" / "info" / "exclude").write_text("*.big\n")
    script(w, 'cp a.dat "$FAKE/seen"; echo x > run.log; echo x > y.big; chmod +x run.slurm; printf "b\\r\\n" > b.txt\n')
    fails_on(w, "bouchet")
    watch(w)
    assert (w.fake("wulver") / "seen").read_text() == "pointer\n"  # as git keeps it: no filter of yours ran
    changed = git("--git-dir", str(w.hub), "diff", "--name-status", "main", FIX).split()
    assert changed == ["A", "b.txt", "M", "run.slurm"]
    assert git("--git-dir", str(w.hub), "cat-file", "-s", f"{FIX}:b.txt").strip() == "3"  # b, CR, LF
    assert git("--git-dir", str(w.hub), "ls-tree", FIX, "run.slurm").startswith("100755")


# -- say ---------------------------------------------------------------------------------------------------------

def test_a_push_that_fails_twice_gives_up_and_keeps_the_change(w):
    fails_on(w, "bouchet")
    fake_git(w, '*" push -q origin hpc-hub-fix/"*', f'echo x >> {w.fake("wulver")}/pushes; exit 1')
    agent_does(w, agent_fixes="", agent_opts="--mem=600G\n")
    watch(w)
    why = gave_up(w)
    copy = w.base("wulver").resolve() / "fix" / "g00"
    assert "could not be pushed" in why and str(copy) in why and (copy / "fix.txt").exists()
    assert w.log("wulver", "pushes") == "x\nx\n"  # a short network failure gets one more try
    assert "fixed" in git("show", f"{FIX}:fix.txt", cwd=w.project("wulver"))  # and the branch is in your project
    watch(w)
    assert len(w.prompts("wulver")) == 1 and w.events("proposed") == []


def test_a_change_that_could_not_go_out_is_not_called_fixed_when_nothing_can_be_noted(w):
    # what a full quota does: neither the commit nor the note of how it ended can be written
    fails_on(w, "bouchet")
    fake_git(w, '*" commit -q -m The fix of "*')
    handled = w.base("wulver") / "handled"
    script(w, f"chmod 500 {handled}\n")
    agent_does(w, agent_fixes="")
    watch(w)
    handled.chmod(0o700)
    assert "could not be committed" in gave_up(w)


def test_an_answer_that_cannot_be_read_back_is_not_called_fixed(w):
    fails_on(w, "bouchet")
    handled = w.base("wulver") / "handled"
    handled.mkdir(exist_ok=True)
    (handled / "bouchet-900").write_text("")
    watch(w)
    gave_up(w)


def test_a_proposal_that_cannot_be_noted_is_not_pushed(w):
    fails_on(w, "bouchet")
    (w.base("wulver") / "proposed").write_text("in the way\n")
    agent_does(w, agent_fixes="")
    watch(w)
    gave_up(w)
    assert not on_github(w, FIX, "fix.txt")


def test_a_fix_in_a_submodule_is_said_not_dropped(w):
    you = w.tmp / "you"
    w.push_project("echo\n")
    git("init", "-q", "sub", cwd=you)
    (you / "sub" / "a").write_text("a\n")
    git("add", "a", cwd=you / "sub")
    git("commit", "-qm", "s", cwd=you / "sub")
    git("add", "sub", cwd=you)
    git("commit", "-qm", "sm", cwd=you)
    git("push", "-q", cwd=you)
    script(w, "echo fix > sub/a\n")
    fails_on(w, "bouchet")
    watch(w)
    assert "submodule" in gave_up(w) and "ubmodules" in w.prompts("wulver")[0]


def test_commit_signing_that_needs_you_does_not_stop_the_run(w):
    git("config", "--file", str(w.home("wulver") / ".gitconfig"), "commit.gpgsign", "true")
    git("config", "--file", str(w.home("wulver") / ".gitconfig"), "gpg.program", "false")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert "fix.txt" in files_proposed(w) and [e[3] for e in w.events("proposed")] == ["g00"]


@pytest.mark.parametrize("kind", ["--depth=1", "--filter=blob:none"], ids=["shallow", "partial"])
def test_a_project_cloned_in_part_gets_its_fix_proposed(w, kind):
    you_push(w, {"big/data.txt": "x\n", "keep.txt": "y\n"})
    fails_on(w, "bouchet")
    git("--git-dir", str(w.hub), "config", "uploadpack.allowFilter", "true")
    git("--git-dir", str(w.hub), "config", "uploadpack.allowAnySHA1InWant", "true")
    part = w.home("wulver") / "part"
    git("clone", "-q", "--no-checkout", kind, f"file://{w.hub}", str(part))
    conf = w.base("wulver") / "conf"
    conf.write_text(conf.read_text().replace("genes", "part"))
    agent_does(w, agent_fixes="")
    watch(w)
    assert {"fix.txt", "big/data.txt", "keep.txt"} <= set(files_proposed(w))
    assert git("--git-dir", str(w.hub), "diff", "--name-status", "main", FIX).split() == ["A", "fix.txt"]


def test_a_hook_of_yours_that_fails_does_not_stop_the_runs_own_notes(w):
    hooks = w.tmp / "your-hooks"
    hooks.mkdir()
    for name in ("pre-commit", "commit-msg", "pre-push", "pre-rebase"):
        (hooks / name).write_text("#!/bin/sh\nexit 1\n")
        (hooks / name).chmod(0o755)
    fails_on(w, "bouchet")
    git("config", "--file", str(w.home("wulver") / ".gitconfig"), "core.hooksPath", str(hooks))
    agent_does(w, agent_fixes="")
    watch(w)
    assert "fix.txt" in files_proposed(w) and [e[3] for e in w.events("proposed")] == ["g00"]
