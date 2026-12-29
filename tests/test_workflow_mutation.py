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


@pytest.fixture(autouse=True)
def _not_the_jobs_own_settings(monkeypatch):
    """These tests also run inside the mutation job: what its steps set must not reach mutation.main here."""
    for name in ("SHARD", "SHARDS", "FILES", "FUNCTIONS", "TESTS", "LEFT", "ABOUT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """The tree this file is in as a git repository, with git's own folder in tmp_path: the checkout, or the mutation
    job's copy of it, which has none. add -N lists the files without reading them (.gitignore leaves out the rest)."""
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "tree.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(ROOT))
    subprocess.run(["git", "init", "-q"], cwd=ROOT, check=True, capture_output=True)
    subprocess.run(["git", "add", "-N", "."], cwd=ROOT, check=True, capture_output=True)


def job(name: str) -> str:
    start = WORKFLOW.index(f"\n  {name}:\n")
    end = re.search(r"\n  [^ \n#]", WORKFLOW[start + 1:])
    return WORKFLOW[start:start + 1 + end.start() if end else len(WORKFLOW)]


def code(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_it_runs_on_pull_requests_and_weekly_with_a_read_only_token_and_no_secrets():
    on = WORKFLOW[WORKFLOW.index("\non:\n"):WORKFLOW.index("\npermissions:")]
    assert "\n  pull_request:\n" in on and "pull_request_target" not in on and "workflow_run" not in on
    assert set(re.findall(r"^  (\w+):", on, re.M)) == {"pull_request", "schedule", "workflow_dispatch"}
    assert "\npermissions:\n  contents: read\n" in WORKFLOW
    body = code(WORKFLOW)
    assert "secrets." not in body and ": write" not in body and "id-token" not in body
    assert body.count("uses: actions/checkout@") == body.count("persist-credentials: false") == 5
    assert "${{ github.event.pull_request.title" not in body and "${{ github.head_ref" not in body
    for line in body.splitlines():  # values from the event reach the shell through env, never pasted into a script
        if line.strip().startswith("run:"):
            assert "${{" not in line, line


@pytest.mark.parametrize("name", ["python", "typescript", "rust"])
def test_each_tool_reports_without_failing_the_pull_request(name):
    j = job(name)
    # the weekly run (python only) fails as a whole when a shard does: a job allowed to fail hides that from everybody
    allowed = "${{ github.event_name == 'pull_request' }}" if name == "python" else "true"
    needs = "[targets, python-tests]" if name == "python" else "targets"
    assert f"    needs: {needs}\n" in j and f"    continue-on-error: {allowed}" in j
    assert re.search(r"\n    timeout-minutes: \d+\n", j)
    condition = {"python": "python-tests.outputs.ready == 'true'", "typescript": "targets.outputs.ts != ''",
                 "rust": "targets.outputs.rust != ''"}[name]
    assert f"if: needs.{condition}" in j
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
    wanted = (mutation.ROOT / "packaging" / "requirements-test.txt").read_text()
    names = {n.lower() for n in re.findall(r"^([A-Za-z][\w.-]*)", wanted, re.M)}
    assert "pytest" in names and names <= {n for n, _ in pinned}, "run python .github/ci/mutation.py lock"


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
    targets = job("targets")
    assert 'mutation.py targets "origin/$BASE" "$GITHUB_STEP_SUMMARY"' in targets and "fetch-depth: 0" in targets
    assert "set -o pipefail" in targets  # a choice that failed is red: tee's exit code would hide it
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
    # the real layout: every feature folder has its tests folder (CONTRIBUTING.md); a module no test reaches yet
    for area in ("core", "files", "compute", "agents"):
        assert mutation.python_tests([f"hpc_hub/{area}/no_such_module.py"]) == [f"tests/{area}/"]


def test_the_mutmut_config_names_the_files_and_tests(repository):
    text = mutation.mutmut_config(["hpc_hub/core/stall.py", "hpc_hub/core/a b.py"], ["tests/core/"])
    cfg = configparser.ConfigParser()
    cfg.read_string(text)
    m = cfg["mutmut"]
    assert m["source_paths"] == "hpc_hub/"
    assert m["only_mutate"].split("\n")[1:] == ["hpc_hub/core/stall.py", "hpc_hub/core/a b.py"]
    assert m["pytest_add_cli_args_test_selection"].strip() == "tests/core/"
    assert "packaging/" in m["also_copy"] and "bin/" in m["also_copy"]


def test_mutmut_leaves_out_the_tests_that_cant_judge_a_mutant(repository):
    """mutmut's copy of a module holds every mutant beside the original under other names: a test that reads the
    module's source (keys, imports, flags) finds them there and fails before any mutant is tested. One that goes by
    the clock fails beside three others for that alone, and each such failure would count as a bug noticed."""
    cfg = configparser.ConfigParser()
    cfg.read_string(mutation.mutmut_config(["hpc_hub/core/stall.py"], ["tests/core/"]))
    args = [a for a in cfg["mutmut"]["pytest_add_cli_args"].split("\n") if a]
    assert args[args.index("-m") + 1] == "not source_scan and not by_the_clock"
    conftest = (mutation.ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert '"markers", "source_scan:' in conftest and '"markers", "by_the_clock:' in conftest


def test_the_tests_that_go_by_the_clock_run_everywhere_else(repository):
    for wf in (mutation.ROOT / ".github" / "workflows").glob("*.yml"):
        assert "by_the_clock" not in wf.read_text(encoding="utf-8"), wf.name
    said = mutation.unfit(["tests/"])
    for mark, why in mutation.UNFIT.items():  # each use is a decorator of one test, which is what unfit counts
        uses = sum(len(re.findall(rf"\bmark\.{mark}\b", f.read_text(encoding="utf-8")))
                   for f in (mutation.ROOT / "tests").rglob("*.py") if f != Path(__file__).resolve())
        assert uses and f"{uses} that {why}" in said, (mark, uses, said)


def test_the_summary_says_how_many_tests_are_left_out(repository, tmp_path, monkeypatch):
    clock = "@pytest.mark.by_the_clock\ndef test_{}():\n    pass\n\n\n"
    _py(tmp_path, "tests/core/test_a.py", clock.format("a") + '@pytest.mark.parametrize("x", [1, 2])\n'
        + clock.format("b").replace("()", "(x)") + "@pytest.mark.source_scan\ndef test_c():\n    pass\n")
    _py(tmp_path, "tests/api/test_other.py", clock.format("d"))
    says = "Tests left out, so a bug that only they notice counts as not caught: "
    one = f"{says}1 that read the backend's source files, 2 that go by the clock."
    assert mutation.unfit(["tests/core/test_a.py"], tmp_path) == mutation.unfit(["tests/core/"], tmp_path) == one
    assert mutation.unfit(["tests/api/"], tmp_path) == f"{says}1 that go by the clock."
    _py(tmp_path, "tests/api/test_other.py", "def test_d():\n    pass\n")
    assert mutation.unfit(["tests/api/"], tmp_path) == mutation.unfit([], tmp_path) == ""
    # every job's summary starts with python_about, on a pull request and in the weekly run
    monkeypatch.setattr(mutation, "unfit", lambda tests: f"left out of {len(tests)}")
    weekly = dict(line.split("=", 1) for line in mutation.weekly(0).splitlines())
    assert weekly["python_about"].endswith(f" left out of {len(weekly['python_tests'].split())}")
    monkeypatch.setattr(mutation, "changed", lambda base, kinds="AMR": {} if kinds == "D" else {
        "hpc_hub/core/stall.py": ""})
    monkeypatch.setattr(mutation, "_git", lambda *args: b"")
    lines, text, _ = mutation.targets("main")
    about = re.search("python_about=(.*)", lines)[1]
    assert re.search(r" left out of [1-9]\d*$", about) and about in text


@pytest.fixture
def pull_request(tmp_path, monkeypatch):
    """commit(files) commits them (None deletes one) in a scratch repository, which is mutation.py's ROOT. The first
    commit is main, the others the pull request's."""
    if sys.platform == "win32":
        pytest.skip("git in a scratch repository")
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", *args], cwd=root,
                       check=True, capture_output=True)

    def commit(files):
        for name, text in files.items():
            if text is None:
                (root / name).unlink()
            else:
                _py(root, name, text)
        git("add", "-A")
        git("commit", "-qm", "change")
        if not (root / ".git" / "refs" / "heads" / "pr").exists():
            git("checkout", "-qb", "pr")
    git("init", "-q", "-b", "main")
    monkeypatch.setattr(mutation, "ROOT", root)
    commit.git = git
    return commit


def run_targets(capsys, tmp_path) -> tuple[dict[str, str], str]:
    summary = tmp_path / "step-summary"
    summary.write_text("")
    assert mutation.main(["targets", "main", str(summary)]) == 0
    return dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines()), summary.read_text("utf-8")


def test_targets_reads_the_pull_requests_changes(pull_request, tmp_path, capsys):
    pull_request({"README.md": "a\n"})
    pull_request({"hpc_hub/core/stall.py": "def run():\n    return 1\n", "app/vpn-helper/src/dns.rs": "",
                  "app/src/rpc.ts": "", "app/src/nav.ts": ""})
    lines, text = run_targets(capsys, tmp_path)
    assert lines.pop("python_about") in text and "Chosen: 1 of the 1 functions" in text
    assert lines.pop("python_tests").split() == mutation.python_tests(["hpc_hub/core/stall.py"])
    assert lines == {"python": "hpc_hub/core/stall.py", "python_functions": "hpc_hub.core.stall.x_run",
                     "ts": "src/nav.ts,src/rpc.ts", "rust": "app/vpn-helper", "ts_left": "0"}
    # every changed Python file is looked at, however many: only functions that changed cost time
    pull_request({f"hpc_hub/core/m{i:02}.py": "def f():\n    return 1\n" for i in range(20)}
                 | {f"app/src/m{i}.ts": "" for i in range(20)})
    lines, _ = run_targets(capsys, tmp_path)
    assert len(lines["python"].split()) == 21 and len(lines["python_functions"].split()) == 21
    assert len(lines["ts"].split(",")) == mutation.MOST and lines["ts_left"] == str(22 - mutation.MOST)
    for name in ("python", "python_functions", "python_about", "python_tests"):
        assert f"{name}: ${{{{ steps.pick.outputs.{name} }}}}" in job("targets")
    for name, output in (("FUNCTIONS", "python_functions"), ("ABOUT", "python_about")):
        assert f"{name}: ${{{{ needs.targets.outputs.{output} }}}}" in job("python").split("- if: always()")[1]


BEFORE = """import os
LIMIT = 5
OLD = 1


def same(a):
    return a + 1


def body(a):
    b = a + 1
    b += 1
    return b


def outer(a):
    def inner(b):
        return b + 1
    return inner(a)


def renamed(a):
    return a


@cache
def wrapped(a):
    return a


class Box:
    size = 3

    def get(self):
        return self.size

    @staticmethod
    def make(a):
        return a
"""


def chosen(after: str, before: str = BEFORE) -> tuple[list[str], list[str], list[str]]:
    c = mutation.choose("hpc_hub/core/x.py", after.encode(), before.encode())
    return ([n.removeprefix("hpc_hub.core.x.") for n in c.chosen],
            [n.removeprefix("hpc_hub.core.x.") for n, _ in c.left], c.outside)


@pytest.mark.parametrize("old,new,want", [
    ("return a + 1", "return a + 2", (["x_same"], [], [])),
    ("    b += 1\n", "", (["x_body"], [], [])),  # a deleted line
    ("return b + 1", "return b + 2", (["x_outer"], [], [])),  # a nested function is its outer one's
    ("def renamed", "def other", (["x_other"], [], [])),
    ("def same(a)", "def same(a, b=1)", (["x_same"], [], [])),
    ("@cache\ndef wrapped(a):\n    return a", "@cache\ndef wrapped(a):\n    return 1", ([], ["x_wrapped"], [])),
    ("@cache\n", "", (["x_wrapped"], [], [])),  # a decorator less, and one more
    ("def same", "@cache\ndef same", ([], ["x_same"], [])),
    ("return self.size", "return 1", (["xǁBoxǁget"], [], [])),
    ("    def make(a):\n        return a", "    def make(a):\n        return 1", (["xǁBoxǁmake"], [], [])),
    ("LIMIT = 5", "LIMIT = 6", ([], [], ["2"])),  # a constant and a class attribute: no function, but said
    ("size = 3", "size = 4", ([], [], ["32"])),
    ("class Box:", "class Box(dict):", ([], [], ["31"])),
    ("OLD = 1\n", "", ([], [], ["removed lines"])),
    ("LIMIT = 5\nOLD = 1\n", "LIMIT = 5\nOLD = 1\nLIMIT = 5\n", ([], [], ["4"])),
    ("OLD = 1\n", "OLD = 1\nif OLD:\n    def late():\n        return 1\n", ([], [], ["4-6"])),
    ("    b += 1\n", "    # why\n\n    b += 1  # so\n", ([], [], [])),  # only comments
    ("import os\n", '"""What it is."""\nimport os\n', ([], [], ["1"])),  # a docstring can be printed
    ("LIMIT = 5\nOLD = 1\n", "OLD = 1\nLIMIT = 5\n", ([], [], ["2"])),  # another order
])
def test_a_change_chooses_the_functions_whose_code_it_touches(old, new, want):
    assert BEFORE.count(old) == 1
    assert chosen(BEFORE.replace(old, new)) == want


def test_one_of_two_equal_statements_that_is_gone_is_said():
    twice = BEFORE + "\n\nrun(1)\nrun(1)\n"
    assert chosen(BEFORE + "\n\nrun(1)\n", twice) == ([], [], ["removed lines"])
    assert chosen(twice, twice) == ([], [], [])


def test_a_new_file_chooses_all_its_functions_and_a_moved_function_none():
    everything = ["x_same", "x_body", "x_outer", "x_renamed", "xǁBoxǁget", "xǁBoxǁmake"]
    assert chosen(BEFORE, "") == (everything, ["x_wrapped"], ["1-3", "31-32"])
    moved = "def same(a):\n    return a + 1\n"
    assert chosen(BEFORE.replace(moved, "") + "\n\n" + moved) == ([], [], [])
    assert chosen(BEFORE, "this was not Python\n")[0] == everything  # nothing to compare with: all of it
    assert mutation.choose("hpc_hub/core/__init__.py", b"def f(): pass", b"").chosen == ["hpc_hub.core.x_f"]
    with pytest.raises(SystemExit, match="can't be read as Python"):  # never "nothing changed"
        chosen("def f(:\n")


def test_removed_functions_and_methods_are_named():
    c = mutation.choose("hpc_hub/core/x.py", b"def same(a):\n    return a + 1\n", BEFORE.encode())
    assert c.chosen == [] and c.removed == [f"hpc_hub.core.x.{n}" for n in (
        "x_body", "x_outer", "x_renamed", "xǁBoxǁget", "xǁBoxǁmake", "x_wrapped")]
    choices = {"hpc_hub/core/x.py": c}
    assert "removed functions: 6" in mutation.about(choices)
    assert "removed: `hpc_hub.core.x.x_body`, " in mutation.chosen_summary(choices)


LEFT_OUT = """import typing
from enum import Enum
from typing import Protocol as P, overload


class Shape(typing.Protocol):
    def area(self):
        return 1 + 1


class Other(P[int]):
    def area(self):
        return 1 + 1


class Color(Enum):
    RED = 1

    def __init__(self, n):
        self.n = n + 1

    def shown(self):
        return self.n + 1


class Text(str):
    def __new__(cls, a):
        return a + 1

    def __setattr__(self, a, b):
        self.x = b + 1

    def __getattribute__(self, a):
        return a + 1

    def plain(self, a):
        return a + 1


def skipped(a):  # pragma: no mutate block
    return a + 1


def partly(a):
    b = a + 1  # pragma: no mutate
    return b + 1


class Quiet:  # pragma: no mutate block
    def loud(self):
        return 1 + 1


@overload
def many(a: int): ...
@overload
def many(a: str): ...
def many(a):
    return a + 1
"""


def test_functions_that_mutmut_leaves_out_by_itself_are_named_and_not_chosen():
    c = mutation.choose("hpc_hub/core/x.py", LEFT_OUT.encode(), b"")
    assert [n.rpartition(".")[2] for n in c.chosen] == ["xǁColorǁshown", "xǁTextǁplain", "x_partly", "x_many"]
    assert {n.rpartition(".")[2]: why for n, why in c.left} == {
        "xǁShapeǁarea": "Protocol", "xǁOtherǁarea": "Protocol", "xǁColorǁ__init__": "Enum",
        "xǁTextǁ__new__": "special method", "xǁTextǁ__setattr__": "special method",
        "xǁTextǁ__getattribute__": "special method", "x_skipped": "pragma", "xǁQuietǁloud": "pragma",
        "x_many": "decorator"}
    assert len(c.pragmas) == 3 and '"no mutate" comments: ' in mutation.chosen_summary({"hpc_hub/core/x.py": c})
    again = mutation.choose("hpc_hub/core/x.py", LEFT_OUT.encode() + b"\n# more\n", LEFT_OUT.encode())
    assert again.chosen == again.left == again.removed == again.outside == []  # an overload is no change by itself


def test_mutmut_itself_makes_mutants_of_the_functions_the_choice_knows(tmp_path):
    """The rules of read_code against the real mutmut (only where it is installed: the mutation job): a new version
    that leaves out other functions fails here. In a process of its own, as this test may run inside mutmut."""
    pytest.importorskip("mutmut")
    _py(tmp_path, "setup.cfg", "[mutmut]\nsource_paths=hpc_hub/\n")
    _py(tmp_path, "hpc_hub/x.py", LEFT_OUT + BEFORE.replace("import os\n", ""))
    script = ("import json\nfrom mutmut.mutation.file_mutation import mutate_file_contents as m\n"
              "print(json.dumps(list(m('x.py', open('hpc_hub/x.py').read()).mutant_names)))")
    res = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr
    made = {mutation.NUMBERED.sub("", n) for n in json.loads(res.stdout)}
    known = mutation.read_code((tmp_path / "hpc_hub" / "x.py").read_bytes()).functions
    assert made == set(known) - {"x_renamed", "xǁBoxǁget", "xǁBoxǁmake"}  # these hold nothing to change


def test_what_cant_be_tested_is_a_warning_with_numbers_only(pull_request, tmp_path, capsys):
    pull_request({"hpc_hub/core/a.py": BEFORE})
    pull_request({"hpc_hub/core/a.py": BEFORE.replace("LIMIT = 5", "LIMIT = 6").replace("def renamed", "def other")})
    assert mutation.main(["targets", "main"]) == 0
    out, err = capsys.readouterr()
    assert err == ("::warning title=Not tested by the planted-bug check::removed functions: 1, files changed outside "
                   "functions (constants, imports, class bodies): 1\n") and "::warning" not in out


def test_what_mutmut_cant_test_is_listed_and_starts_no_job(pull_request, tmp_path, capsys):
    pull_request({"hpc_hub/core/a.py": BEFORE, "hpc_hub/core/b.py": BEFORE, "hpc_hub/core/c.py": BEFORE,
                  "hpc_hub/core/d.py": BEFORE})
    pull_request({"hpc_hub/core/a.py": BEFORE.replace("LIMIT = 5", "LIMIT = 6"), "hpc_hub/core/b.py": None,
                  "hpc_hub/core/c.py": BEFORE.replace("@cache\n", "@cache\n@cache\n"),
                  "hpc_hub/core/d.py": BEFORE + "# more\n"})
    lines, text = run_targets(capsys, tmp_path)
    assert lines["python"] == lines["python_functions"] == lines["python_tests"] == ""  # python's if: skips the job
    assert "Chosen: 0 of the 21 functions in the changed Python files (4)" in text and "Nothing to mutate" in text
    assert "`hpc_hub/core/a.py`: 0 of 7 functions chosen; changed outside functions: 2\n" in text
    assert "`hpc_hub/core/c.py`: 0 of 7 functions chosen; " in text
    assert "; changed, but mutmut leaves out: `hpc_hub.core.c.x_wrapped` (decorator)\n" in text
    assert "plants no bug in (decorated ones and others): 1," in text
    assert "`hpc_hub/core/b.py`: 0 of 0 functions chosen; removed: `hpc_hub.core.b.x_same`, " in text  # a deleted file


@pytest.mark.parametrize("to", ["tools/b.py", "hpc_hub/vendor/b.py", "hpc_hub/core/b.txt"])
def test_a_file_moved_out_of_the_backend_is_named_as_removed(pull_request, tmp_path, capsys, to):
    pull_request({"hpc_hub/core/b.py": BEFORE})
    pull_request({"hpc_hub/core/b.py": None, to: BEFORE})  # unchanged: git calls it a rename
    assert mutation.changed("main") == {to: "hpc_hub/core/b.py"}
    lines, text = run_targets(capsys, tmp_path)
    assert lines["python"] == "" and "removed functions: 7" in lines["python_about"]
    assert "`hpc_hub/core/b.py`: 0 of 0 functions chosen; removed: `hpc_hub.core.b.x_same`, " in text


def test_a_renamed_file_is_compared_with_the_one_it_was(pull_request, tmp_path, capsys):
    pull_request({"hpc_hub/core/a.py": BEFORE})
    pull_request({"hpc_hub/core/a.py": None, "hpc_hub/files/ü.py": BEFORE.replace("return a + 1", "return a + 2")})
    assert mutation.changed("main") == {"hpc_hub/files/ü.py": "hpc_hub/core/a.py"}  # git would quote the name
    assert run_targets(capsys, tmp_path)[0]["python_functions"] == "hpc_hub.files.ü.x_same"


@pytest.mark.parametrize("name", ["hpc_hub/core/a`b.py", "hpc_hub/core/a*.py", "hpc_hub/core/<b>.py"])
def test_a_python_file_whose_name_is_a_pattern_or_markdown_stops_the_targets(name, monkeypatch):
    monkeypatch.setattr(mutation, "changed", lambda base, kinds="AMR": {name: ""} if kinds == "AMR" else {})
    with pytest.raises(SystemExit, match="unusual character"):
        mutation.targets("origin/main")


@pytest.mark.parametrize("name", ["hpc_hub/core/a b.py", "hpc_hub/core/a\nrust=x.py", "app/src/a b.ts",
                                  "app/src/a,b.ts"])
def test_a_file_name_that_would_be_read_as_two_values_stops_the_targets(name, monkeypatch):
    monkeypatch.setattr(mutation, "changed", lambda base, kinds="AMR": {name: ""} if kinds == "AMR" else {})
    with pytest.raises(SystemExit, match="can't be handed to the jobs"):
        mutation.targets("origin/main")


def test_the_summary_says_how_many_changed_files_were_left_out(tmp_path, capsys, monkeypatch):
    (tmp_path / "r.json").write_text(json.dumps({"files": {"a.ts": {"mutants": [{"status": "Killed"}]}}}))
    (tmp_path / "exit").write_text("0\n")
    assert "left out" not in run_summary(capsys, "stryker", tmp_path / "r.json", tmp_path / "exit")[1]
    monkeypatch.setenv("LEFT", "3")
    code, text = run_summary(capsys, "stryker", tmp_path / "r.json", tmp_path / "exit")
    assert code == 0 and "Only the first 8 changed files are mutated: 3 more were left out" in text
    assert "ts_left: ${{ steps.pick.outputs.ts_left }}" in job("targets")
    assert "LEFT: ${{ needs.targets.outputs.ts_left }}" in job("typescript")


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
    assert mutation.changed("main") == {"keep.py": "keep.py", "new file.py": ""}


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


def test_the_cli_writes_output_lines_and_refuses_unknown_commands(repository, monkeypatch, capsys):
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


def test_mutmut_copies_everything_beside_the_code_that_a_test_may_read(repository):
    # tests/api reads mobile/src-tauri/src/websignin.rs, so mutmut's copy needs it as well as mobile/src/
    m = configparser.ConfigParser()
    m.read_string(mutation.mutmut_config(["hpc_hub/core/stall.py"], ["tests/core/"]))
    also = m["mutmut"]["also_copy"].split()
    assert "hpc_hub/" not in also and "tests/" not in also  # mutmut copies those; a copy over them undoes mutants
    paths = tracked()
    assert "mobile/src-tauri/src/websignin.rs" in paths and ".github/ci/mutation.py" in paths
    for path in paths:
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
    assert code != 0 and "All" not in text and "0 mutants" in text and "2 not reached" in text
    code, text = run_summary(capsys, "mutmut", results, tmp_path / "no-exit-file")
    assert code != 0 and "did not finish" in text
    results.write_text("    m.x_f__mutmut_1: killed\n    m.x_f__mutmut_2: survived\n    m.x_f__mutmut_3: not checked\n")
    code, text = run_summary(capsys, "mutmut", results, ended)  # stopped part way
    assert code != 0 and "2 mutants" in text and "1 not reached" in text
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
    assert {"mutation-targets", "mutation-python-tests", "mutation-python", "mutation-typescript", "mutation-rust"} == {
        n.split(" (")[0] for n in check_names(WORKFLOW)}  # a job's shards: "mutation-python (shard 0)"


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
        report.write_text(json.dumps({"files": {"src/a.ts": {"mutants": [{"status": status}]}}}))
        code, text = run_summary(capsys, "stryker", report, ended)  # the only mutant: not "nothing to mutate" either
        assert code != 0 and str(status) in text and "Nothing to mutate" not in text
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
    run = job[job.index("- name: Mutants of the changed functions"):]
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
    assert ('summary stryker "$RUNNER_TEMP/stryker.json" "$RUNNER_TEMP/stryker-exit" '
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
    assert config == {"testRunner": "vitest", "vitest": {"configFile": ".stryker-ci/vitest.config.mjs"},
                      "plugins": ["@stryker-mutator/*", "./.stryker-ci/shard.mjs"], "checkers": ["shard"]}
    vitest = (folder / "vitest.config.mjs").read_text(encoding="utf-8")
    assert "import app from '../vite.config.ts'" in vitest and "asCheckedOut(id, copy, SRC)" in vitest
    # app/mutation.test.ts calls it: the same file, copied into app/.stryker-ci with the config
    assert "from './as-checked-out.mts'" in vitest and (folder / "as-checked-out.mts").is_file()
    app = Path(__file__).resolve().parents[1] / "app" / "mutation.test.ts"
    assert "from '../.github/ci/mutation/as-checked-out.mts'" in app.read_text(encoding="utf-8")


def test_each_mutant_runs_in_a_fresh_process_of_a_fork_server(repository):
    """forkserver: stats, the clean run and each mutant run in a new child of a process that never ran a test, so no
    run inherits what an earlier one left in memory (mutmut's default, fork, runs the stats and clean runs in its own
    process)."""
    m = configparser.ConfigParser()
    m.read_string(mutation.mutmut_config(["hpc_hub/core/stall.py"], ["tests/core/"]))
    assert m["mutmut"]["process_isolation"] == "forkserver"
    # the runs before the mutants are as the mutants' runs, one test after the other: a test that fails only so stops
    # the job there, and is not counted as catching every mutant; and beside others, tests that go by the clock failed
    assert not {"pytest_add_cli_args_clean_run", "pytest_add_cli_args_stats_run"} & set(m["mutmut"])


def _py(root: Path, path: str, text: str = "") -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


def test_a_module_is_tested_by_its_folder_and_by_every_test_that_reaches_it(tmp_path):
    """The folder rule stays, so the tests are never fewer than before, and the tests that reach the module through
    other modules of hpc_hub/ (or a helper of tests/) are added: a mutant only they catch is counted as caught."""
    for d in ("tests/core", "tests/files", "tests/api"):
        (tmp_path / d).mkdir(parents=True)
    _py(tmp_path, "hpc_hub/core/a.py")
    _py(tmp_path, "hpc_hub/files/b.py", "from ..core import a\n")
    _py(tmp_path, "hpc_hub/files/c.py", "import hpc_hub.files.b\n")
    _py(tmp_path, "tests/files/test_c.py", "from hpc_hub.files import c\n")
    _py(tmp_path, "tests/stand_in.py", "from hpc_hub.files.b import thing\n")
    _py(tmp_path, "tests/api/test_d.py", "from tests import stand_in\n")
    _py(tmp_path, "tests/api/test_none.py", "import json\n")
    assert mutation.python_tests(["hpc_hub/core/a.py"], tmp_path) == [
        "tests/api/test_d.py", "tests/core/", "tests/files/test_c.py"]
    assert mutation.python_tests(["hpc_hub/files/c.py"], tmp_path) == ["tests/files/"]  # in its folder already
    assert mutation.python_tests(["hpc_hub/globus/api.py"], tmp_path) == ["tests/"]


def test_the_real_selection_is_never_smaller_than_the_folder_rule():
    for f in ("hpc_hub/core/ssh_bridge.py", "hpc_hub/core/toml_file.py", "hpc_hub/connect/vpn_local.py"):
        got = mutation.python_tests([f])
        folder = f"tests/{Path(f).parts[1]}/"
        assert got == ["tests/"] or folder in got, (f, got)


@pytest.mark.parametrize("shards", mutation.SHARDS)
def test_the_shards_split_the_mutants_between_them_once_each(shards):
    import fnmatch
    names = [f"hpc_hub.core.x.x_f__mutmut_{n}" for n in range(1, 230)] + ["hpc_hub.core.x.xǁCǁm__mutmut_7"]
    for name in names:
        mine = [k for k in range(shards) if mutation.in_shard(name, (k, shards))]
        globbed = [k for k in range(shards)
                   if any(fnmatch.fnmatchcase(name, g) for g in mutation.shard_globs((k, shards)))]
        assert len(mine) == 1 and mine == globbed, (name, mine, globbed)
    assert mutation.in_shard("anything", None) and mutation.shard_globs(None) == []


@pytest.mark.parametrize("said", ["", "1/5", "5/5", "-1/5", "0/3", "0/0", "a/5", "0/5/1", " 0/5"])
def test_a_shard_is_read_only_in_its_exact_form(said):
    if said in ("", "1/5"):
        assert mutation.shard(said) == (None if not said else (1, 5))
    else:
        with pytest.raises(ValueError):
            mutation.shard(said)


def test_a_shards_summary_counts_only_its_mutants_and_says_how_many_of_how_many(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FILES", "hpc_hub/a.py")
    monkeypatch.setenv("SHARD", "1/5")
    meta = tmp_path / "mutants" / "hpc_hub"
    meta.mkdir(parents=True)
    keys = {f"hpc_hub.a.x_f__mutmut_{n}": 0 for n in range(1, 21)}
    (meta / "a.py.meta").write_text(json.dumps({"exit_code_by_key": keys}))
    results, ended = tmp_path / "results.txt", tmp_path / "exit"
    lines = [f"    hpc_hub.a.x_f__mutmut_{n}: not checked" for n in range(1, 21)]  # the other shards' mutants
    lines[0] = "    hpc_hub.a.x_f__mutmut_1: killed"
    lines[5] = "    hpc_hub.a.x_f__mutmut_6: survived"
    lines[10] = "    hpc_hub.a.x_f__mutmut_11: killed"
    lines[15] = "    hpc_hub.a.x_f__mutmut_16: killed"
    results.write_text("\n".join(lines) + "\n")
    ended.write_text("0\n")
    code, text = run_summary(capsys, "mutmut", results, ended, tmp_path / "mutants")
    assert code == 0 and "shard 2 of 5" in text, text
    assert "4 of 4 mutants tested, 3 caught, 1 survived" in text, text
    results.write_text("\n".join(lines[:6] + ["    hpc_hub.a.x_f__mutmut_11: not checked"] + lines[11:]) + "\n")
    ended.write_text("124\n")  # stopped by the time limit, part way
    code, text = run_summary(capsys, "mutmut", results, ended, tmp_path / "mutants")
    assert code != 0 and "3 of 4 mutants tested" in text, text
    results.write_text("\n".join(line.replace("killed", "not checked").replace("survived", "not checked")
                                 for line in lines) + "\n")
    code, text = run_summary(capsys, "mutmut", results, ended, tmp_path / "mutants")
    assert code != 0 and "0 of 4 mutants tested" in text, text  # nothing tested: never a pass


def test_the_python_job_runs_its_mutants_in_shards_within_a_time_limit():
    python = job("python")
    assert not [n for n in mutation.SHARDS if 100 % n]  # by the last two digits: any other number gives uneven shards
    split = "needs.python-tests.outputs"  # by the first job's times (plan)
    assert f"shard: ${{{{ fromJSON({split}.shards) }}}}" in python and "fail-fast: false" in python
    assert python.count(f'SHARD: "${{{{ matrix.shard }}}}/${{{{ {split}.count }}}}"') == 2  # the globs' step, summary's
    assert all(f"      {name}: ${{{{ steps.first.outputs.{name} }}}}\n" in job("python-tests")
               for name in ("ready", "count", "shards"))
    # the account runs 20 jobs at once, and the other checks need some of them
    assert int(re.search(r"max-parallel: (\d+)", python)[1]) <= 10
    run = code(python)
    assert 'mapfile -t globs < <(python .github/ci/mutation.py shard-globs)' in run
    limit = int(re.search(r"limit=\$\(\(SECONDS \+ (\d+) \* 60\)\)", run)[1])
    kill = int(re.search(r'timeout --signal=INT --kill-after=(\d+)m "\$\(\(limit - SECONDS\)\)s"', run)[1])
    assert mutation.GOAL + 20 <= mutation.LIMIT == limit  # what a shard is expected to take leaves some to spare
    assert limit + kill + 10 <= int(re.search(r"timeout-minutes: (\d+)", python)[1])  # the summary still runs


def test_the_tests_run_without_the_jobs_own_settings():
    """SHARD was set for the whole job, so the workflow's own tests read it when they ran inside the job, failed, and
    no mutant of a module tested by all of tests/ was ever tried."""
    python = code(job("python"))
    assert "SHARD:" not in python[:python.index("    steps:")]
    assert python.count("mutmut run") == 1
    before = python[:python.index("mutmut run")]
    assert "env -u FILES -u FUNCTIONS -u TESTS -u SHARD timeout" in before[before.index("mutate() ("):]


@pytest.mark.parametrize("said", ["0/5", "1/5", "4/5"])
def test_these_tests_pass_in_a_job_that_sets_its_shard(said):
    names = ("test_a_mutmut_run_that_tested_nothing_fails_the_step",
             "test_the_mutmut_parser_fails_closed_on_what_it_does_not_know",
             "test_nothing_to_mutate_is_neutral_not_a_failure")
    env = {**os.environ, "SHARD": said, "FILES": "hpc_hub/x.py", "TESTS": "tests/", "LEFT": "2",
           "FUNCTIONS": "hpc_hub.x.x_f", "ABOUT": "Chosen"}
    tests = [f"{Path(__file__)}::{n}" for n in names]
    res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert res.returncode == 0 and "3 passed" in res.stdout, res.stdout


def mutmut_run(tmp_path, monkeypatch, keys, lines, code, shard=""):
    """What a mutmut run left behind: the mutants it made of hpc_hub/a.py, its results and its exit code."""
    monkeypatch.setenv("FILES", "hpc_hub/a.py")
    monkeypatch.setenv("SHARD", shard)
    meta = tmp_path / "mutants" / "hpc_hub"
    meta.mkdir(parents=True, exist_ok=True)
    if keys is not None:
        (meta / "a.py.meta").write_text(json.dumps({"exit_code_by_key": dict.fromkeys(keys)}))
    source = {k.rpartition("__mutmut_")[0].rpartition(".")[2] for k in keys or ()}
    _py(tmp_path, "hpc_hub/a.py", "".join(  # the functions the mutants are of
        f"class {n.split('ǁ')[1]}:\n    def {n.split('ǁ')[2]}(): pass\n" if "ǁ" in n else f"def {n[2:]}(): pass\n"
        for n in source if n))
    (tmp_path / "results.txt").write_text("".join(f"    {k}: {v}\n" for k, v in lines.items()), encoding="utf-8")
    (tmp_path / "exit").write_text(f"{code}\n")
    return "mutmut", tmp_path / "results.txt", tmp_path / "exit", tmp_path / "mutants"


@pytest.mark.parametrize("k", range(5))
def test_mutants_without_a_number_are_not_understood_in_any_shard(k, tmp_path, monkeypatch, capsys):
    names = ["hpc_hub.a.x_f__v1", "hpc_hub.a.x_f__v2", "hpc_hub.a.x_f__v3"]
    for ended in (0, 1):
        run = mutmut_run(tmp_path, monkeypatch, names, dict.fromkeys(names, "survived"), ended, f"{k}/5")
        code, text = run_summary(capsys, *run)
        assert code != 0 and "Nothing to mutate" not in text and "hpc_hub.a.x_f__v1" in text, text
        assert mutation.main(["shard-empty", str(run[3])]) == 1


def test_every_mutant_made_must_be_in_the_results(tmp_path, monkeypatch, capsys):
    a, b = "hpc_hub.a.x_f__mutmut_1", "hpc_hub.a.x_f__mutmut_2"
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, [a, b], {a: "killed"}, 0))
    assert code != 0 and "made 2 mutants, but its results tell of 1" in text, text
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, [a], {a: "killed", b: "killed"}, 0))
    assert code != 0 and "made 1 mutants, but its results tell of 2" in text, text
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, [], {a: "killed"}, 0))
    assert code != 0 and "Nothing to mutate" not in text, text
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, [a, b], {a: "killed", b: "skipped"}, 0))
    assert code == 0 and "1 of 2 mutants tested" in text, text


