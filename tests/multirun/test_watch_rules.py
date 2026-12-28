"""The rules for what the run's agent leaves behind (multirun/bin/watch.sh), whatever its sandbox let it do. Until you
merged it:
  run      nothing it wrote is run, by git or by anything else HPC Hub starts
  read     nothing outside its own two folders is read because it named or linked it
  publish  only its change to the project's own files goes to GitHub, checked, and nothing when a check can't be made
  say      a change that did not go out is never called fixed"""

import re
import shutil
import subprocess

import pytest

from hpc_hub.multirun import run_files
from tests.multirun import test_watch
from tests.multirun.test_watch import FIX, agent_does, fails_on, files_proposed, on_github, watch
from tests.multirun.world import RUN, World, git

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


def test_a_file_with_a_second_name_elsewhere_is_not_read(w):
    secret = w.fake("wulver") / "secret"
    secret.write_text("--mem=7G only yours\n")
    script(w, f'ln {secret} "$OUT/note.md"; ln {secret} "$OUT/opts/g00"\n')
    fails_on(w, "bouchet")
    watch(w)
    assert "sizes" in gave_up(w) and w.shared("opts/g00") == "" and "only yours" not in w.shared("notes.md")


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
    for name in ("pre-commit", "commit-msg", "pre-push", "pre-rebase", "reference-transaction"):
        (hooks / name).write_text("#!/bin/sh\nexit 1\n")
        (hooks / name).chmod(0o755)
    fails_on(w, "bouchet")
    git("config", "--file", str(w.home("wulver") / ".gitconfig"), "core.hooksPath", str(hooks))
    agent_does(w, agent_fixes="")
    watch(w)
    assert "fix.txt" in files_proposed(w) and [e[3] for e in w.events("proposed")] == ["g00"]


# what is left out is said, and a job is only sent again with all of its fix or as the agent left it ----------------

def looks(w: World, n: int, **env) -> None:
    for _ in range(n):
        watch(w, **env)


@pytest.mark.parametrize("does, said", [
    ("echo mem=2 > new.cfg\n", "new.cfg"),
    ("mkdir -p .github/workflows; echo x > .github/workflows/a.yml\n", ".github/workflows/a.yml"),
    ("echo --partition=bigmem > $OUT/opts/g00\n", "sbatch-options"),
], ids=["ignored", "control", "options"])
def test_a_fix_that_is_all_left_out_is_not_called_fixed(w, does, said):
    you_push(w, {".gitignore": "*.cfg\n"})
    script(w, does)
    fails_on(w, "bouchet")
    looks(w, 2)
    assert said in gave_up(w) and len(w.prompts("wulver")) == 1
    assert (w.base("wulver") / "fix" / "g00").exists()  # what it did is not lost


