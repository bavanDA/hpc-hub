"""The allow list HPC Hub suggests for Claude on a cluster. Headless runs (schedules, Ask all, code asks)
use it with nobody watching, so the suggestion must not let an agent run a shell, an interpreter, a network tool or
a program that starts other programs without a prompt (headless: without being refused). Lists saved by an older
HPC Hub with its whole old suggestion are narrowed once; a list someone chose is kept."""

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest

from hpc_hub.agents import permissions as perms
from tests.helpers import LocalShell

# programs that run any code or reach other machines: never in the suggestion
RUNS_ANYTHING = {"python3", "python", "bash", "sh", "make", "cmake", "gcc", "g++", "nvcc", "gdb", "perf",
                 "curl", "wget", "ssh", "scp", "rsync", "git", "gh", "env", "printenv", "export", "source", "xargs",
                 "timeout", "find", "sed", "awk", "rg", "sort", "tar", "zip", "unzip", "less", "ldd", "kill", "pkill",
                 "codex", "claude", "sbatch", "srun", "module", "ml", "tee", "cp", "mv", "ln", "chmod",
                 "pdflatex", "latexmk"}
APP_NEEDS = {"hpchub-size", "squeue", "sacct", "sinfo", "ls", "cat", "grep", "head", "tail", "pwd"}

HOOKED = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                  "command": f"python3 ~/{perms.GUARD}"}]}]}}


def saved(commands, **extra) -> str:
    return json.dumps({"permissions": {"allow": [f"Bash({c}:*)" for c in sorted(commands)] + ["WebFetch"]},
                       **HOOKED, **extra})


def test_the_suggested_list_runs_nothing_arbitrary():
    assert not perms.defaults() & RUNS_ANYTHING, sorted(perms.defaults() & RUNS_ANYTHING)


def test_the_suggested_list_keeps_what_the_app_itself_needs():
    assert APP_NEEDS <= perms.defaults()
    out = perms.apply(perms.parse("", ""))
    assert "Bash(trash:*)" in out["permissions"]["allow"]


def test_a_fresh_cluster_gets_the_narrow_list():
    assert perms.parse('{"theme": "dark"}', "").allowed == perms.defaults()


def test_the_old_suggestion_saved_by_an_older_hpc_hub_is_narrowed_and_extras_kept():
    """Saved with every group ticked (the old preselection) and a command of its own: the old suggestion becomes the
    new one, the person's own command stays, and the page knows it changed (so Save, or migrate, writes it)."""
    p = perms.parse(saved(perms.OLD_DEFAULT | {"trash", "conda"}), json.dumps({"trash": True, "ask": ["scancel"]}))
    assert p.migrated
    assert p.allowed == perms.defaults() | {"conda", "trash"}
    assert not p.allowed & RUNS_ANYTHING


def test_a_list_someone_chose_is_never_changed():
    chosen = {"grep", "python3", "git"}  # not the whole old suggestion: a choice
    p = perms.parse(saved(chosen), json.dumps({"trash": True, "ask": []}))
    assert not p.migrated and p.allowed == chosen


def test_ticking_everything_after_the_change_stays_ticked():
    """guard.json says which suggestion the list was saved under: a list saved now is never narrowed again."""
    p = perms.parse(saved(perms.OLD_DEFAULT), json.dumps({"trash": True, "ask": [], "defaults": perms.DEFAULTS}))
    assert not p.migrated and perms.OLD_DEFAULT <= p.allowed


@pytest.fixture
def cluster_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".claude" / "hooks").mkdir(parents=True)
    return tmp_path


def test_saving_writes_which_suggestion_it_was_saved_under(cluster_home):
    perms.save(LocalShell(), perms.parse("", ""))
    assert json.loads((cluster_home / perms.GUARD_CONF).read_text())["defaults"] == perms.DEFAULTS