def test_a_module_mutmut_kept_no_record_of_fails(tmp_path, monkeypatch, capsys):
    a = "hpc_hub.a.x_f__mutmut_1"
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, None, {a: "killed"}, 0))
    assert code != 0 and "record of its mutants is missing or not understood for hpc_hub/a.py" in text, text


def test_a_run_the_time_limit_stopped_is_never_nothing_to_mutate(tmp_path, monkeypatch, capsys):
    for ended, passes in ((1, True), (0, True), (124, False), (137, False)):
        code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, [], {}, ended))
        assert (code == 0) is passes and ("Nothing to mutate" in text) is passes, (ended, text)


def test_a_shard_with_no_mutant_of_its_own_tests_them_all(tmp_path, monkeypatch, capsys):
    """No function has 5 mutants, so no number is shard 0's: it said the changed code holds no mutant, and passed
    even when mutmut had failed. The job now runs all of them there, and the summary counts all of them."""
    names = [f"hpc_hub.a.x_f__mutmut_{n}" for n in (1, 2, 3)]
    run = mutmut_run(tmp_path, monkeypatch, names, dict.fromkeys(names, "not checked"), 1, "0/5")
    assert mutation.main(["shard-empty", str(run[3])]) == 0
    code, text = run_summary(capsys, *run)
    assert code != 0 and "Nothing to mutate" not in text and "0 of 3 mutants tested" in text, text
    run = mutmut_run(tmp_path, monkeypatch, names, {**dict.fromkeys(names, "killed"), names[1]: "survived"}, 0, "0/5")
    code, text = run_summary(capsys, *run)
    assert code == 0 and "3 of 3 mutants tested, 2 caught, 1 survived" in text, text
    assert "None of the 3 mutants has a number of this shard's, so it tested all of them" in text
    mutmut_run(tmp_path, monkeypatch, names, {}, 0, "1/5")
    assert mutation.main(["shard-empty", str(run[3])]) == 1  # it has one
    mutmut_run(tmp_path, monkeypatch, [], {}, 1, "0/5")
    assert mutation.main(["shard-empty", str(run[3])]) == 1  # there are none at all
    python = code_of_the_mutants_step()
    again = python[python.index("shard-empty mutants; then"):]
    assert re.match(r'shard-empty mutants; then\n\s+code=0\n\s+mutate "\$\{every\[@\]\}" \|\| code=\$\?\n\s+fi\n',
                    again)
    assert python.index('mutate "${globs[@]}" || code=$?') < python.index("shard-empty") < python.index("mutmut-exit")


