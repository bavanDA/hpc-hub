"""The pull request's mutation run (.github/workflows/mutation.yml, .github/ci/mutation.py): changed code only, read
only, never fails the pull request, and its summary never says "all caught" when nothing ran. Read as text, like
tests/test_workflow_attestations.py: CI's test runs have no YAML library."""

import configparser
import json
import os
import re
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
    summary = [s for s in j.split("\n      - ") if "mutation.py summary" in s]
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


def _tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def test_a_module_is_tested_with_the_tests_that_import_it(tmp_path):
    """Only the test files that import a changed module (themselves, or through a helper of tests/) run against its
    mutants: the whole of tests/ took the run past its time and stopped at the first test that fails only in
    mutmut's copy."""
    _tree(tmp_path, {
        "tests/core/test_a.py": "from hpc_hub.core import stall\n",
        "tests/core/test_b.py": "import hpc_hub.core.stall as s\n",
        "tests/files/helpers.py": "from hpc_hub.core.stall import run\n",
        "tests/files/test_c.py": "from tests.files import helpers\n",
        "tests/agents/helpers/__init__.py": "from ...files.helpers import run\n",
        "tests/agents/test_i.py": "from .helpers import run\n",
        "tests/api/test_j.py": "MUTANT = 'hpc_hub.core.stall.x_run__mutmut_1: killed'\n",
        "tests/api/test_d.py": "def test(monkeypatch):\n    monkeypatch.setattr('hpc_hub.core.stall.run', None)\n",
        "tests/api/test_e.py": "from hpc_hub.core import stallion\n",
        "tests/test_f.py": "import os\n",
        "tests/clusters/test_g.py": "from hpc_hub.clusters import wulver\n",
        "tests/core/test_h.py": "from hpc_hub.core import (\n    paths,\n    stall,\n)\n",
    })
    assert mutation.python_tests(["hpc_hub/core/stall.py"], tmp_path) == [
        "tests/agents/test_i.py", "tests/api/test_d.py", "tests/core/test_a.py", "tests/core/test_b.py",
        "tests/core/test_h.py", "tests/files/test_c.py"]
    # a package's __init__ runs for every import of the package or of a module in it
    assert mutation.python_tests(["hpc_hub/clusters/__init__.py"], tmp_path) == ["tests/clusters/test_g.py"]
    assert mutation.python_tests(["hpc_hub/core/stall.py", "hpc_hub/clusters/__init__.py"], tmp_path) == [
        "tests/agents/test_i.py", "tests/api/test_d.py", "tests/clusters/test_g.py", "tests/core/test_a.py",
        "tests/core/test_b.py", "tests/core/test_h.py", "tests/files/test_c.py"]


def test_a_module_no_test_imports_is_tested_with_every_test(tmp_path):
    _tree(tmp_path, {"tests/core/test_a.py": "from hpc_hub.core import stall\n", "tests/test_b.py": "x = (\n"})
    assert mutation.python_tests(["hpc_hub/globus/api.py"], tmp_path) == ["tests/"]  # the mapping is unknown
    assert mutation.python_tests(["hpc_hub/core/stall.py", "hpc_hub/globus/api.py"], tmp_path) == ["tests/"]


def test_the_real_tests_of_a_module_are_files_that_exist():
    got = mutation.python_tests(["hpc_hub/core/stall.py"])
    assert "tests/core/test_stall.py" in got and "tests/" not in got
    assert all((mutation.ROOT / t).is_file() and Path(t).name.startswith("test_") for t in got)


def test_the_mutmut_config_names_the_files_and_tests():
    text = mutation.mutmut_config(["hpc_hub/core/stall.py", "hpc_hub/core/a b.py"], ["tests/core/"])
    cfg = configparser.ConfigParser()
    cfg.read_string(text)
    m = cfg["mutmut"]
    assert m["source_paths"] == "hpc_hub/"
    assert m["only_mutate"].split("\n")[1:] == ["hpc_hub/core/stall.py", "hpc_hub/core/a b.py"]
    assert m["pytest_add_cli_args_test_selection"].strip() == "tests/core/"
    assert "packaging/" in m["also_copy"] and "bin/" in m["also_copy"]


