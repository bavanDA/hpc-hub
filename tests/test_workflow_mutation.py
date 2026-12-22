"""The pull request's mutation run (.github/workflows/mutation.yml, .github/ci/mutation.py): changed code only, read
only, never fails the pull request, and its summary never says "all caught" when nothing ran. Read as text, like
tests/test_workflow_attestations.py: CI's test runs have no YAML library."""

import configparser
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "mutation.yml").read_text(encoding="utf-8")
sys.path.insert(0, str(ROOT / ".github" / "ci"))

import mutation  # noqa: E402


def job(name: str) -> str:
    start = WORKFLOW.index(f"\n  {name}:\n")
    end = re.search(r"\n  [^ \n#]", WORKFLOW[start + 1:])
    return WORKFLOW[start:start + 1 + end.start() if end else len(WORKFLOW)]


def code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_it_runs_on_pull_requests_only_with_a_read_only_token_and_no_secrets():
    on = WORKFLOW[WORKFLOW.index("\non:\n"):WORKFLOW.index("\npermissions:")]
    assert "\n  pull_request:\n" in on and "pull_request_target" not in on and "workflow_run" not in on
    assert "\npermissions:\n  contents: read\n" in WORKFLOW
    body = code(WORKFLOW)
    assert "secrets." not in body and ": write" not in body and "id-token" not in body
    assert body.count("uses: actions/checkout@") == body.count("persist-credentials: false") == 4
    assert "${{ github.event.pull_request.title" not in body and "${{ github.head_ref" not in body
    for line in body.splitlines():  # values from the event reach the shell through env, never pasted into a script
        if line.strip().startswith("run:"):
            assert "${{" not in line, line


@pytest.mark.parametrize("name", ["python", "typescript", "rust"])
def test_each_tool_reports_without_failing_the_pull_request(name):
    j = job(name)
    assert "    needs: targets\n" in j and "    continue-on-error: true\n" in j
    assert re.search(r"\n    timeout-minutes: \d+\n", j)
    assert f"if: needs.targets.outputs.{'ts' if name == 'typescript' else name} != ''" in j
    summary = [s for s in j.split("\n      - ") if re.search(r'mutation\.py"? summary', s)]
    assert len(summary) == 1 and summary[0].startswith("if: always()") and '>> "$GITHUB_STEP_SUMMARY"' in summary[0]


def test_the_tools_are_pinned_and_checked_by_hash():
    install = "pip install --require-hashes --only-binary :all: -r .github/ci/mutation/locks/mutmut-linux.txt"
    python = code(job("python"))
    assert install in python and "pip install" not in python.replace(install, "")  # nothing installed unchecked
    ts = code(job("typescript"))
    assert "npm install" not in ts and "npx " not in ts  # npx fetches whatever version is newest
    assert "cp -R .github/ci/mutation app/.stryker-ci" in ts
    assert "npm ci --ignore-scripts --no-audit --no-fund\n        working-directory: app/.stryker-ci" in ts
    assert ".stryker-ci/node_modules/.bin/stryker run" in ts
    assert "cargo install --locked cargo-mutants@27.1.0" in job("rust")


def test_no_plain_value_holds_what_yaml_reads_as_a_key():
    # "--only-binary :all: -r" outside a block made the whole file invalid: GitHub ran nothing and failed the push
    for number, line in enumerate(WORKFLOW.splitlines(), 1):
        m = re.match(r"\s*(?:- )?[\w-]+: (?![|>\"'])(.+)", line)
        if m and not line.lstrip().startswith("#"):
            assert ": " not in m[1].split(" # ")[0], f"mutation.yml:{number}: use a | block"


def test_the_python_lock_pins_every_library_with_its_hashes_and_follows_its_input():
    lock = mutation.LOCK.read_text(encoding="utf-8")
    assert f"sha256 {mutation.input_hash()}" in lock.split("\n", 2)[1], "run python .github/ci/mutation.py lock"
    pinned = re.findall(r"^([a-z0-9][\w.-]*)==(\S+) \\\n(?:    --hash=sha256:[0-9a-f]{64}(?: \\)?\n)+", lock, re.M)
    assert len(pinned) == len(re.findall(r"^\S", lock, re.M)) - 2  # every line but the header's two is a pin
    assert {("mutmut", "3.10.0")} <= set(pinned) and {"pytest", "asyncssh", "keyring"} <= {n for n, _ in pinned}
    source = (mutation.TOOLS / "requirements.in").read_text()
    assert "-r ../../../packaging/requirements-test.txt" in source  # the test jobs' libraries,
    assert "-c ../../../packaging/test-locks/test-linux.txt" in source  # at their versions