CHOSEN = "hpc_hub.a.x_f hpc_hub.a.xǁCǁm hpc_hub.a.x_g"


@pytest.mark.parametrize("shards", mutation.SHARDS)
def test_the_shards_split_only_the_chosen_functions_mutants_evenly(shards):
    import fnmatch
    chosen = mutation.functions(CHOSEN)
    sizes = {"x_f": 23, "xǁCǁm": 3, "x_g": 4, "x_other": 30, "x_ff": 9}
    names = [f"hpc_hub.a.{f}__mutmut_{n}" for f, most in sizes.items() for n in range(1, most + 1)]
    count = dict.fromkeys(range(shards), 0)
    for name in names:
        mine = [k for k in count if mutation.in_shard(name, (k, shards), chosen)]
        assert mine == [k for k in count if any(fnmatch.fnmatchcase(name, g)
                                                for g in mutation.shard_globs((k, shards), chosen))], name
        wanted = name.rpartition("__mutmut_")[0] in chosen
        assert len(mine) == wanted == mutation.in_shard(name, None, chosen) == any(
            fnmatch.fnmatchcase(name, g) for g in mutation.shard_globs(None, chosen)), name
        for k in mine:
            count[k] += 1
    assert sum(count.values()) == 30
    small = mutation.functions(" ".join(f"hpc_hub.a.x_f{i}" for i in range(20)))  # 20 functions of 1 mutant each
    split = [sum(mutation.in_shard(f"{f}__mutmut_1", (k, shards), small) for f in small) for k in count]
    assert sum(split) == 20 and max(split) - min(split) <= 1