def test_mutmut_leaves_out_the_tests_that_read_the_backends_source():
    """mutmut's copy of a module holds every mutant beside the original under other names: a test that reads the
    module's source (keys, imports, flags) finds them there and fails before any mutant is tested."""
    cfg = configparser.ConfigParser()
    cfg.read_string(mutation.mutmut_config(["hpc_hub/core/stall.py"], ["tests/core/"]))
    args = [a for a in cfg["mutmut"]["pytest_add_cli_args"].split("\n") if a]
    assert args[args.index("-m") + 1] == "not source_scan"
    conftest = (mutation.ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert '"markers", "source_scan:' in conftest


def test_targets_reads_the_pull_requests_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(mutation, "changed", lambda base: ["hpc_hub/core/stall.py", "app/src/rpc.ts",
                                                          "app/src/nav.ts", "app/vpn-helper/src/dns.rs"])
    lines = dict(line.split("=", 1) for line in mutation.targets("origin/main").splitlines())
    assert lines["python"] == "hpc_hub/core/stall.py" and lines["ts"] == "src/rpc.ts,src/nav.ts"
    assert "tests/core/test_stall.py" in lines["python_tests"].split() and lines["rust"] == "app/vpn-helper"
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
    assert "No mutants were tested" in mutation.summary("mutmut", tmp_path / "empty.txt")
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
    text = mutation.summary("mutmut", tmp_path / "r.txt")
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
    return subprocess.run(["git", "ls-files", "--full-name", "--", ":/"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.split("\n")


def test_tracked_lists_the_repository_from_a_copy_inside_it(tmp_path):
    """The mutation job runs the tests in mutmut's copy (mutants/, untracked, inside the checkout): what the
    repository tracks is still listed whole, from its top."""
    def git(*args):
        subprocess.run(["git", "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", *args], cwd=tmp_path,
                       check=True, capture_output=True)
    (tmp_path / "packaging").mkdir()
    (tmp_path / "packaging" / "a.sh").write_text("true\n")
    (tmp_path / "README.md").write_text("hi\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    (tmp_path / "mutants").mkdir()
    assert sorted(mutation.tracked(tmp_path / "mutants")) == ["README.md", "packaging/a.sh"]
    assert sorted(mutation.tracked(tmp_path)) == ["README.md", "packaging/a.sh"]


def test_mutmut_copies_everything_beside_the_code_that_a_test_may_read():
    # PR #49's run: mutmut's copy had mobile/src/ but not mobile/src-tauri/src/websignin.rs, which tests/api reads,
    # so the tests failed before any mutant and nothing was tested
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
    code, text = run_summary(capsys, "stryker", report, ended)
    assert code != 0 and "0 mutants" in text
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
    (cargo / "vpn-helper" / "exit").write_text("0\n")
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
    assert re.search(rf'"\$RUNNER_TEMP/{tool}-exit"( "[^"]+")? >> "\$GITHUB_STEP_SUMMARY"', j)
    assert "ended with" not in j  # a failed run is not swallowed by an echo


GUARDED = {"t/test_mixed.py": (
    "def test_fails_only_here():\n    assert False, 'reads something the copy lacks'\n\n\n"
    "def test_fine():\n    assert True\n")}


def _pytest(root: Path, env: dict[str, str], tests: str = "t/test_mixed.py") -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "-p",
                           "tests.mutmut_guard", tests], cwd=root, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(ROOT), **env}, timeout=120)


def test_a_test_that_fails_only_in_mutmuts_copy_is_listed_and_the_run_goes_on(tmp_path):
    root = _tree(tmp_path / "copy", GUARDED)
    left = tmp_path / "left-out.txt"
    stats = _pytest(root, {"MUTANT_UNDER_TEST": "stats", "HPC_HUB_MUTMUT_LEFT_OUT": str(left)})
    assert stats.returncode == 0 and "1 passed" in stats.stdout and "1 skipped" in stats.stdout, stats.stdout
    lines = left.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and lines[0].startswith("t/test_mixed.py::test_fails_only_here\tcall\t")
    assert "reads something the copy lacks" in lines[0]
    mutant = _pytest(root, {"MUTANT_UNDER_TEST": "m.x_f__mutmut_1",
                            "HPC_HUB_MUTMUT_LEFT_OUT": str(left)})
    assert mutant.returncode == 0 and "1 passed" in mutant.stdout and "1 deselected" in mutant.stdout, mutant.stdout
    assert left.read_text(encoding="utf-8").splitlines() == lines  # said once
    clean = _pytest(root, {"MUTANT_UNDER_TEST": "", "HPC_HUB_MUTMUT_LEFT_OUT": str(left)})  # mutmut's clean run
    assert clean.returncode == 0 and "1 deselected" in clean.stdout, clean.stdout


def test_a_test_file_that_cannot_be_imported_in_mutmuts_copy_is_listed_too(tmp_path):
    root = _tree(tmp_path / "copy", {**GUARDED, "t/test_broken.py": "import no_such_module_here\n"})
    left = tmp_path / "left-out.txt"
    stats = _pytest(root, {"MUTANT_UNDER_TEST": "stats", "HPC_HUB_MUTMUT_LEFT_OUT": str(left)}, "t")
    assert stats.returncode == 0 and "1 passed" in stats.stdout, stats.stdout
    lines = sorted(left.read_text(encoding="utf-8").splitlines())
    assert [line.split("\t")[:2] for line in lines] == [["t/test_broken.py", "collect"],
                                                         ["t/test_mixed.py::test_fails_only_here", "call"]]
    assert "no_such_module_here" in lines[0]
    mutant = _pytest(root, {"MUTANT_UNDER_TEST": "m.x_f__mutmut_1", "HPC_HUB_MUTMUT_LEFT_OUT": str(left)}, "t")
    assert mutant.returncode == 0 and "1 passed" in mutant.stdout and "error" not in mutant.stdout, mutant.stdout
    assert _pytest(root, {"MUTANT_UNDER_TEST": "", "HPC_HUB_MUTMUT_LEFT_OUT": ""}, "t").returncode != 0


def test_outside_a_mutation_run_a_failing_test_still_fails(tmp_path):
    root = _tree(tmp_path / "copy", GUARDED)
    assert _pytest(root, {"MUTANT_UNDER_TEST": "", "HPC_HUB_MUTMUT_LEFT_OUT": ""}).returncode == 1
    left = tmp_path / "left-out.txt"
    assert _pytest(root, {"MUTANT_UNDER_TEST": "stats", "HPC_HUB_MUTMUT_LEFT_OUT": ""}).returncode == 1
    assert _pytest(root, {"MUTANT_UNDER_TEST": "fail", "HPC_HUB_MUTMUT_LEFT_OUT": str(left)}).returncode == 1
    assert not left.exists()


def test_the_python_job_lists_the_tests_left_out(tmp_path, capsys):
    results, ended, left = tmp_path / "results.txt", tmp_path / "exit", tmp_path / "left-out.txt"
    results.write_text("    m.x_f__mutmut_1: killed\n    m.x_f__mutmut_2: survived\n")
    ended.write_text("0\n")
    left.write_text("tests/core/test_a.py::test_x\tcall\tAssertionError: assert 1 == 2\n")
    code, text = run_summary(capsys, "mutmut", results, ended, left)
    assert code == 0 and "1 of 2 mutants were not caught" in text
    assert "1 test fails only in mutmut's copy" in text and "`tests/core/test_a.py::test_x`" in text
    assert "AssertionError: assert 1 == 2" in text
    python = job("python")
    assert 'export HPC_HUB_MUTMUT_LEFT_OUT="$RUNNER_TEMP/mutmut-left-out.txt"' in python
    step = python[python.index("mutation.py summary mutmut"):]
    assert '>> "$GITHUB_STEP_SUMMARY" || code=$?' in step and 'cat "$GITHUB_STEP_SUMMARY"' in step
    assert 'exit "$code"' in step  # the log shows it, and a run that proved nothing still fails the step
    assert 'mutmut-results.txt "$RUNNER_TEMP/mutmut-exit" "$RUNNER_TEMP/mutmut-left-out.txt"' in python
    conftest = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert 'pluginmanager.register(mutmut_guard' in conftest


def test_strykers_backup_of_app_is_outside_app():
    """--inPlace backs the whole of app/ up into tempDirName first, test files too. Left at app/.stryker-tmp, Vitest
    found those copies, whose ../../hpc_hub/locales/en.json is not there: the first test run failed and no mutant was
    tested. The backup goes to the runner's temp folder, which no test run looks in."""
    run = code(job("typescript"))
    assert '--tempDirName "$RUNNER_TEMP/stryker-tmp"' in run