def test_migrate_narrows_the_old_suggestion_on_the_cluster_once(cluster_home):
    settings = cluster_home / perms.SETTINGS
    settings.write_text(saved(perms.OLD_DEFAULT | {"trash"}, env={"ANTHROPIC_API_KEY": "sk-test"}))
    (cluster_home / perms.GUARD_CONF).write_text(json.dumps({"trash": True, "ask": ["scancel", "discard"]}))
    assert perms.migrate(LocalShell()) is True
    s = json.loads(settings.read_text())
    allowed = {perms.RULE.fullmatch(r).group(1) for r in s["permissions"]["allow"] if perms.RULE.fullmatch(r)}
    assert allowed == perms.defaults() | {"trash"} and "WebFetch" in s["permissions"]["allow"]
    assert s["env"] == {"ANTHROPIC_API_KEY": "sk-test"}  # the rest of the file kept
    assert json.loads((cluster_home / perms.GUARD_CONF).read_text())["ask"] == ["discard", "scancel"]
    assert perms.migrate(LocalShell()) is False  # once


def test_migrate_leaves_a_chosen_list_and_a_fresh_cluster_alone(cluster_home):
    assert perms.migrate(LocalShell()) is False and not (cluster_home / perms.SETTINGS).exists()
    (cluster_home / perms.SETTINGS).write_text(saved({"python3", "grep"}))
    before = (cluster_home / perms.SETTINGS).read_text()
    assert perms.migrate(LocalShell()) is False
    assert (cluster_home / perms.SETTINGS).read_text() == before


# The list each release suggested, all ticked (GROUPS at each tag, `git show <tag>:hpc_hub/agents/permissions.py`).
UP_TO_0_2_6 = set("""awk basename bash biber bibtex cat cd chmod claude cmake cmp codex column comm cp curl cut date
    df diff dirname du echo env export file find free g++ gcc gdb gh git grep gunzip gzip head hostname jq kill
    latexmk ldd less ln ls lscpu make md5sum mkdir ml module mv nl nproc nvcc od paste pdfinfo pdflatex pdftoppm
    pdftotext perf pgrep pkill printenv printf ps pwd python python3 quota readlink realpath rg rmdir rsync sacct
    sacctmgr sbatch scontrol scp sed seff seq sh sha256sum sinfo sleep sort source sprio squeue sreport srun ssh sshare
    sstat stat strings tac tail tar tee test timeout touch tr tree true type ulimit uniq unzip wc wget which xargs xxd
    zcat zip""".split())
RELEASES = {"v0.1.0": UP_TO_0_2_6, "v0.2.0": UP_TO_0_2_6, "v0.2.2": UP_TO_0_2_6, "v0.2.3": UP_TO_0_2_6,
            "v0.2.4": UP_TO_0_2_6, "v0.2.5": UP_TO_0_2_6, "v0.2.6": UP_TO_0_2_6,
            "v0.2.7": UP_TO_0_2_6 | {"hpchub-size"}, "v0.2.8": UP_TO_0_2_6 | {"hpchub-size"},
            "v0.2.9": UP_TO_0_2_6 | {"hpchub-size"}, "v0.2.10": UP_TO_0_2_6 | {"hpchub-size"}}


@pytest.mark.parametrize("release", sorted(RELEASES))
def test_the_list_each_release_suggested_is_narrowed(release):
    p = perms.parse(saved(RELEASES[release] | {"trash", "conda"}), json.dumps({"trash": True, "ask": ["scancel"]}))
    assert p.migrated, release
    assert p.allowed == perms.defaults() | {"trash", "conda"}


def _tagged_lists() -> dict:
    root = Path(__file__).resolve().parents[2]
    tags = subprocess.run(["git", "tag", "--list", "v*"], cwd=root, capture_output=True, text=True).stdout.split()
    out = {}
    for tag in tags:
        res = subprocess.run(["git", "show", f"{tag}:hpc_hub/agents/permissions.py"], cwd=root, capture_output=True,
                             text=True)
        m = re.search(r"^GROUPS = \[\n(.*?)^\]", res.stdout, re.S | re.M)
        if res.returncode == 0 and m and "return set(KNOWN)" in res.stdout:  # all ticked: that release's suggestion
            out[tag] = {c for group in ast.literal_eval("[" + m.group(1) + "]") for c in group[-1].split()}
    return out


def test_the_release_table_matches_the_tagged_releases():
    tagged = _tagged_lists()
    if not tagged:
        pytest.skip("no release tags in this checkout")
    for tag, commands in tagged.items():
        assert RELEASES.get(tag) == commands, tag