def test_the_summary_counts_the_chosen_functions_mutants_by_what_became_of_them(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FUNCTIONS", CHOSEN)
    monkeypatch.setenv("ABOUT", "Chosen: 3 of the 9 functions")
    f = [f"hpc_hub.a.x_f__mutmut_{n}" for n in range(1, 7)]
    lines = dict(zip(f, ["killed", "survived", "timeout", "no tests", "not checked", "suspicious"], strict=True))
    lines |= {"hpc_hub.a.xǁCǁm__mutmut_1": "killed", "hpc_hub.a.x_other__mutmut_1": "not checked"}
    run = mutmut_run(tmp_path, monkeypatch, lines, lines, 0)
    code, text = run_summary(capsys, *run)
    assert code != 0 and "1 mutants were made but never tested" in text, text  # one not reached: red
    assert ("Counts: 5 of 7 mutants tested, 3 caught, 1 survived, 1 timed out (counted as caught), 1 had no test, "
            "1 not reached, 1 without a clear answer.") in text, text
    assert "Chosen: 3 of the 9 functions" in text and "nothing in them is tested: `hpc_hub.a.x_g`." in text
    lines[f[4]] = "killed"
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, lines, lines, 0))
    assert code == 0 and "x_other" not in text and "0 not reached" in text, text  # not chosen: not missed either