def test_the_stryker_lock_holds_stryker_only_from_the_registry_with_no_install_scripts():
    wanted = {"@stryker-mutator/core": "10.2.0", "@stryker-mutator/vitest-runner": "10.2.0"}
    assert json.loads((mutation.TOOLS / "package.json").read_text())["devDependencies"] == wanted
    packages = json.loads((mutation.TOOLS / "package-lock.json").read_text())["packages"]
    assert packages[""]["devDependencies"] == wanted  # the lock was made from this package.json
    for name, version in wanted.items():
        assert packages[f"node_modules/{name}"]["version"] == version
    for name, entry in packages.items():
        if name:
            assert entry["resolved"].startswith("https://registry.npmjs.org/"), name
            assert entry["integrity"].startswith("sha512-") and not entry.get("hasInstallScript"), name
    # vitest is the runner's peer: the app's own copy, never a second one in the lock
    assert "legacy-peer-deps=true" in (mutation.TOOLS / ".npmrc").read_text()
    assert not [n for n in packages if n.endswith("node_modules/vitest")]


def test_each_tool_gets_only_the_changed_code():
    assert 'mutation.py targets "$BASE"' in job("targets") and "fetch-depth: 0" in job("targets")
    assert "mutmut-config > setup.cfg" in job("python")
    assert '--mutate "$FILES"' in job("typescript") and "--inPlace" in job("typescript")
    rust = job("rust")
    assert 'diff --relative "$BASE...HEAD" -- src' in rust and '--in-diff "$RUNNER_TEMP/$name.diff"' in rust
    assert "--cargo-arg=--locked" in rust


def test_the_files_each_tool_mutates():
    paths = ["hpc_hub/core/stall.py", "hpc_hub/api/methods/files.py", "hpc_hub/vendor/x.py", "tests/core/t.py",
             "app/src/rpc.ts", "app/src/rpc.test.ts", "app/src/demo/jobs.ts", "app/src/types/a.d.ts",
             "app/src/components/x/View.tsx", "app/src-tauri/src/links.rs", "app/src-tauri/build.rs",
             "app/vpn-helper/tests/a.rs", "README.md"]
    assert mutation.python_files(paths) == ["hpc_hub/core/stall.py", "hpc_hub/api/methods/files.py"]
    assert mutation.ts_files(paths) == ["app/src/rpc.ts", "app/src/components/x/View.tsx"]
    assert mutation.rust_crates(paths) == ["app/src-tauri"]
    assert mutation.rust_crates(["app/vpn-helper/src/dns.rs"]) == ["app/vpn-helper"]


def test_a_module_is_tested_with_its_own_folder_of_tests(tmp_path):
    for d in ("tests/core", "tests/api"):
        (tmp_path / d).mkdir(parents=True)
    assert mutation.python_tests(["hpc_hub/core/stall.py", "hpc_hub/api/methods/files.py"], tmp_path) == [
        "tests/api/", "tests/core/"]
    assert mutation.python_tests(["hpc_hub/globus/api.py"], tmp_path) == ["tests/"]  # no folder of its own
    assert mutation.python_tests(["hpc_hub/core/x.py", "hpc_hub/__init__.py"], tmp_path) == ["tests/"]
    # the real layout: every feature folder has its tests folder (CONTRIBUTING.md)
    for area in ("core", "files", "compute", "agents"):
        assert mutation.python_tests([f"hpc_hub/{area}/x.py"]) == [f"tests/{area}/"]


def test_the_mutmut_config_names_the_files_and_tests():
    text = mutation.mutmut_config(["hpc_hub/core/stall.py", "hpc_hub/core/a b.py"], ["tests/core/"])
    cfg = configparser.ConfigParser()
    cfg.read_string(text)
    m = cfg["mutmut"]
    assert m["source_paths"] == "hpc_hub/"
    assert m["only_mutate"].split("\n")[1:] == ["hpc_hub/core/stall.py", "hpc_hub/core/a b.py"]
    assert m["pytest_add_cli_args_test_selection"].strip() == "tests/core/"
    assert "packaging/" in m["also_copy"] and "bin/" in m["also_copy"]