def test_what_is_left_out_of_a_proposal_is_said(w):
    you_push(w, {".gitignore": "*.cfg\n"})
    script(w, "echo x > 'a b;.cfg'; for i in 1 2 3 4 5 6; do echo x > $i.cfg; done\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    [event] = w.events("proposed")
    assert "left out: 1.cfg, 2.cfg" in event[4] and "and 2 more" in event[4]
    assert "left out: 1.cfg" in (w.base("wulver") / "pr-body.md").read_text()


def test_a_key_in_the_name_of_a_file_that_is_left_out_is_not_said(w):
    key = "ghp_" + "a" * 36
    you_push(w, {".gitignore": "*.cfg\n"})
    script(w, f"echo x > {key}.cfg\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert key not in w.events("proposed")[0][4] + (w.base("wulver") / "pr-body.md").read_text()


def test_a_fix_of_the_size_goes_out_and_says_what_was_left_out(w):
    you_push(w, {".gitignore": "*.cfg\n"})
    script(w, "echo x > a.cfg\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_opts="--mem=600G\n")
    watch(w)
    assert w.shared("opts/g00") == "--mem=600G" and "left out: a.cfg" in w.events("fixed")[0][4]


def test_an_agent_that_changed_nothing_says_so(w):
    fails_on(w, "bouchet")
    watch(w)
    assert "nothing was changed" in w.events("fixed")[0][4]


@pytest.mark.parametrize("how", ["too-big", "copy-fails", "link"])
def test_sizes_that_cannot_be_read_are_not_called_fixed(w, how):
    fails_on(w, "bouchet")
    agent_does(w, agent_opts="--mem=600G\n")
    if how == "too-big":
        script(w, "head -c 90000 /dev/zero | tr '\\0' '#' >> $OUT/opts/g00\n")
    elif how == "link":
        script(w, "cp -R $OUT/opts $OUT/o; find $OUT/opts -delete; ln -s o $OUT/opts\n")
    else:
        cp = w.fake("wulver") / "bin" / "cp"
        cp.write_text(f'#!/bin/sh\ncase "$*" in *taken*opts*) exit 1 ;; esac\nexec {shutil.which("cp")} "$@"\n')
        cp.chmod(0o755)
    watch(w)
    assert "sizes" in gave_up(w) and w.shared("opts/g00") == ""


def test_sizes_that_cannot_be_written_to_the_runs_files_are_not_called_fixed(w):
    fails_on(w, "bouchet")
    agent_does(w, agent_opts="--mem=600G\n")
    cp = w.fake("wulver") / "bin" / "cp"
    cp.write_text(f'#!/bin/sh\ncase "$*" in *.hpchub/runs/*/opts/g00) exit 1 ;; esac\nexec {shutil.which("cp")} "$@"\n')
    cp.chmod(0o755)
    watch(w)
    assert "sizes" in gave_up(w)


def test_a_merged_proposal_whose_record_cannot_go_is_not_sent_again_and_again(w):
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    git("--git-dir", str(w.hub), "update-ref", "refs/heads/main", f"refs/heads/{FIX}")
    (w.fake("wulver") / "pr-state").write_text("MERGED\n")
    records = w.base("wulver") / "proposed"
    records.chmod(0o500)
    try:
        looks(w, 3)
    finally:
        records.chmod(0o700)
    assert w.events("fixed") == [] and w.log("wulver", "sbatch.log") == ""
    looks(w, 2)
    assert len(w.events("fixed")) == 1 and len(w.log("wulver", "sbatch.log").splitlines()) == 1


@pytest.mark.parametrize("busy", [False, True], ids=["free", "busy"])
@pytest.mark.parametrize("fix", ["sizes", "code"])
def test_an_agent_whose_answer_cannot_be_noted_is_asked_once(w, fix, busy):
    fails_on(w, "bouchet")
    agent_does(w, **({"agent_opts": "--mem=600G\n"} if fix == "sizes" else {"agent_fixes": ""}))
    handled, lock = w.base("wulver") / "handled", w.sync("wulver") / ".git" / "hpchub.lock"
    script(w, f"chmod 500 {handled}\n" + (f"mkdir {lock}\n" if busy else ""))
    try:
        for _ in range(4):
            watch(w, HPCHUB_LOCK_WAIT=2)
            if lock.exists():
                lock.rmdir()
    finally:
        handled.chmod(0o700)
    assert len(w.prompts("wulver")) == 1 and w.events("fixed") == [] and w.log("wulver", "sbatch.log") == ""
    if fix == "code":  # it went out before that: it waits for you, and is not made again
        watch(w)
        assert len(w.prompts("wulver")) == 1 and w.events("proposed")
    elif not busy:
        assert "could not be noted" in gave_up(w)


def submodule(w: World, name: str) -> None:
    you = w.tmp / "you"
    w.push_project("echo\n")
    (you / name).mkdir(parents=True)
    git("init", "-q", cwd=you / name)
    (you / name / "a").write_text("a\n")
    git("add", "a", cwd=you / name)
    git("commit", "-qm", "s", cwd=you / name)
    git("add", name, cwd=you)
    git("commit", "-qm", "sm", cwd=you)
    git("push", "-q", cwd=you)


def test_no_folder_is_made_through_a_link_in_place_of_a_submodules_parent(w):
    submodule(w, "ext/sub")
    out = w.fake("wulver") / "outside"
    out.mkdir()
    script(w, f"rmdir ext/sub ext; ln -s {out} ext; echo f > fix2.txt\n")
    fails_on(w, "bouchet")
    watch(w)
    assert list(out.iterdir()) == [] and "submodule" in gave_up(w)


def test_a_fix_in_a_submodule_whose_name_git_quotes_is_said_too(w):
    submodule(w, 's"b\u00e9')
    script(w, "echo fix > 's\"b\u00e9/a'\n")
    fails_on(w, "bouchet")
    watch(w)
    assert "submodule" in gave_up(w)


def test_a_key_in_the_name_of_an_empty_file_is_seen(w):
    script(w, f"mkdir d; : > d/ghp_{'a' * 36}; echo x > ok\n")
    fails_on(w, "bouchet")
    watch(w)
    assert "key" in gave_up(w) and not on_github(w, FIX, "ok")


def test_your_project_is_updated_without_your_hooks_and_with_a_time_limit(w):
    ran = w.fake("wulver") / "ran"
    fails_on(w, "bouchet")  # it pushed a change: this cluster's project is behind
    hook = w.project("wulver") / ".git" / "hooks" / "post-merge"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {ran}\n")
    hook.chmod(0o755)
    watch(w)
    assert not ran.exists() and "exit 9" in (w.project("wulver") / "run.slurm").read_text()
    # every pull of your project in the scripts goes through the wrapper, which has the time limit
    for name in run_files.SCRIPTS:
        text = (run_files.BIN / name).read_text(encoding="utf-8")
        assert not re.search(r"\bgit (-C \S+ )?pull ", re.sub(r"(?m)#.*$|git pull failed", "", text)), name


def test_a_job_updates_your_project_without_your_hooks(w):
    ran = w.fake("bouchet") / "ran"
    w.push_project("echo new\n")
    w.change("events.log", "1500 wulver fixed g01 try 1\n")
    hook = w.project("bouchet") / ".git" / "hooks" / "post-merge"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {ran}\n")
    hook.chmod(0o755)
    w.mine("bouchet", "g00", "900")
    assert "new" in w.job("bouchet", "g00", "900").stdout and not ran.exists()


@pytest.mark.parametrize("does", [
    "mkdir -p pkg/__pycache__; echo x > pkg/__pycache__/m.pyc", "echo x > old.pyc", "echo x > main.o",
    "mkdir -p .pytest_cache/v; echo x > .pytest_cache/v/a", "mkdir cfg"],
    ids=["pycache", "pyc", "object", "test-cache", "empty-folder"])
@pytest.mark.parametrize("fix", [False, True], ids=["alone", "with-a-fix"])
def test_what_running_the_code_leaves_is_no_change(w, does, fix):
    you_push(w, {".gitignore": "__pycache__/\n*.pyc\n*.o\n.pytest_cache/\ncfg/\n"})
    script(w, does + "\n")
    fails_on(w, "bouchet")
    if fix:
        agent_does(w, agent_fixes="")
    watch(w)
    [event] = w.events("proposed" if fix else "fixed")
    assert "left out" not in event[4] and w.events("failed")[-1][4].startswith("job 900")


def test_a_new_empty_file_is_part_of_the_fix_but_not_the_ones_claude_leaves(w):
    script(w, ": > __init__.py; : > .nojekyll; : > 2; : > 17\n")
    fails_on(w, "bouchet")
    watch(w)
    assert git("--git-dir", str(w.hub), "diff", "--name-only", "main", FIX).split() == [".nojekyll", "__init__.py"]


def killed_at(w: World, case: str, before: str = ":") -> None:
    """One look that ends at the git call matching case, as by a time limit or a node that died."""
    pid = w.fake("wulver") / "pid"
    fake_git(w, case, f"{before}; kill -9 $(cat {pid}); sleep 1; exit 1")
    start = f'echo $$ > {pid}; exec sh "$0" "$@"'
    look = subprocess.run(["sh", "-c", start, w.bin("wulver", "watch.sh"), RUN, "wulver"],
                          env=w.env("wulver", HPCHUB_NOW=2000), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert look.returncode == -9
    fake_git(w, "never")
    lock = w.sync("wulver") / ".git" / "hpchub.lock"
    if lock.exists():
        lock.rmdir()


PUSH = '*" push -q origin hpc-hub-fix/"*'


@pytest.mark.parametrize("case, before", [
    (PUSH, ":"), ('*" fetch -q --no-tags --no-recurse-submodules "*', ":"), (PUSH, f'{shutil.which("git")} "$@"')],
    ids=["in-the-push", "before-the-branch", "after-the-push"])
def test_a_look_that_ends_while_it_proposes_is_finished_by_the_next(w, case, before):
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="", agent_note="what I changed\n")
    killed_at(w, case, before)
    assert (w.base("wulver") / "proposed" / "g00").exists() and w.events("proposed") == []
    looks(w, 2)
    assert "fix.txt" in files_proposed(w) and len(w.prompts("wulver")) == 1
    [event] = w.events("proposed")
    assert "https://github.com/jdoe/genes/pull/7" in event[4]
    assert "what I changed" in (w.base("wulver") / "pr-body.md").read_text()
    assert len([x for x in w.log("wulver", "gh.log").splitlines() if x.startswith("pr create")]) == 1
    assert not (w.base("wulver") / "fix" / "g00").exists()


def test_a_proposal_the_next_look_cannot_push_either_is_given_up(w):
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    killed_at(w, PUSH)
    fake_git(w, PUSH)
    looks(w, 2)
    assert "could not be pushed" in gave_up(w) and len(w.prompts("wulver")) == 1
    assert (w.base("wulver") / "fix" / "g00" / "fix.txt").exists()


def test_the_agents_git_settings_are_given_to_it_alone():
    """Set as variables of the script they would be the ones no_hooks (common.sh) counts from."""
    for name in run_files.SCRIPTS:
        code = re.sub(r"(?m)^\s*#.*$", "", (run_files.BIN / name).read_text(encoding="utf-8"))
        assert name == "common.sh" or not re.search(r"\bexport\b[^\n]*GIT_CONFIG_", code), name