def test_a_run_whose_mutants_no_test_reaches_fails(tmp_path, monkeypatch, capsys):
    lines = {"hpc_hub.a.x_f__mutmut_1": "no tests", "hpc_hub.a.x_f__mutmut_2": "no tests"}
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, lines, lines, 0))
    assert code != 0 and "0 of 2 mutants tested" in text and "no test reaches any of them" in text, text


def test_a_shard_with_none_of_the_chosen_functions_mutants_tests_all_of_those(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FUNCTIONS", "hpc_hub.a.x_f")
    names = [f"hpc_hub.a.x_f__mutmut_{n}" for n in (1, 2)]
    others = [f"hpc_hub.a.x_other__mutmut_{n}" for n in range(1, 11)]  # shard 1 of 10 has one of these
    lines = dict.fromkeys(names, "killed") | dict.fromkeys(others, "not checked")
    run = mutmut_run(tmp_path, monkeypatch, lines, lines, 0, "0/10")
    assert mutation.main(["shard-empty", str(run[3])]) == 0
    monkeypatch.delenv("SHARD")
    assert mutation.main(["shard-globs"]) == 0 and capsys.readouterr().out == "hpc_hub.a.x_f__mutmut_*\n"
    monkeypatch.setenv("SHARD", "0/10")
    code, text = run_summary(capsys, *run)
    assert code == 0 and "None of the 2 mutants" in text and "2 of 2 mutants tested" in text, text
    assert "mapfile -t every < <(env -u SHARD python .github/ci/mutation.py shard-globs)" in job("python")


def test_chosen_functions_without_a_mutant_pass_and_are_named(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FUNCTIONS", "hpc_hub.a.x_f")
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, [], {}, 1, "3/10"))  # mutmut stops with 1
    assert code == 0 and "Nothing to mutate" in text and "nothing in them is tested: `hpc_hub.a.x_f`." in text, text
    (tmp_path / "mutants" / "hpc_hub" / "a.py.meta").unlink()
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, None, {}, 1, "3/10"))
    assert code != 0 and "Nothing to mutate" not in text, text  # no record: it stopped before