def test_targets_reads_the_pull_requests_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(mutation, "changed", lambda base: ["hpc_hub/core/stall.py", "app/src/rpc.ts",
                                                          "app/src/nav.ts", "app/vpn-helper/src/dns.rs"])
    lines = dict(line.split("=", 1) for line in mutation.targets("origin/main").splitlines())
    assert lines == {"python": "hpc_hub/core/stall.py", "python_tests": "tests/core/", "ts": "src/rpc.ts,src/nav.ts",
                     "rust": "app/vpn-helper"}
    monkeypatch.setattr(mutation, "changed", lambda base: [f"hpc_hub/core/m{i}.py" for i in range(20)])
    assert len(mutation.targets("origin/main").splitlines()[0].split("=")[1].split()) == mutation.MOST


@pytest.mark.skipif(sys.platform == "win32", reason="git's three-dot diff in a scratch repository")
def test_changed_lists_added_and_modified_files_not_deleted_ones(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", *args], cwd=tmp_path,
                       check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    (tmp_path / "old.py").write_text("a\n")
    (tmp_path / "keep.py").write_text("a\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "pr")
    (tmp_path / "keep.py").write_text("b\n")
    (tmp_path / "new file.py").write_text("c\n")
    (tmp_path / "old.py").unlink()
    git("add", "-A")
    git("commit", "-qm", "change")
    monkeypatch.setattr(mutation, "ROOT", tmp_path)
    assert mutation.changed("main") == ["keep.py", "new file.py"]


def test_the_summary_lists_what_survived():
    results = "    hpc_hub.core.stall.x_run__mutmut_1: killed\n    hpc_hub.core.stall.x_run__mutmut_2: survived\n" \
              "    hpc_hub.core.stall.x_ok__mutmut_1: no tests\n    hpc_hub.core.stall.x_ok__mutmut_2: timeout\n"
    found, total, *_ = mutation.mutmut_outcomes(results)
    assert total == 4 and found == ["`hpc_hub.core.stall.x_run__mutmut_2` (survived)",
                                    "`hpc_hub.core.stall.x_ok__mutmut_1` (no tests)"]
    report = {"files": {"src/rpc.ts": {"mutants": [
        {"status": "Killed", "mutatorName": "EqualityOperator", "location": {"start": {"line": 3}}},
        {"status": "Survived", "mutatorName": "BooleanLiteral", "location": {"start": {"line": 9}}},
        {"status": "NoCoverage", "mutatorName": "StringLiteral"}]}}}
    assert mutation.stryker_outcomes(report)[:2] == (
        ["`src/rpc.ts:9` BooleanLiteral (Survived)", "`src/rpc.ts:?` StringLiteral (NoCoverage)"], 3)


def test_the_summary_never_says_all_caught_when_nothing_ran(tmp_path):
    for tool in ("mutmut", "stryker", "cargo"):
        assert "did not finish" in mutation.summary(tool, tmp_path / "missing")
    (tmp_path / "empty.txt").write_text("")
    (tmp_path / "exit").write_text("0\n")
    assert "No mutants were tested" in mutation.summary("mutmut", tmp_path / "empty.txt", tmp_path / "exit")
    (tmp_path / "bad.json").write_text("{not json")
    assert "did not finish" in mutation.summary("stryker", tmp_path / "bad.json")
    cargo = tmp_path / "cargo"
    cargo.mkdir()
    assert "did not finish" in mutation.summary("cargo", cargo)  # no crate ran
    (cargo / "vpn-helper").mkdir()
    assert "did not finish" in mutation.summary("cargo", cargo)  # it never wrote its exit code
    (cargo / "vpn-helper" / "exit").write_text("4\n")
    assert "did not finish" in mutation.summary("cargo", cargo)  # its tests failed before any mutant
    tauri = cargo / "src-tauri"
    tauri.mkdir()
    (tauri / "exit").write_text("0\n")  # finished, and wrote no outcomes: nothing in the changed lines to mutate
    (tauri / "listed").write_text("")
    (tauri / "listed-exit").write_text("0\n")
    text = mutation.summary("cargo", cargo)
    assert "No mutants were tested" in text and "vpn-helper: did not finish (the tests fail before any mutant)" in text
    (tauri / "mutants.out").mkdir()
    (tauri / "mutants.out" / "caught.txt").write_text("src/links.rs:4:5: replace f -> bool with true\n")
    (tauri / "mutants.out" / "missed.txt").write_text("")
    assert "All 1 mutants were caught" in mutation.summary("cargo", cargo)
    (tauri / "mutants.out" / "missed.txt").write_text("src/links.rs:9:1: replace g -> u8 with 0\n")
    (tauri / "exit").write_text("2\n")
    text = mutation.summary("cargo", cargo)
    assert "1 of 2 mutants were not caught" in text and "`src-tauri/src/links.rs:9:1: replace g -> u8 with 0`" in text


def test_the_rust_step_keeps_each_crates_exit_code():
    rust = job("rust")
    assert "|| code=$?" in rust and 'echo "$code" > "$RUNNER_TEMP/mutants/$name/exit"' in rust
    assert set(mutation.CARGO_ENDED) == {0, 1, 2, 3, 4, 5, 6, 70}  # mutants.rs/exit-codes.html
    assert [c for c, why in mutation.CARGO_ENDED.items() if not why] == [0, 2, 3]


def test_a_long_list_is_cut_and_counted(tmp_path):
    lines = "".join(f"    m.x_f__mutmut_{i}: survived\n" for i in range(mutation.SHOWN + 5))
    (tmp_path / "r.txt").write_text(lines)
    (tmp_path / "exit").write_text("0\n")
    text = mutation.summary("mutmut", tmp_path / "r.txt", tmp_path / "exit")
    assert text.count("\n- ") == mutation.SHOWN and "And 5 more." in text
    assert "\u2014" not in text and "\u2013" not in text  # no em or en dashes (CONTRIBUTING.md)


def test_the_cli_writes_output_lines_and_refuses_unknown_commands(monkeypatch, capsys):
    monkeypatch.setenv("FILES", "hpc_hub/core/stall.py")
    monkeypatch.setenv("TESTS", "tests/core/")
    assert mutation.main(["mutmut-config"]) == 0
    assert "only_mutate=\n    hpc_hub/core/stall.py\n" in capsys.readouterr().out
    assert mutation.main(["nope"]) == 2
    assert mutation.stryker_outcomes({"files": {}})[:2] == ([], 0)  # nothing tested, not "all caught"


def tracked() -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")


def test_mutmut_copies_everything_beside_the_code_that_a_test_may_read():
    # tests/api reads mobile/src-tauri/src/websignin.rs, so mutmut's copy needs it as well as mobile/src/
    m = configparser.ConfigParser()
    m.read_string(mutation.mutmut_config(["hpc_hub/core/stall.py"], ["tests/core/"]))
    also = m["mutmut"]["also_copy"].split()
    assert "hpc_hub/" not in also and "tests/" not in also  # mutmut copies those; a copy over them undoes mutants
    for path in tracked():
        if path and not path.startswith(("hpc_hub/", "tests/")):
            assert any(path == a or (a.endswith("/") and path.startswith(a)) for a in also), path


def run_summary(capsys, *args) -> tuple[int, str]:
    code = mutation.main(["summary", *map(str, args)])
    return code, capsys.readouterr().out


def test_a_mutmut_run_that_tested_nothing_fails_the_step(tmp_path, capsys):
    results, ended = tmp_path / "results.txt", tmp_path / "exit"
    results.write_text("")
    ended.write_text("1\n")  # the baseline test run failed: mutmut stops before any mutant
    code, text = run_summary(capsys, "mutmut", results, ended)
    assert code != 0 and "exit 1" in text and "0 mutants" in text
    ended.write_text("0\n")
    code, text = run_summary(capsys, "mutmut", results, ended)  # finished, yet nothing was mutated
    assert code != 0 and "0 mutants" in text
    results.write_text("    m.x_f__mutmut_1: not checked\n    m.x_f__mutmut_2: not checked\n")
    code, text = run_summary(capsys, "mutmut", results, ended)  # mutants made, none run: not "all caught"
    assert code != 0 and "All" not in text and "0 mutants" in text and "2 not tested" in text
    code, text = run_summary(capsys, "mutmut", results, tmp_path / "no-exit-file")
    assert code != 0 and "did not finish" in text
    results.write_text("    m.x_f__mutmut_1: killed\n    m.x_f__mutmut_2: survived\n    m.x_f__mutmut_3: not checked\n")
    code, text = run_summary(capsys, "mutmut", results, ended)  # stopped part way
    assert code != 0 and "2 mutants" in text and "1 not tested" in text
    results.write_text("    m.x_f__mutmut_1: killed\n    m.x_f__mutmut_2: survived\n")
    code, text = run_summary(capsys, "mutmut", results, ended)
    assert code == 0 and "1 of 2 mutants were not caught" in text


def test_a_stryker_run_that_tested_nothing_fails_the_step(tmp_path, capsys):
    report, ended = tmp_path / "mutation.json", tmp_path / "exit"
    ended.write_text("0\n")
    report.write_text(json.dumps({"files": {}}))
    code, text = run_summary(capsys, "stryker", report, ended)  # no mutant, and nothing says the files were found
    assert code != 0 and "Nothing to mutate" not in text
    log = tmp_path / "stryker.log"
    log.write_text("INFO ProjectReader Found 1 of 412 file(s) to be mutated.\n")
    code, text = run_summary(capsys, "stryker", report, ended, log)  # the files were there and hold no mutant
    assert code == 0 and "Nothing to mutate" in text
    log.write_text("WARN ProjectReader Warning: No files found for mutation with the given glob expressions.\n")
    code, text = run_summary(capsys, "stryker", report, ended, log)  # --mutate matched nothing: a broken run
    assert code != 0 and "Nothing to mutate" not in text and "no file to mutate" in text
    code, text = run_summary(capsys, "stryker", report, ended, tmp_path / "no-log")
    assert code != 0 and "Nothing to mutate" not in text
    report.write_text(json.dumps({"files": {"src/a.ts": {"mutants": [{"status": "Ignored"}, {"status": "Pending"},
                                                                     {"status": "CompileError"}]}}}))
    code, text = run_summary(capsys, "stryker", report, ended)
    assert code != 0 and "0 mutants" in text and "3 not tested" in text
    ok = {"files": {"src/a.ts": {"mutants": [{"status": "Killed"}, {"status": "Timeout"}]}}}
    report.write_text(json.dumps(ok))
    ended.write_text("1\n")  # e.g. the tests failed before any mutant
    code, text = run_summary(capsys, "stryker", report, ended)
    assert code != 0 and "exit 1" in text
    ended.write_text("0\n")
    code, text = run_summary(capsys, "stryker", report, ended)
    assert code == 0 and "All 2 mutants were caught" in text
    code, text = run_summary(capsys, "stryker", tmp_path / "missing.json", ended)
    assert code != 0 and "did not finish" in text


def test_a_cargo_run_that_tested_nothing_fails_the_step(tmp_path, capsys):
    cargo = tmp_path / "mutants"
    (cargo / "vpn-helper").mkdir(parents=True)
    (cargo / "vpn-helper" / "exit").write_text("4\n")  # the tests fail before any mutant
    code, text = run_summary(capsys, "cargo", cargo)
    assert code != 0 and "did not finish" in text
    tauri = cargo / "src-tauri"
    (tauri / "mutants.out").mkdir(parents=True)
    (tauri / "exit").write_text("2\n")
    (tauri / "mutants.out" / "missed.txt").write_text("src/links.rs:9:1: replace g -> u8 with 0\n")
    code, text = run_summary(capsys, "cargo", cargo)  # one crate tested, the other never started: not a pass
    assert code != 0 and "1 of 1 mutants were not caught" in text and "vpn-helper: did not finish" in text
    (cargo / "vpn-helper" / "exit").write_text("0\n")  # finished: no mutant in its changed lines
    (cargo / "vpn-helper" / "listed").write_text("")
    (cargo / "vpn-helper" / "listed-exit").write_text("0\n")
    code, text = run_summary(capsys, "cargo", cargo)
    assert code == 0 and "1 of 1 mutants were not caught" in text
    (tauri / "mutants.out" / "missed.txt").write_text("")
    (tauri / "mutants.out" / "unviable.txt").write_text("src/links.rs:9:1: replace g -> u8 with Default\n")
    code, text = run_summary(capsys, "cargo", cargo)  # an unviable mutant never ran a test
    assert code != 0 and "0 mutants" in text and "1 not tested" in text


@pytest.mark.parametrize("name,tool", [("python", "mutmut"), ("typescript", "stryker")])
def test_each_run_keeps_its_exit_code_for_the_summary(name, tool):
    j = code(job(name))
    assert f'echo "$code" > "$RUNNER_TEMP/{tool}-exit"' in j and "|| code=$?" in j
    assert re.search(rf'summary {tool} \S+ "\$RUNNER_TEMP/{tool}-exit"( \S+)? >> "\$GITHUB_STEP_SUMMARY"', j)
    assert "ended with" not in j  # a failed run is not swallowed by an echo


# The checks the "Protect main" ruleset requires (Settings > Rules): test.yml's jobs. A job of another workflow with
# the same name would add a second check run of that name, which can satisfy it or fail it.
REQUIRED = {"python", "python-windows", "python-fedora", "app", "mobile", "rust (windows-latest)"}


def check_names(text: str) -> set[str]:
    """Each job's check name: its name: if it has one, else its id."""
    jobs: dict[str, str] = {}
    job = None
    for line in text[text.index("\njobs:\n") + 7:].splitlines():
        if m := re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*", line):
            job = jobs[m[1]] = m[1]
        elif job and (m := re.fullmatch(r"    name: (.+)", line)):
            jobs[job] = m[1].strip().strip("'\"")
    return set(jobs.values())


def test_no_other_workflow_has_a_check_named_like_a_required_one():
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        if wf.name == "test.yml":
            continue
        names = check_names(wf.read_text(encoding="utf-8"))
        same = {n for n in names if n in REQUIRED or n.split(" (")[0] in {r.split(" (")[0] for r in REQUIRED}}
        assert not same, f"{wf.name}: {same} share a required check's name"
    assert {"mutation-targets", "mutation-python", "mutation-typescript", "mutation-rust"} == check_names(WORKFLOW)


def test_the_mutmut_parser_fails_closed_on_what_it_does_not_know(tmp_path, capsys):
    results, ended = tmp_path / "results.txt", tmp_path / "exit"
    ended.write_text("0\n")
    results.write_text("Warning: something\n")  # not a mutant
    code, text = run_summary(capsys, "mutmut", results, ended)
    assert code != 0 and "All" not in text
    results.write_text("    m.x_f__mutmut_1: killed\n    m.x_f__mutmut_2: brand new status\n")
    code, text = run_summary(capsys, "mutmut", results, ended)
    assert code != 0 and "brand new status" in text
    results.write_text("    m.x_f__mutmut_1: killed\n    m.x_f__mutmut_2: suspicious\n    m.x_f__mutmut_3: segfault\n")
    code, text = run_summary(capsys, "mutmut", results, ended)  # suspicious: not known to be caught
    assert code == 0 and "1 of 3 mutants were not caught" in text and "(suspicious)" in text
    report, ended = tmp_path / "mutation.json", tmp_path / "exit"
    for status in ("Weird", None):
        report.write_text(json.dumps({"files": {"src/a.ts": {"mutants": [{"status": "Killed"}, {"status": status}]}}}))
        code, text = run_summary(capsys, "stryker", report, ended)
        assert code != 0 and str(status) in text
    for broken in ([], {"files": []}, {"files": {"a.ts": {"mutants": "x"}}}, {"files": {"a.ts": [1]}}):
        report.write_text(json.dumps(broken))
        code, text = run_summary(capsys, "stryker", report, ended)  # not a report: no traceback, and not "nothing"
        assert code != 0 and "did not finish" in text, broken


def test_a_broken_exit_file_or_none_fails_without_a_traceback(tmp_path, capsys):
    results = tmp_path / "results.txt"
    results.write_text("    m.x_f__mutmut_1: killed\n")
    for said in ("--5", "abc", "", "0\n1", "1e3"):
        (tmp_path / "exit").write_text(said)
        code, text = run_summary(capsys, "mutmut", results, tmp_path / "exit")
        assert code != 0 and "did not finish" in text, said
    for tool, path in (("mutmut", results), ("stryker", tmp_path / "r.json")):
        (tmp_path / "r.json").write_text(json.dumps({"files": {"a.ts": {"mutants": [{"status": "Killed"}]}}}))
        code, text = run_summary(capsys, tool, path)  # no exit file: whether it finished is unknown
        assert code != 0 and "did not finish" in text


def test_nothing_to_mutate_is_neutral_not_a_failure(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FILES", "hpc_hub/a.py hpc_hub/b.py")
    results, ended = tmp_path / "results.txt", tmp_path / "exit"
    results.write_text("")
    ended.write_text("1\n")  # mutmut stops with 1 when no mutant was made
    meta = tmp_path / "mutants" / "hpc_hub"
    meta.mkdir(parents=True)
    (meta / "a.py.meta").write_text(json.dumps({"exit_code_by_key": {}}))
    code, text = run_summary(capsys, "mutmut", results, ended, tmp_path / "mutants")
    assert code != 0 and "did not finish" in text  # b.py was never mutated: not "nothing to mutate"
    (meta / "b.py.meta").write_text(json.dumps({"exit_code_by_key": {}}))
    code, text = run_summary(capsys, "mutmut", results, ended, tmp_path / "mutants")
    assert code == 0 and "Nothing to mutate" in text
    (meta / "b.py.meta").write_text(json.dumps({"exit_code_by_key": {"hpc_hub.b.x_f__mutmut_1": None}}))
    code, text = run_summary(capsys, "mutmut", results, ended, tmp_path / "mutants")
    assert code != 0 and "Nothing to mutate" not in text  # a mutant was made and never tested
    report = tmp_path / "mutation.json"
    report.write_text(json.dumps({"files": {"src/a.ts": {"mutants": []}}}))
    ended.write_text("0\n")
    code, text = run_summary(capsys, "stryker", report, ended)
    assert code == 0 and "Nothing to mutate" in text
    ended.write_text("1\n")
    code, text = run_summary(capsys, "stryker", report, ended)
    assert code != 0
    cargo = tmp_path / "cargo" / "src-tauri"
    cargo.mkdir(parents=True)
    (cargo / "exit").write_text("0\n")  # finished with no mutants.out: no mutant, or output gone elsewhere
    code, text = run_summary(capsys, "cargo", cargo.parent)
    assert code != 0 and "Nothing to mutate" not in text
    (cargo / "listed").write_text("")  # cargo mutants --in-diff --list: no mutant in the changed lines
    (cargo / "listed-exit").write_text("0\n")
    code, text = run_summary(capsys, "cargo", cargo.parent)
    assert code == 0 and "Nothing to mutate" in text
    (cargo / "listed").write_text("src/pty.rs:12:5: replace f -> bool with true\n")  # there were mutants
    code, text = run_summary(capsys, "cargo", cargo.parent)
    assert code != 0 and "mutants.out" in text
    (cargo / "listed").write_text("")
    (cargo / "listed-exit").write_text("1\n")  # the list itself failed
    code, text = run_summary(capsys, "cargo", cargo.parent)
    assert code != 0


def test_mutants_cannot_reach_the_checkout_and_the_summary_is_not_theirs():
    # git started in mutants/ finds no repository, and the summary runs a copy of mutation.py made before mutmut
    job = WORKFLOW[WORKFLOW.index("\n  python:\n"):WORKFLOW.index("\n  typescript:\n")]
    run = job[job.index("- name: Mutants of the changed modules"):]
    env = run[:run.index("run: |")]
    assert "GIT_CEILING_DIRECTORIES: ${{ github.workspace }}" in env  # git in mutants/ finds no repository
    script = run[run.index("run: |"):]
    assert script.index('cp .github/ci/mutation.py "$RUNNER_TEMP/mutation.py"') < script.index("mutmut run")
    summary = job[job.index("summary mutmut") - 200:job.index("summary mutmut")]
    assert summary.rstrip().endswith('run: python "$RUNNER_TEMP/mutation.py"')


def test_a_run_with_no_mutant_shows_how_it_knows():
    # Stryker's log says whether --mutate found the files; cargo-mutants lists the mutants of the diff first
    ts = code(job("typescript"))
    assert '2>&1 | tee "$RUNNER_TEMP/stryker.log"' in ts
    assert ('summary stryker app/reports/mutation/mutation.json "$RUNNER_TEMP/stryker-exit" '
            '"$RUNNER_TEMP/stryker.log"') in ts
    rs = code(job("rust"))
    listing = 'cargo mutants --in-diff "$RUNNER_TEMP/$name.diff" --list > "$RUNNER_TEMP/mutants/$name/listed"'
    assert listing in rs and rs.index(listing) < rs.index("--output")
    assert 'echo "$listed" > "$RUNNER_TEMP/mutants/$name/listed-exit"' in rs


def test_strykers_backup_of_app_is_outside_app():
    """--inPlace backs the whole of app/ up into tempDirName first, test files too. Left at app/.stryker-tmp, Vitest
    found those copies, whose ../../hpc_hub/locales/en.json is not there: the first test run failed and no mutant was
    tested (PR #70). The backup goes to the runner's temp folder, which no test run looks in."""
    run = code(job("typescript"))
    assert '--tempDirName "$RUNNER_TEMP/stryker-tmp"' in run


def test_tests_that_read_a_source_files_text_get_it_without_the_mutants():
    """Many app tests read a file's text (?raw). Stryker writes its mutants into that same file, so for a pull request
    that changed ChatView.tsx they failed in its first run and no mutant was tested (PRs #90 and #91)."""
    run = code(job("typescript"))
    copy, stryker = run.index('cp -R src "$MUTATION_SOURCES"'), run.index("/stryker run")
    assert run.index('export MUTATION_SOURCES="$RUNNER_TEMP/app-src"') < copy < stryker  # before any mutant is written
    assert "stryker run .stryker-ci/stryker.config.json --inPlace" in run
    folder = Path(__file__).resolve().parents[1] / ".github" / "ci" / "mutation"
    config = json.loads((folder / "stryker.config.json").read_text(encoding="utf-8"))
    assert config == {"testRunner": "vitest", "vitest": {"configFile": ".stryker-ci/vitest.config.mjs"}}
    vitest = (folder / "vitest.config.mjs").read_text(encoding="utf-8")
    assert "import app from '../vite.config.ts'" in vitest and "query !== 'raw'" in vitest


def run_block(text: str, step: str) -> str:
    """The shell of a step's run: | block."""
    lines = text[text.index(f"- name: {step}"):].splitlines()
    at = next(i for i, line in enumerate(lines) if line.strip() == "run: |")
    body = lines[at + 1:]
    indent = len(body[0]) - len(body[0].lstrip())
    block = []
    for line in body:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        block.append(line[indent:])
    return "\n".join(block)


@pytest.mark.skipif(sys.platform == "win32", reason="runs the step's bash")
@pytest.mark.parametrize("exit_code", [0, 3])
def test_the_stryker_step_keeps_strykers_own_exit_code(tmp_path, exit_code):
    app = tmp_path / "app"
    tool = app / ".stryker-ci" / "node_modules" / ".bin" / "stryker"
    (app / "src").mkdir(parents=True)
    tool.parent.mkdir(parents=True)
    tool.write_text(f"#!/bin/sh\necho 'Found 1 of 9 file(s) to be mutated'\nexit {exit_code}\n")
    tool.chmod(0o755)
    temp = tmp_path / "runner"
    temp.mkdir()
    script = run_block(job("typescript"), "Mutants of the changed files")
    # as GitHub runs a run: block with no shell: set (bash -e {0})
    res = subprocess.run(["bash", "-e", "-c", script], cwd=app, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "RUNNER_TEMP": str(temp), "FILES": "src/a.ts"})
    assert res.returncode == 0, res.stderr
    assert (temp / "stryker-exit").read_text().strip() == str(exit_code)
    assert "Found 1 of 9" in (temp / "stryker.log").read_text()


@pytest.mark.skipif(shutil.which("setsid") is None, reason="the mutation job runs on Linux")
def test_a_mutant_that_signals_its_process_group_ends_only_mutmut(tmp_path):
    # kill(0) reaches every process in the caller's group: on a hosted runner the step's, with the runner's worker
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "mutmut").write_text('#!/bin/sh\n[ "$1" = run ] && { kill -TERM 0; sleep 5; }\nexit 0\n')
    (bin_ / "python").write_text("#!/bin/sh\nexit 0\n")
    for tool in bin_.iterdir():
        tool.chmod(0o755)
    work = tmp_path / "work"
    (work / ".github" / "ci").mkdir(parents=True)
    (work / ".github" / "ci" / "mutation.py").write_text("")
    temp = tmp_path / "runner"
    temp.mkdir()
    script = run_block(job("python"), "Mutants of the changed modules")
    env = {**os.environ, "RUNNER_TEMP": str(temp), "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    res = subprocess.run(["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True, timeout=60, env=env,
                         start_new_session=True)  # a step without its own session for mutmut would end here
    assert res.returncode == 0, res.stderr
    assert (temp / "mutmut-exit").read_text().strip() not in ("", "0")
