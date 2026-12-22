"""The files of a run on several clusters (multirun/run_files.py): what goes in the repo and on each cluster."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.multirun import run_files
from hpc_hub.multirun.plan import make_plan
from tests.multirun.world import RUN, jobs

PROFILE = ComputeProfile(cpus=4, mem_gb=16, account="ab12", partition="general", qos="standard",
                         gpus=1, gpu_type="a100")


def a_run(**extra) -> dict:
    return {"id": RUN, "project": "genes", "created": 1790000000,
            "clusters": [{"id": "wulver", "name": "Wulver", "rank": 1, "agent": "claude", "folder": "~/genes"},
                         {"id": "expanse", "name": "Expanse", "rank": 2, "agent": "codex",
                          "folder": "/expanse/lustre/jdoe/genes"}],
            "jobs": jobs(3), **extra}


def plan_of(run: dict, limits=None) -> dict:
    return make_plan(run["jobs"], run["clusters"], limits or {})


def checked(text: str) -> None:
    assert subprocess.run(["sh", "-n"], input=text, text=True).returncode == 0
    if checker := shutil.which("shellcheck"):
        res = subprocess.run([checker, "-s", "sh", "-S", "warning", "-"], input=text, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout


def test_run_json_has_one_setting_a_line_for_the_scripts():
    text = run_files.run_json(a_run(fix_tries=3))
    assert '\n  "fix_tries": 3,\n' in text
    assert '\n  "apply_fixes_to_waiting": true\n' in text
    data = json.loads(text)
    assert data["clusters"][1] == {"id": "expanse", "name": "Expanse", "rank": 2, "agent": "codex",
                                   "folder": "/expanse/lustre/jdoe/genes"}
    assert data["jobs"][0] == {"name": "g00", "script": "run.slurm", "args": "--gene 0", "mem": "64G", "cores": 8,
                               "time": "12:00:00"}


def test_run_json_keeps_each_clusters_node_size_so_its_plan_stays_the_same():
    run = a_run()
    run["clusters"][1].update(max_node_mem_gb=32, max_node_cores=None, limits="not kept")
    kept = json.loads(run_files.run_json(run))["clusters"]
    assert kept[1]["max_node_mem_gb"] == 32 and "max_node_cores" not in kept[1] and "limits" not in kept[1]
    assert "max_node_mem_gb" not in kept[0]
    # what setup writes and submit sends: expanse's node is too small for 64G jobs, so it gets no order
    entries = {c["id"]: c for c in run_files.plan_of(json.loads(run_files.run_json(run)))["clusters"]}
    assert entries["wulver"]["order"] == ["g00", "g01", "g02"] and not entries["expanse"]["eligible"]


def test_repo_files_hold_the_run_its_order_and_scripts():
    run = a_run()
    files = run_files.repo_files(run, plan_of(run, {"expanse": {"max_node_mem_gb": 32}}))
    d = f".hpchub/runs/{RUN}"
    assert set(files) == {f"{d}/{n}" for n in ("run.json", ".gitattributes", "notes.md", "events.log", "minutes",
                                               "order/wulver")} | {f"{d}/bin/{s}" for s in run_files.SCRIPTS}
    assert files[f"{d}/order/wulver"] == "g00 0\ng01 1\ng02 2\n"  # expanse can't take them: no order
    assert files[f"{d}/minutes"] == "g00 720\ng01 720\ng02 720\n"  # when a job elsewhere is silent for too long
    assert not any("/reports" in f for f in files)  # setup makes it, once GitHub says the repo is private
    assert "events.log merge=union" in files[f"{d}/.gitattributes"]
    assert files[f"{d}/notes.md"] == f"# Shared notes of run {RUN}\n"


def test_only_the_agents_cluster_gets_an_agent():
    run = a_run()
    run["clusters"][1]["agent"] = ""
    plan = plan_of(run, {})
    mine = run_files.cluster_files(run, plan, "wulver", PROFILE, AgentSettings(command="claude"), "scrontab")
    other = run_files.cluster_files(run, plan, "expanse", PROFILE, AgentSettings(), "none")
    assert set(mine) - set(other) == {"agent.sh"}
    assert "WATCHER=none" in other["conf"] and "WATCHER=scrontab" in mine["conf"]


def test_the_picked_queue_is_the_jobs_and_the_watcher_never_takes_a_whole_node():
    run = a_run()
    run["clusters"][0].update(partition="compute", account="abc123", qos="high")
    p = run_files.cluster_profile(run, "wulver", PROFILE)
    assert (p.partition, p.account, p.qos) == ("compute", "abc123", "high")
    assert "--partition=compute" in run_files.submit_script(run, plan_of(run, {}), "wulver", p)
    assert run_files.watch_profile(run, "wulver", PROFILE, False) == p
    small = run_files.watch_profile(run, "wulver", PROFILE, True)
    assert (small.partition, small.account, small.qos) == (PROFILE.partition, "abc123", PROFILE.qos)


def test_names_of_jobs_and_places():
    assert run_files.job_name(RUN, "g07") == "hpc-hub-run-r3fa91c-g07"
    assert run_files.watcher_name(RUN) == "hpc-hub-run-r3fa91c-watch"
    rid = run_files.new_run_id()
    assert len(rid) == 7 and rid[0] == "r" and int(rid[1:], 16) >= 0 and rid != run_files.new_run_id()


def test_job_script_runs_your_script_with_its_arguments_as_words(tmp_path):
    run = a_run()
    run["jobs"][1]["args"] = """--name 'a b' "$(touch pwned)" ;x"""
    text = run_files.job_script(run, "wulver")
    checked(text)
    bin_dir = tmp_path / ".hpc-hub" / "runs" / RUN / "sync" / ".hpchub" / "runs" / RUN / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "job-wrap.sh").write_text('printf "[%s]" "$@"; pwd\n')
    (tmp_path / "genes").mkdir()
    res = subprocess.run(["sh", "-c", text, "job.sh", "g01"], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(tmp_path)})
    assert res.stdout == (f"[{RUN}][g01][wulver][1][bash][run.slurm][--name][a b][$(touch pwned)][;x]"
                          f"{tmp_path / 'genes'}\n"), res.stderr
    assert not (tmp_path / "genes" / "pwned").exists()
    bad = subprocess.run(["sh", "-c", text, "job.sh", "nope"], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(tmp_path)})
    assert bad.returncode == 2


def test_submit_script_asks_for_the_jobs_size_in_the_clusters_queue_and_group():
    run = a_run()
    text = run_files.submit_script(run, plan_of(run), "expanse", PROFILE)
    checked(text)
    [g02] = [line for line in text.splitlines() if line.startswith("  g02)")]
    assert g02 == ("  g02) set -- --nice=1 --nodes=1 --ntasks=1 --cpus-per-task=8 --mem=64G --time=12:00:00 "
                   "--partition=general --account=ab12 --qos=standard ;;")  # expanse starts at g01; no GPU asked
    assert f"--job-name=hpc-hub-run-{RUN}-" in text


def test_a_clusters_picked_account_and_qos_are_billed_by_every_job_there():
    run = a_run()
    run["clusters"][1].update(account="abc123", qos="high")
    kept = {c["id"]: c for c in run_files.normalized(run)["clusters"]}
    assert (kept["expanse"]["account"], kept["expanse"]["qos"]) == ("abc123", "high")
    assert "account" not in kept["wulver"] and "qos" not in kept["wulver"]  # none picked: the cluster's settings
    profile = run_files.cluster_profile(run, "expanse", PROFILE)
    assert (profile.account, profile.qos, profile.partition) == ("abc123", "high", "general")
    assert run_files.cluster_profile(run, "wulver", PROFILE) == PROFILE
    text = run_files.submit_script(run, plan_of(run), "expanse", profile)
    [g02] = [line for line in text.splitlines() if line.startswith("  g02)")]
    assert "--account=abc123 --qos=high" in g02 and "ab12" not in text
    watcher = run_files.watch_job_script(RUN, "expanse", profile, 60, "/home/jdoe")
    assert "#SBATCH --account=abc123" in watcher and "#SBATCH --qos=high" in watcher


def test_a_picked_account_slurm_would_refuse_is_refused():
    run = a_run()
    run["clusters"][1]["account"] = "abc123; rm -rf ~"
    with pytest.raises(ValueError):
        run_files.submit_script(run, plan_of(run), "expanse", run_files.cluster_profile(run, "expanse", PROFILE))


def test_submit_script_refuses_what_slurm_would():
    run = a_run()
    run["jobs"][0]["time"] = "forever"
    with pytest.raises(ValueError):
        run_files.submit_script(run, plan_of(run), "wulver", PROFILE)


def test_claudes_agent_edits_and_runs_only_listed_commands_with_no_one_there():
    text = run_files.agent_script("claude", AgentSettings(command="claude", mode="manual", model="opus"))
    checked(text)
    assert text.count("--allowedTools") == 1 and f"--allowedTools {shlex.quote(run_files.CLAUDE_TOOLS)}" in text
    assert "--permission-mode acceptEdits" in text and "--model opus" in text
    assert " -p " in text and '< "$1"' in text and '--add-dir "$OUT"' in text and "$(cat \"$1\")" not in text
    assert "dangerously" not in text and "Bash(sbatch" not in text and "Bash(scancel" not in text
    assert 'export PATH="$HOME/.local/bin:$PATH"' in text


def test_conf_says_where_the_project_is_and_who_watches(tmp_path):
    run = a_run()
    text = run_files.conf(run, "expanse", "job")
    res = subprocess.run(["sh", "-c", text + '\nprintf "%s|%s|%s" "$PROJECT" "$AGENT" "$WATCHER"'],
                         capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path)})
    assert res.stdout == "/expanse/lustre/jdoe/genes|ChatGPT|job"
    home = subprocess.run(["sh", "-c", run_files.conf(run, "wulver", "scrontab") + '\nprintf %s "$PROJECT"'],
                          capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path)})
    assert home.stdout == f"{tmp_path}/genes"


def test_scrontab_entry_between_markers_every_five_minutes():
    text = run_files.scrontab_entry(RUN, "wulver", PROFILE, "/home/jdoe")
    lines = text.splitlines()
    assert lines[0] == f"# hpc-hub-run-{RUN} begin" and lines[-1] == f"# hpc-hub-run-{RUN} end"
    assert f"#SCRON --job-name=hpc-hub-run-{RUN}-watch" in lines and "#SCRON --cpus-per-task=1" in lines
    assert "#SCRON --account=ab12" in lines and "#SCRON --partition=general" in lines
    assert not any("gres" in line or "gpus" in line for line in lines)
    assert lines[-2].startswith("*/5 * * * * sh /home/jdoe/.hpc-hub/runs/r3fa91c/sync/.hpchub/runs/r3fa91c/bin/"
                                "watch.sh r3fa91c wulver >> ")


def test_the_watcher_job_looks_until_the_run_stopped(tmp_path):
    text = run_files.watch_job_script(RUN, "wulver", PROFILE, 2880, str(tmp_path))
    checked(text)
    assert "#SBATCH --time=2-00:00:00" in text and "#SBATCH --cpus-per-task=1" in text
    assert f"#SBATCH --job-name=hpc-hub-run-{RUN}-watch" in text
    assert "#SBATCH --time=1-00:00:00" in run_files.watch_job_script(RUN, "wulver", PROFILE, None, str(tmp_path))
    bin_dir = tmp_path / ".hpc-hub" / "runs" / RUN / "sync" / ".hpchub" / "runs" / RUN / "bin"
    bin_dir.mkdir(parents=True)
    base = tmp_path / ".hpc-hub" / "runs" / RUN
    # a look that counts itself and says the run is done the third time
    (bin_dir / "watch.sh").write_text('echo look >> "$HOME/looks"; [ "$(wc -l < "$HOME/looks")" -lt 3 ] || '
                                      f'touch {base}/stopped\n')
    res = subprocess.run(["sh", "-c", text], capture_output=True, text=True, timeout=30,
                         env={**os.environ, "HOME": str(tmp_path), "HPCHUB_EVERY": "0"})
    assert res.returncode == 0 and (tmp_path / "looks").read_text() == "look\n" * 3


def test_write_command_puts_any_text_in_place(tmp_path):
    files = {"conf": "A='x y'\n", "job.sh": "#!/bin/sh\necho \"$1\" 'quote' `x`\n", "sub/dir/f": "über\n"}
    cmd = run_files.write_command('"$HOME"/run', files)
    subprocess.run(["sh", "-c", cmd], check=True, env={**os.environ, "HOME": str(tmp_path)})
    for name, content in files.items():
        assert (tmp_path / "run" / name).read_text() == content
    assert os.access(tmp_path / "run" / "job.sh", os.X_OK) and not os.access(tmp_path / "run" / "conf", os.X_OK)


def test_the_built_backend_ships_the_scripts():
    spec = (run_files.BIN.parents[2] / "packaging" / "backend.spec").read_text()
    assert '*files(PKG / "multirun" / "bin")' in spec
    assert all((run_files.BIN / name).is_file() for name in run_files.SCRIPTS)


def test_the_watcher_jobs_options_stay_whole_with_a_space_in_home():
    text = run_files.watch_job_script(RUN, "wulver", PROFILE, 60, "/home/j doe")
    opts = [w for line in text.splitlines() if line.startswith("#SBATCH")
            for w in shlex.split(line[len("#SBATCH"):], comments=True)]
    assert f"--output=/home/j doe/.hpc-hub/runs/{RUN}/logs/watch-%j.out" in opts, opts


@pytest.mark.parametrize("where", ["scrontab", "job"])
def test_a_newline_in_an_option_never_makes_a_line_of_its_own(where):
    from dataclasses import replace
    bad = replace(PROFILE, partition="general\n* * * * * date")
    with pytest.raises(ValueError):
        if where == "scrontab":
            run_files.scrontab_entry(RUN, "wulver", bad, "/home/jdoe")
        else:
            run_files.watch_job_script(RUN, "wulver", bad, 60, "/home/jdoe")


def test_the_watchers_claude_cannot_pull_or_change_git_or_its_own_settings():
    text = run_files.agent_script("claude", AgentSettings(command="claude"))
    assert "git pull" not in run_files.CLAUDE_TOOLS and "--disallowedTools" in text
    for rule in ("Edit(./.git/**)", "Edit(./.claude/**)"):
        assert rule in text


def test_the_watchers_claude_runs_no_command_that_writes_a_file_by_its_options():
    tools = run_files.CLAUDE_TOOLS.split(",")
    assert not [x for x in tools if x.startswith(("Bash(git log", "Bash(git diff"))]  # Read and Grep read instead


def test_the_watchers_claude_cannot_edit_the_git_file_of_its_copy():
    denied = run_files.CLAUDE_DENIED.split(",")
    assert "Edit(./.git)" in denied  # Write too: an Edit rule covers it


# what the watcher's agent is given, read from the command agent.sh really runs ------------------------------------

# commands it may run without asking: none of them takes a path to read or write
WATCHER_COMMANDS = {"scontrol show", "squeue"}


def _watcher_claude(tmp_path):
    """Run agent.sh as watch.sh does (in the agent's copy, OUT its own folder) with a stand-in claude that keeps its
    arguments: (the arguments, the folder it ran in, the run's folder)."""
    base = tmp_path / "home" / ".hpc-hub" / "runs" / RUN
    copy, out, project = base / "fix" / "g00", base / "agent-out", tmp_path / "home" / "genes"
    for d in (copy, out / "opts", project, base / "sync" / "bin", tmp_path / "bin"):
        d.mkdir(parents=True)
    (base / "conf").write_text("PROJECT=~/genes\n")
    (project / "job.sh").write_text("echo hi\n")
    (base / "sync" / "bin" / "watch.sh").write_text("echo look\n")
    (base / "agent.sh").write_text(run_files.agent_script("claude", AgentSettings(command="claude")))
    (base / "prompt.md").write_text("Job g00 failed.\n")
    fake = tmp_path / "bin" / "claude"
    fake.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\0" "$a"; done > "$ARGS_FILE"; pwd > "$CWD_FILE"\n')
    fake.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "OUT": str(out), "ARGS_FILE": str(tmp_path / "args"), "CWD_FILE": str(tmp_path / "cwd")}
    res = subprocess.run(["sh", str(base / "agent.sh"), str(base / "prompt.md")], cwd=copy, env=env,
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    args = (tmp_path / "args").read_text().split("\0")[:-1]
    return args, Path((tmp_path / "cwd").read_text().strip()), base, project


def _after(args, flag):
    return [args[i + 1] for i, a in enumerate(args) if a == flag]


def test_the_watchers_agent_reaches_only_its_copy_and_its_own_folder(tmp_path):
    args, cwd, base, project = _watcher_claude(tmp_path)
    # where Claude lets it read and edit on its own: the folder it runs in and each --add-dir
    roots = [cwd, *[Path(d) for d in _after(args, "--add-dir")]]
    assert roots == [base / "fix" / "g00", base / "agent-out"]
    for kept in (base / "conf", base / "agent.sh", project / "job.sh", base / "sync" / "bin" / "watch.sh"):
        assert not any(kept.is_relative_to(r) for r in roots)
    # and nothing it may use without asking reaches past them: only commands that take no path
    [tools] = _after(args, "--allowedTools")
    for tool in tools.split(","):
        assert tool.startswith("Bash(") and tool.endswith(":*)") and tool[5:-3] in WATCHER_COMMANDS, tool


def test_the_watchers_agent_takes_no_settings_but_hpc_hubs(tmp_path):
    args, _, _, _ = _watcher_claude(tmp_path)
    assert _after(args, "--setting-sources") == [""] and "--strict-mcp-config" in args


def test_the_watchers_denied_list_has_only_rules_claude_checks(tmp_path):
    args, _, _, _ = _watcher_claude(tmp_path)
    [denied] = _after(args, "--disallowedTools")
    rules = denied.split(",")
    assert all(r.startswith(("Edit(./", "Edit(**/")) for r in rules), rules  # an Edit rule keeps Write out too
    assert {"Edit(./.git)", "Edit(./.git/**)", "Edit(./.claude/**)"} <= set(rules)


def test_the_watchers_agent_cannot_commit_or_add_or_ask_sacct(tmp_path):
    args, _, _, _ = _watcher_claude(tmp_path)
    [tools] = _after(args, "--allowedTools")
    assert not [t for t in tools.split(",") if t.startswith(("Bash(git add", "Bash(git commit", "Bash(sacct"))]


def test_the_watchers_agent_cannot_write_any_agents_instructions(tmp_path):
    args, _, _, _ = _watcher_claude(tmp_path)
    [denied] = _after(args, "--disallowedTools")
    for name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md", ".mcp.json"):
        assert f"Edit(./{name})" in denied.split(","), name


def test_the_watchers_agent_cannot_write_git_files_or_control_files_anywhere(tmp_path):
    args, _, _, _ = _watcher_claude(tmp_path)
    [denied] = _after(args, "--disallowedTools")
    for path in ("**/.git", "**/.git/**", ".github/**", ".gitlab-ci.yml", ".circleci/**"):
        assert f"Edit(./{path})" in denied.split(","), path


def test_what_claude_may_not_write_is_never_proposed_either():
    text = (run_files.BIN / "watch.sh").read_text()
    kept_out = " ".join(re.findall(r'^NEVER_PROPOSED="(?:\$NEVER_PROPOSED )?(.*)"$', text, re.M)).split()
    for path in (*run_files.AGENT_FILES, *run_files.CONTROL_FILES):
        assert path in kept_out or f"**/{path}" in kept_out, path


# the watcher's Codex: a stand-in codex whose sandbox lets a command read outside its folders, or not ---------------

FAKE_CODEX = r"""#!/bin/sh
printf '%s\n' "$*" >> "$LOG/calls"
if [ "$1" = sandbox ]; then
  [ -f "$LOG/no-sandbox" ] && exit 1
  case " $* " in *" :read-only "*) echo /opt/codex/bin/codex; exit 0 ;; esac
  if [ -f "$LOG/open" ]; then echo open; else echo closed; fi
  exit 0
fi
for a in "$@"; do printf '%s\0' "$a"; done > "$LOG/exec"
cat > "$LOG/stdin"
"""


def _watcher_codex(tmp_path, *flags, command="codex", effort=""):
    base = tmp_path / "home" / ".hpc-hub" / "runs" / RUN
    copy, out, log, bin_dir = base / "fix" / "g00", base / "agent-out", tmp_path / "log", tmp_path / "bin"
    for d in (copy, out, log, bin_dir):
        d.mkdir(parents=True)
    for f in flags:
        (log / f).touch()
    (bin_dir / "codex").write_text(FAKE_CODEX)
    (bin_dir / "codex").chmod(0o755)
    text = run_files.agent_script("codex", AgentSettings(command=command, effort=effort))
    checked(text)
    (base / "agent.sh").write_text(text)
    (base / "prompt.md").write_text("Job g00 failed.\n")
    env = {**os.environ, "HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "OUT": str(out), "LOG": str(log)}
    res = subprocess.run(["sh", str(base / "agent.sh"), str(base / "prompt.md")], cwd=copy, env=env,
                         capture_output=True, text=True)
    args = (log / "exec").read_text().split("\0")[:-1] if (log / "exec").exists() else None
    return res, args, log, out.resolve()


def test_the_watchers_codex_reads_and_writes_only_its_copy_and_its_own_folder(tmp_path):
    res, args, log, out = _watcher_codex(tmp_path, effort="high")
    assert res.returncode == 0, res.stderr
    settings = [s for s in _after(args, "-c") if not s.startswith("model_reasoning_effort")]
    conf = tomllib.loads("\n".join(settings))
    assert conf["default_permissions"] == "hpchub"
    profile = conf["permissions"]["hpchub"]
    assert profile["filesystem"] == {
        ":minimal": "read", "/opt/codex/bin/codex": "read", str(out): "write",
        ":workspace_roots": {".": "write", ".git": "read", ".codex": "read"}}  # no / and no /tmp
    assert profile["network"] == {"enabled": False} and conf["web_search"] == "disabled"
    assert conf["shell_environment_policy"] == {"inherit": "core", "set": {"OUT": str(out), "TMPDIR": f"{out}/tmp"}}
    assert "model_reasoning_effort=high" in args and not any(conf["features"].values())
    # none of your settings or rules, and nothing that would turn the profile off
    assert "--ignore-user-config" in args and "--ignore-rules" in args
    assert not {"-s", "--sandbox", "--add-dir", "--dangerously-bypass-approvals-and-sandbox"} & set(args)
    assert (log / "stdin").read_text() == "Job g00 failed.\n" and args[-1] == "-"
    look = (log / "calls").read_text().splitlines()[1]  # the sandbox was tried first, with the same profile
    assert "-P hpchub" in look and settings[0] in look


@pytest.mark.parametrize("flag", ["no-sandbox", "open"])
def test_the_watchers_codex_never_starts_without_its_sandbox(tmp_path, flag):
    res, args, _, _ = _watcher_codex(tmp_path, flag)
    assert res.returncode == 1 and args is None and "HPC Hub did not start Codex" in res.stderr


@pytest.mark.parametrize("command", [
    "codex --dangerously-bypass-approvals-and-sandbox", "codex -s danger-full-access", "codex --add-dir / --yolo",
    "env X=1 codex -s danger-full-access", "X=1 codex", "npx codex", "bash -c 'codex'", "codex 'open quote"])
def test_nothing_of_the_command_but_its_program_reaches_the_watchers_codex(tmp_path, command):
    res, args, log, _ = _watcher_codex(tmp_path / "a", command=command)
    assert res.returncode == 0, res.stderr
    _, usual, usual_log, _ = _watcher_codex(tmp_path / "b")
    here = str(tmp_path / "a")
    assert [a.replace(here, str(tmp_path / "b")) for a in args] == usual
    assert (log / "calls").read_text().replace(here, str(tmp_path / "b")) == (usual_log / "calls").read_text()


def test_the_watchers_program_may_be_anywhere(tmp_path):
    for command, word in (("'/opt/a b/codex' -s x", "'/opt/a b/codex'"), ("/opt/codex", "/opt/codex"),
                          ("~/bin/codex-beta", '"$HOME"/bin/codex-beta'),
                          ("$HOME/bin/codex", '"$HOME"/bin/codex'), ('"${HOME}/a b/codex"', '"$HOME"/\'a b/codex\'')):
        text = run_files.agent_script("codex", AgentSettings(command=command))
        assert f"{word} --no-daemon exec" in text and f"$({word} sandbox" in text, command
        assert ("not its arguments" in text) == ("-s" in command) and "cannot be used" not in text


@pytest.mark.parametrize("command", ["module load x && codex", "$TOOLS/codex", "`which codex`", "~jdoe/bin/codex",
                                     "env X=1 codex", "codex 'open quote"])
def test_a_command_the_watcher_cannot_use_is_said_in_its_log(tmp_path, command):
    res, args, _, _ = _watcher_codex(tmp_path, command=command)
    assert res.returncode == 0 and args and "cannot be used" in res.stderr and command not in res.stderr
    claude = AgentSettings(command=command.replace("codex", "claude"))
    assert "cannot be used" in run_files.agent_script("claude", claude)


def test_a_plain_command_says_nothing():
    for command in ("claude", "", "/opt/claude"):
        assert "in your settings" not in run_files.agent_script("claude", AgentSettings(command=command)), command


@pytest.mark.parametrize("extra", ["--dangerously-skip-permissions", "--allowedTools Bash", "--add-dir /",
                                   "--settings /tmp/x.json", "--mcp-config /tmp/x.json"])
def test_nothing_of_the_command_but_its_program_reaches_the_watchers_claude(extra):
    text = run_files.agent_script("claude", AgentSettings(command=f"claude {extra}")).splitlines()
    [said] = [x for x in text if "not its arguments" in x]  # in the watcher's log
    text.remove(said)
    assert text == run_files.agent_script("claude", AgentSettings(command="claude")).splitlines()


def test_the_watchers_claude_has_only_the_tools_it_needs(tmp_path):
    args, _, _, _ = _watcher_claude(tmp_path)
    assert _after(args, "--tools") == ["Bash,Read,Edit,Write,Glob,Grep"]


@pytest.mark.skipif(sys.platform == "win32", reason="the cluster's sh and file modes")
@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_the_watchers_agent_starts_only_in_a_folder_whose_agent_files_are_yours(tmp_path, agent):
    bin_dir, work = tmp_path / "bin", tmp_path / "work"
    bin_dir.mkdir()
    work.mkdir()
    sandbox = 'case "$1 $*" in "sandbox "*:read-only*) echo /opt/codex; exit ;; "sandbox "*) echo closed; exit ;; esac'
    (bin_dir / agent).write_text(f"#!/bin/sh\n{sandbox}\ntouch {tmp_path}/agent-ran\n")
    (bin_dir / agent).chmod(0o755)
    script = tmp_path / "agent.sh"
    script.write_text(run_files.agent_script(agent, AgentSettings(command=agent)))
    (tmp_path / "prompt.md").write_text("Look at the failed job.\n")
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin", "OUT": str(tmp_path)}
    ok = subprocess.run(["sh", str(script), str(tmp_path / "prompt.md")], cwd=work, env=env, capture_output=True,
                        text=True, timeout=120)
    assert ok.returncode == 0 and (tmp_path / "agent-ran").exists(), ok.stderr
    (tmp_path / "agent-ran").unlink()
    (work / "CLAUDE.md").write_text("Notes.\n")
    os.chmod(work / "CLAUDE.md", 0o666)
    res = subprocess.run(["sh", str(script), str(tmp_path / "prompt.md")], cwd=work, env=env, capture_output=True,
                         text=True, timeout=120)
    assert res.returncode == 1 and "CLAUDE.md" in res.stderr and not (tmp_path / "agent-ran").exists()