def stats(seconds: dict[str, float]) -> dict:
    """mutmut's record of a first run: one test for each function, which takes so many seconds."""
    return {"tests_by_mangled_function_name": {f: [f"tests/test_a.py::test_{f}"] for f in seconds},
            "duration_by_test": {f"tests/test_a.py::test_{f}": s for f, s in seconds.items()}}


def test_the_number_of_shards_follows_the_time_the_mutants_should_take():
    def plan(seconds, each):
        return mutation.plan(stats(seconds), [f"{f}__mutmut_{n}" for f in seconds for n in range(1, each + 1)],
                             mutation.functions(" ".join(seconds)))
    assert plan({"m.x_f": 2}, 20).count == 1  # a small change
    slow = {f"m.x_{n}": 100 for n in range(10)}  # the clean run takes 1000 s
    counts = [plan(slow, each).count for each in (10, 60, 140, 300)]
    assert counts == [1, 2, 5, 10]  # more mutants, more jobs, each with some time to spare
    assert all(plan(slow, each).hung <= mutation.GOAL for each in (10, 60, 140, 300))
    assert plan({f: 5 for f in slow}, 300).count < 10  # as many mutants, but quick tests
    too_much = plan(slow, 3000)
    assert too_much.count == 25 and too_much.hung > mutation.LIMIT  # it runs, says so, and ends red
    # one slow function has its mutants in a few of many shards: the time is that of the fullest
    uneven = mutation.plan(stats({"m.x_f": 1500}), ["m.x_f__mutmut_1", "m.x_f__mutmut_101"])
    assert uneven.minutes == round(3 + 25 + 2 * (5 + 600) / 4 / 60) and uneven.count == 1
    assert mutation.plan({"tests_by_mangled_function_name": {}, "duration_by_test": {}}, ["m.x_f__mutmut_1"]).count == 1


@pytest.mark.parametrize("seconds,functions,each", [(1300, 1, 3), (2000, 8, 10), (1300, 3, 1), (5, 1, 1)])
def test_only_shards_with_a_mutant_start_and_no_more_than_help(seconds, functions, each, tmp_path, monkeypatch, capsys):
    """Tests of 1300 s are over the goal in any number of shards: three mutants then had 25 jobs, 22 with none."""
    names = [f"hpc_hub.a.x_f{i}" for i in range(functions)]
    keys = [f"{f}__mutmut_{n}" for f in names for n in range(1, each + 1)]
    monkeypatch.setenv("FUNCTIONS", " ".join(names))
    run = mutmut_run(tmp_path, monkeypatch, keys, {}, 1)
    (run[3] / "mutmut-stats.json").write_text(json.dumps(stats(dict.fromkeys(names, seconds))))
    assert mutation.main(["first", str(run[3]), str(tmp_path / "summary")]) == 0
    out = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    count, shards, chosen = int(out["count"]), json.loads(out["shards"]), mutation.functions(" ".join(names))

    def sizes(n):
        return [sum(mutation.in_shard(key, (k, n), chosen) for key in keys) for k in range(n)]
    assert shards == [k for k, size in enumerate(sizes(count)) if size] and sum(sizes(count)) == len(keys)
    if seconds > 1000:  # as each mutant takes as long as any other, the fullest shard is the one with the most
        assert count == min(n for n in mutation.SHARDS if max(sizes(n)) == min(max(sizes(m)) for m in mutation.SHARDS))
    else:
        assert count == 1
    assert f"split between {len(shards)} job" in (tmp_path / "summary").read_text("utf-8")


def test_a_mutant_in_a_shard_that_was_not_started_fails_every_summary(tmp_path, monkeypatch, capsys):
    names = [f"hpc_hub.a.x_f__mutmut_{n}" for n in range(1, 4)]
    run = mutmut_run(tmp_path, monkeypatch, names, dict.fromkeys(names, "killed"), 0, "1/5")
    monkeypatch.setenv("SHARDS", "[1, 2, 3]")  # the others have no mutant, so they need no job
    code, text = run_summary(capsys, *run)
    assert code == 0 and "not started" not in text, text
    for started, lost in (("[1]", 2), ("[1, 2]", 1), ("[]", 3)):
        monkeypatch.setenv("SHARDS", started)
        code, text = run_summary(capsys, *run)
        assert code != 0 and f"{lost} of the 3 mutants are in a shard that was not started" in text, text
    summary = job("python")[job("python").index("- if: always()"):]
    assert "\n          SHARDS: ${{ needs.python-tests.outputs.shards }}  #" in summary
    assert "shard: ${{ fromJSON(needs.python-tests.outputs.shards) }}\n" in job("python")  # the same list


@pytest.mark.parametrize("statuses,passes", [
    (["timeout"], True), (["timeout"] * 2, True),  # each can be an endless loop, which is a fair catch
    (["timeout"] * 3, False), (["timeout"] * 3 + ["no tests"], False),  # more likely the tests are too slow
    (["timeout"] * 3 + ["killed"], True), (["timeout"] * 3 + ["survived"], True)])
def test_a_shard_whose_mutants_all_timed_out_proves_nothing(statuses, passes, tmp_path, monkeypatch, capsys):
    """A test that checks nothing, with a slow fixture, was "All 4 mutants were caught by a test"."""
    lines = {f"hpc_hub.a.x_f__mutmut_{n}": status for n, status in enumerate(statuses, 1)}
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, lines, lines, 0))
    assert (code == 0) == passes and "caught by a test" not in text, text
    assert ("so this says nothing about the tests" in text) != passes, text
    if not {"survived", "no tests"} & set(statuses):
        assert f"All {len(statuses)} mutants were caught or timed out." in text, text


def test_the_first_job_says_when_there_is_too_much_for_all_the_shards(tmp_path, monkeypatch, capsys):
    keys = [f"hpc_hub.a.x_f__mutmut_{n}" for n in range(1, 9000)]
    monkeypatch.setenv("FUNCTIONS", "hpc_hub.a.x_f")
    run = mutmut_run(tmp_path, monkeypatch, keys, {}, 1)
    (run[3] / "mutmut-stats.json").write_text(json.dumps(stats({"hpc_hub.a.x_f": 300})))
    summary = tmp_path / "summary"
    assert mutation.main(["first", str(run[3]), str(summary)]) == 0
    assert "count=25\nshards=[0, 1, " in capsys.readouterr().out
    assert "some mutants may not be reached: that job is then red" in summary.read_text("utf-8")


def test_a_mutant_that_hangs_is_given_up_after_a_few_times_its_tests_time(repository, tmp_path, monkeypatch, capsys):
    """Three that hung in a function with 5 minutes of tests held three jobs up for 80 minutes each (15 times)."""
    m = configparser.ConfigParser()
    m.read_string(mutation.mutmut_config(["hpc_hub/core/stall.py"], ["tests/core/"]))
    more, spare = float(m["mutmut"]["timeout_multiplier"]), float(m["mutmut"]["timeout_constant"])
    assert (325 + spare) * more < 25 * 60
    assert more >= 4 and spare * more >= 30  # but not one that is only slow, beside three others
    lines = {"hpc_hub.a.x_f__mutmut_1": "timeout", "hpc_hub.a.x_f__mutmut_2": "killed"}
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, lines, lines, 0))
    assert code == 0 and "1 timed out (counted as caught)" in text
    assert "a bug that only makes the code slow can be among them: `hpc_hub.a.x_f__mutmut_1`." in text  # you can look


def test_the_shards_start_only_after_a_first_run_that_worked(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FUNCTIONS", "hpc_hub.a.x_f")
    summary, mutants = tmp_path / "summary", tmp_path / "mutants"

    def first(keys):
        mutmut_run(tmp_path, monkeypatch, keys, {}, 1)
        summary.write_text("")
        code = mutation.main(["first", str(mutants), str(summary)])
        return code, capsys.readouterr().out, summary.read_text("utf-8")
    code, out, text = first(["hpc_hub.a.x_f__mutmut_1"])
    assert code == 1 and out == "ready=false\n" and "No mutant was tested" in text  # mutmut kept no stats: it failed
    (mutants / "mutmut-stats.json").write_text(json.dumps(stats({"hpc_hub.a.x_f": 60})))
    code, out, text = first(["hpc_hub.a.x_f__mutmut_1"])
    assert code == 0 and out == "ready=true\ncount=1\nshards=[0]\n"
    assert "1 mutants, split between 1 job. The fullest should take about 4 minutes, or 9 when a mutant hangs." in text
    code, out, text = first([])
    assert code == 0 and out == "ready=false\n" and "Nothing to mutate" in text and "`hpc_hub.a.x_f`" in text
    (mutants / "hpc_hub" / "a.py.meta").unlink()
    (mutants / "mutmut-stats.json").unlink()
    assert first(None)[0] == 1  # it stopped before it made any


@pytest.mark.skipif(shutil.which("setsid") is None, reason="the mutation job runs on Linux")
@pytest.mark.parametrize("works_at,runs", [(1, 1), (2, 2), (9, 2)])
def test_the_first_run_of_the_tests_is_tried_twice(tmp_path, works_at, runs):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "mutmut").write_text('#!/bin/sh\necho x >> runs\nmkdir -p mutants\n'
                                 f'[ "$(wc -l < runs)" -ge {works_at} ] && echo {{}} > mutants/mutmut-stats.json\n'
                                 'exit 1\n')
    (bin_ / "python").write_text("#!/bin/sh\nexit 0\n")
    for tool in bin_.iterdir():
        tool.chmod(0o755)
    (tmp_path / "mutants").mkdir()  # one that the pull request holds: it says nothing about this run
    (tmp_path / "mutants" / "mutmut-stats.json").write_text("{}")
    env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}", "GITHUB_OUTPUT": str(tmp_path / "out"),
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    res = subprocess.run(["bash", "-e", "-c", run_block(job("python-tests"), "The tests of each function")],
                         cwd=tmp_path, capture_output=True, text=True, timeout=60, env=env)
    assert res.returncode == 0, res.stderr
    assert len((tmp_path / "runs").read_text().split()) == runs
    first, shards = job("python-tests"), job("python")
    assert "path: mutants/mutmut-stats.json" in first
    assert "name: mutation-python-tests\n          path: mutants\n" in shards
    assert shards.index("- run: rm -rf mutants") < shards.index("uses: actions/download-artifact@")


def test_mutants_of_a_function_that_the_choice_does_not_know_fail(tmp_path, monkeypatch, capsys):
    # Python reads the ligature as "fi", mutmut keeps it: the chosen name has no mutant, and the real one is unknown
    monkeypatch.setenv("FUNCTIONS", "hpc_hub.a.x_fix hpc_hub.a.x_g")
    lines = {"hpc_hub.a.x_g__mutmut_1": "killed", "hpc_hub.a.x_\ufb01x__mutmut_1": "not checked"}
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, lines, lines, 0))
    assert code != 0 and "doesn't know by that name, so they may be untested: `hpc_hub.a.x_\ufb01x`" in text, text
    del lines["hpc_hub.a.x_g__mutmut_1"]
    code, text = run_summary(capsys, *mutmut_run(tmp_path, monkeypatch, lines, {}, 1))
    assert code != 0 and "Nothing to mutate" not in text, text


def test_the_weekly_run_goes_through_all_of_the_backend(repository, monkeypatch, capsys):
    files = mutation.python_files(mutation.tracked())
    weeks = [mutation.portion(files, w) for w in range(100, 100 + mutation.PORTIONS)]
    assert all(weeks) and sorted(f for w in weeks for f in w) == sorted(files)  # each once, no week without any
    # the fullest week must fit in a night: 170 kB of code make some 240 mutants in the fullest of 25 jobs, which on the
    # slowest modules is all that a job can test in its time
    size = {f: (mutation.ROOT / f).stat().st_size for f in files}
    fullest = max(sum(size[f] for f in w) for w in weeks)
    assert fullest < 170_000, f"{fullest} bytes in one week: try other numbers for DEAL, or more weeks (PORTIONS)"
    monkeypatch.setattr(mutation.time, "time", lambda: 100.5 * 7 * 24 * 3600)
    assert mutation.main(["portion"]) == 0
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert lines["python"].split() == weeks[0] and lines["python_tests"]
    every = [n for f in weeks[0] for n in mutation.choose(f, (mutation.ROOT / f).read_bytes(), b"").chosen]
    assert lines["python_functions"].split() == every and every  # by name, or the shards would be uneven
    assert f"every function of {len(weeks[0])} files" in lines["python_about"]
    assert "mutation.py portion" in job("targets")


def test_the_weekly_run_is_over_by_the_morning():
    minute, hour = map(int, re.search(r'cron: "(\d+) (\d+) \* \* 6"', WORKFLOW).groups())
    morning = 12 * 60 - (hour * 60 + minute)  # 8 in New York is 12:00 UTC in summer, an hour later in winter
    at_once = int(re.search(r"max-parallel: (\d+)", job("python"))[1])
    rounds = -(-mutation.SHARDS[-1] // at_once)
    first = 50  # minutes for the first job (48 on 2026-12-26)
    late = 30  # GitHub starts a schedule late when it is busy
    assert late + first + rounds * mutation.GOAL <= morning  # GOAL has room for a mutant that hangs in each job


def code_of_the_mutants_step() -> str:
    python = code(job("python"))
    return python[python.index("- name: Mutants of the changed functions"):]


def test_a_test_that_reaches_a_module_through_a_conftest_is_selected(tmp_path):
    _py(tmp_path, "hpc_hub/core/a.py")
    _py(tmp_path, "tests/core/test_a.py")
    _py(tmp_path, "tests/conftest.py", "import pytest\n\n@pytest.fixture(autouse=True)\ndef _always():\n    pass\n\n"
        "@pytest.fixture\ndef server():\n    from hpc_hub.core import a\n\n"
        "@pytest.fixture(name='shell')\ndef _shell(server):\n    pass\n")
    _py(tmp_path, "tests/api/test_asks.py", "def test_x(server):\n    pass\n")
    _py(tmp_path, "tests/api/test_named.py", "def test_x(shell):\n    pass\n")
    _py(tmp_path, "tests/api/test_marked.py", "import pytest\npytestmark = pytest.mark.usefixtures('server')\n")
    _py(tmp_path, "tests/api/test_other.py", "def test_x(tmp_path):\n    pass\n")
    _py(tmp_path, "tests/lab/conftest.py", "import pytest\n\n@pytest.fixture\ndef lab(server):\n    pass\n")
    _py(tmp_path, "tests/lab/test_lab.py", "def test_x(lab):\n    pass\n")
    _py(tmp_path, "tests/all/conftest.py", "import pytest\nfrom hpc_hub.core import a\n\n"
        "@pytest.fixture(autouse=True)\ndef _here():\n    a.f()\n")
    _py(tmp_path, "tests/all/test_all.py", "def test_x():\n    pass\n")
    assert mutation.python_tests(["hpc_hub/core/a.py"], tmp_path) == [
        "tests/all/test_all.py", "tests/api/test_asks.py", "tests/api/test_marked.py", "tests/api/test_named.py",
        "tests/core/", "tests/lab/test_lab.py"]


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


@pytest.mark.skipif(sys.platform != "linux", reason="the mutation job runs on Linux")
def test_a_mutant_that_fills_the_memory_ends_only_itself(tmp_path):
    """An endless loop that adds to a list took all the memory: the runner was lost, twice, and nothing said why."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # asks for memory without using it, so that the test needs none itself when the limit is gone
    ask = "import mmap, sys; mmap.mmap(-1, int(sys.argv[1]) << 30, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)"
    (bin_ / "mutmut").write_text(f"""#!/bin/sh
[ "$1" = run ] || exit 0
"{sys.executable}" -c "{ask}" 5 && echo "5 GB: yes"
"{sys.executable}" -c "{ask}" 8 || echo "8 GB: no"
exit 7
""")
    (bin_ / "python").write_text('#!/bin/sh\n[ "$2" != shard-empty ]\n')
    for tool in bin_.iterdir():
        tool.chmod(0o755)
    (tmp_path / ".github" / "ci").mkdir(parents=True)
    (tmp_path / ".github" / "ci" / "mutation.py").write_text("")
    script = run_block(job("python"), "Mutants of the changed functions")
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    res = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=60,
                         env=env)
    assert res.returncode == 0 and "5 GB: yes\n8 GB: no\n" in res.stdout, res.stdout + res.stderr
    assert (tmp_path / "mutmut-exit").read_text().strip() == "7"  # mutmut's own exit code still gets through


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
    script = run_block(job("python"), "Mutants of the changed functions")
    env = {**os.environ, "RUNNER_TEMP": str(temp), "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    res = subprocess.run(["bash", "-e", "-c", script], cwd=work, capture_output=True, text=True, timeout=60, env=env,
                         start_new_session=True)  # a step without its own session for mutmut would end here
    assert res.returncode == 0, res.stderr
    assert (temp / "mutmut-exit").read_text().strip() not in ("", "0")


def test_the_typescript_shards_are_the_ones_strykers_checker_works_out():
    # the same mutants and numbers as in app/mutation.test.ts, which asks shard.mjs
    mutants = [("src/a.ts", "StringLiteral", (1, 1, 1, 5)), ("src/a.ts", "BlockStatement", (3, 10, 9, 2)),
               ("src/components/x/View.tsx", "EqualityOperator", (12, 7, 12, 20))]
    assert [mutation.ts_shard_of(f, ts_mutant(kind, place), 8) for f, kind, place in mutants] == [6, 7, 4]


@pytest.mark.parametrize("said", ["8/8", "-1/8", "0/0", "a/8", "0/8/1", " 0/8", "3"])
def test_a_typescript_shard_is_read_only_in_its_exact_form(said):
    assert mutation.ts_shard("") is None and mutation.ts_shard("7/8") == (7, 8)
    with pytest.raises(ValueError):
        mutation.ts_shard(said)


def ts_mutant(kind: str, place: tuple[int, int, int, int], **more) -> dict:
    a, b, c, d = place
    return {"mutatorName": kind, "location": {"start": {"line": a, "column": b}, "end": {"line": c, "column": d}},
            **more}


def ts_run(tmp_path, monkeypatch, shard, lines, code=0, tested="Killed", made=None, reported=None, count=8):
    """What Stryker left behind in SHARD (None: in one job that tests them all): a mutant on each of LINES, the first
    REPORTED of them in its report; its log says it made MADE. Returns the summary's arguments."""
    mutants = []
    for n in lines:
        m = ts_mutant("StringLiteral", (n, 1, n, 9), id=str(n), status=tested)
        if shard is not None and (k := mutation.ts_shard_of("src/a.ts", m, count)) != shard:
            m |= {"status": "CompileError", "statusReason": f"shard {k}"}
        mutants.append(m)
    report, ended, log = tmp_path / "stryker.json", tmp_path / "stryker-exit", tmp_path / "stryker.log"
    report.write_text(json.dumps({"files": {"src/a.ts": {"mutants": mutants[:reported]}} if mutants else {}}))
    ended.write_text(f"{code}\n")
    log.write_text("INFO ProjectReader Found 1 of 412 file(s) to be mutated.\nINFO Instrumenter Instrumented 1 source "
                   f"file(s) with {len(mutants) if made is None else made} mutant(s)\n")
    monkeypatch.setenv("SHARD", f"{shard or 0}/{count}")
    return "stryker", report, ended, log


def test_the_typescript_shards_add_up_to_every_mutant(tmp_path, monkeypatch, capsys):
    lines = range(1, 201)
    tested = []
    for k in range(8):
        code, text = run_summary(capsys, *ts_run(tmp_path, monkeypatch, k, lines))
        n = int(re.search(r"Counts: (\d+) of (\d+) mutants tested", text)[1])
        assert code == 0 and f"shard {k + 1} of 8" in text and f"All {n} mutants were caught" in text, text
        assert f"{n} of {n} mutants tested" in text and "not tested" not in text, text
        tested.append(n)
    assert sum(tested) == 200 and all(tested)


def test_a_typescript_shard_with_a_mutant_lost_or_in_two_shards_fails(tmp_path, monkeypatch, capsys):
    lines = range(1, 41)
    code, text = run_summary(capsys, *ts_run(tmp_path, monkeypatch, 3, lines, made=41))  # one is not in the report
    assert code != 0 and "1 mutants were made but never tested" in text, text
    code, text = run_summary(capsys, *ts_run(tmp_path, monkeypatch, 3, lines, made=39))
    assert code != 0 and "Stryker made 39 mutants, but its report has 40" in text, text
    run = ts_run(tmp_path, monkeypatch, 3, lines)
    whole = json.loads(run[1].read_text())
    for theirs, said in ((True, {"status": "Killed", "statusReason": None}),  # another shard tests it too
                         (True, {"status": "CompileError", "statusReason": "shard 3"}),  # left to the wrong one
                         (False, {"status": "CompileError", "statusReason": "shard 5"})):  # no shard tests it
        report = json.loads(json.dumps(whole))
        m = next(m for m in report["files"]["src/a.ts"]["mutants"] if (m["status"] == "CompileError") is theirs)
        m |= said
        run[1].write_text(json.dumps(report))
        code, text = run_summary(capsys, *run)
        assert code != 0 and f"mutant {m['id']} is shard" in text, text
    run[1].write_text(json.dumps(whole))
    run[3].write_text("INFO ProjectReader Found 1 of 412 file(s) to be mutated.\n")
    code, text = run_summary(capsys, *run)
    assert code != 0 and "doesn't say how many mutants" in text, text
    run[1].write_text(json.dumps({"files": {"src/a.ts": {"mutants": [{"status": "Killed"}]}}}))  # no place
    code, text = run_summary(capsys, *run)
    assert code != 0 and "did not finish" in text, text


def test_a_typescript_shard_the_time_limit_stopped_says_how_many_it_tested(tmp_path, monkeypatch, capsys):
    run = ts_run(tmp_path, monkeypatch, 3, range(1, 101), code=124)
    report = json.loads(run[1].read_text())  # Stryker's partial report: the others' mutants, and those it got to
    mutants = report["files"]["src/a.ts"]["mutants"]
    mine = [m for m in mutants if m["status"] == "Killed"]
    report["files"]["src/a.ts"]["mutants"] = [m for m in mutants if m not in mine[2:]]
    run[1].write_text(json.dumps(report))
    code, text = run_summary(capsys, *run)
    assert code != 0 and "time limit stopped Stryker" in text and f"2 of {len(mine)} mutants tested" in text, text
    assert mutation.main(["ts-shard-empty", str(run[1]), str(run[3])]) == 1
    run[1].unlink()  # stopped before the first mutant: no report
    code, text = run_summary(capsys, *run)
    assert code != 0 and "did not finish" in text


def test_a_typescript_shard_with_no_mutant_of_its_own_tests_them_all(tmp_path, monkeypatch, capsys):
    k = next(k for k in range(8) if k not in {
        mutation.ts_shard_of("src/a.ts", ts_mutant("StringLiteral", (n, 1, n, 9)), 8) for n in (1, 2, 3)})
    run = ts_run(tmp_path, monkeypatch, k, (1, 2, 3))
    empty = ["ts-shard-empty", str(run[1]), str(run[3])]
    assert mutation.main(empty) == 0
    code, text = run_summary(capsys, *run)  # it did not go on to test them
    assert code != 0 and "Nothing to mutate" not in text and "None of the 3 mutants is this shard's" in text, text
    run = ts_run(tmp_path, monkeypatch, None, (1, 2, 3), tested="Survived")
    monkeypatch.setenv("SHARD", f"{k}/8")
    code, text = run_summary(capsys, *run)
    assert code == 0 and "so it tested all of them" in text and "3 of 3 mutants tested, 0 caught" in text, text
    assert mutation.main(empty) == 1  # done already
    ts_run(tmp_path, monkeypatch, k, ())
    assert mutation.main(empty) == 1  # there are none at all: every shard says so
    code, text = run_summary(capsys, *run)
    assert code == 0 and "Nothing to mutate" in text
    run[2].write_text("124\n")
    code, text = run_summary(capsys, *run)
    assert code != 0 and "Nothing to mutate" not in text


def test_the_typescript_job_goes_on_to_all_of_them_when_none_is_the_shards():
    step = code(job("typescript"))
    again = step[step.index("ts-shard-empty"):]
    assert re.match(r'ts-shard-empty "\$report" "\$RUNNER_TEMP/stryker.log"; then\n\s+mv "\$report" \S+\n'
                    r"\s+SHARD=0/1 mutate \|\| code=\$\?\n\s+fi\n", again)
    assert step.index("\n          mutate || code=$?") < step.index("ts-shard-empty") < step.index("stryker-exit")


def test_the_typescript_job_runs_its_mutants_in_shards_within_a_time_limit():
    ts = job("typescript")
    assert f"shard: {list(range(mutation.TS_SHARDS))}" in ts and "fail-fast: false" in ts
    assert ts.count(f'SHARD: "${{{{ matrix.shard }}}}/{mutation.TS_SHARDS}"') == 2  # Stryker's step, the summary's
    run = code(ts)
    assert run.count("stryker run") == 1 and '--incremental --incrementalFile "$report"' in run
    limit = int(re.search(r"limit=\$\(\(SECONDS \+ (\d+) \* 60\)\)", run)[1])
    kill = int(re.search(r'timeout --foreground --signal=INT --kill-after=(\d+)m "\$\(\(limit - SECONDS\)\)s"',
                         run)[1])
    assert limit + kill + 10 <= int(re.search(r"timeout-minutes: (\d+)", ts)[1])  # the summary still runs


def test_the_python_lock_has_the_versions_the_test_jobs_have():
    """An update of the test jobs' lock alone leaves this one behind, and the planted bugs meet another library."""
    def pins(lock) -> dict[str, str]:
        return dict(re.findall(r"^([a-z0-9][\w.-]*)==(\S+)", lock.read_text(encoding="utf-8"), re.M))
    ours, tests = pins(mutation.LOCK), pins(mutation.ROOT / "packaging" / "test-locks" / "test-linux.txt")
    other = {n: (v, tests[n]) for n, v in ours.items() if tests.get(n, v) != v}
    assert "asyncssh" in tests and not other, f"run python .github/ci/mutation.py lock: {other}"
