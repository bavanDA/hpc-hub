"""Which tests a change needs (.github/ci/choose_tests.py): through every way one file loads another, and all of them
whenever that can't be known."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "ci"))
import choose_tests as ct  # noqa: E402

# five features that know nothing of each other, and tests for each, so that no change reaches most of them
TREE = {
    "hpc_hub/__init__.py": "",
    "hpc_hub/a/__init__.py": "",
    "hpc_hub/a/low.py": "X = 1\n",
    "hpc_hub/a/mid.py": "from . import low\n",
    "hpc_hub/a/top.py": "def late():\n    from hpc_hub.a.mid import low\n",
    "hpc_hub/b/__init__.py": "",
    "hpc_hub/b/one.py": "",
    "hpc_hub/b/two.py": "",
    "hpc_hub/b/pick.py": "import importlib\nM = importlib.import_module(f'{__package__}.{input()}')\n",
    "hpc_hub/c/__init__.py": "import importlib, pkgutil\ndef load_all():\n"
                             "    for m in pkgutil.iter_modules(__path__):\n        importlib.import_module(m.name)\n",
    "hpc_hub/c/method.py": "",
    "hpc_hub/c/other.py": "",
    "hpc_hub/d/__init__.py": "",
    "hpc_hub/d/patched.py": "",
    "hpc_hub/d/script.py": "",
    "hpc_hub/d/by_path.py": "",
    "hpc_hub/e/__init__.py": "",
    "hpc_hub/e/words.json": "{}",
    "hpc_hub/nobody.py": "",
    "tests/__init__.py": "",
    "tests/conftest.py": "from hpc_hub.a import low\n",
    "tests/helpers.py": "",
    "tests/a/test_low.py": "from hpc_hub.a.low import X\n",
    "tests/a/test_top.py": "import hpc_hub.a.top\n",
    "tests/b/test_pick.py": "from hpc_hub.b import pick\n",
    "tests/c/test_method.py": "from hpc_hub.c import method\n",
    "tests/c/test_all.py": "from hpc_hub import c\nc.load_all()\n",
    "tests/d/test_patched.py": "def test(monkeypatch):\n    monkeypatch.setattr('hpc_hub.d.patched.f', 1)\n",
    "tests/d/test_script.py": "S = '''\nimport os\nfrom hpc_hub.d import script\n'''\n",
    "tests/d/test_by_path.py": "from pathlib import Path\nP = Path('d') / 'by_path.py'\n",
    "tests/d/test_shares.py": "from tests.d.test_patched import test\n",
    "tests/e/test_reads.py": "HERE = __file__\n",
    "tests/e/test_1.py": "", "tests/e/test_2.py": "", "tests/e/test_3.py": "",
    "tests/test_rules.py": "",
}
ALWAYS = {"tests/e/test_reads.py", "tests/test_rules.py"}


@pytest.fixture
def tree(tmp_path):
    for name, text in TREE.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def chosen(tree, *files, how="M"):
    got, why = ct.choose(tree, list(TREE), [(how, f) for f in files])
    assert why == ""
    assert ALWAYS <= got
    return {f.removeprefix("tests/") for f in got - ALWAYS}


@pytest.mark.parametrize("file, tests", [
    ("hpc_hub/a/low.py", {"a/test_low.py", "a/test_top.py"}),  # through mid, and an import in a function
    ("hpc_hub/a/mid.py", {"a/test_top.py"}),
    ("hpc_hub/a/__init__.py", {"a/test_low.py", "a/test_top.py"}),
    ("hpc_hub/b/one.py", {"b/test_pick.py"}),  # its name is made up as it runs
    ("hpc_hub/c/method.py", {"c/test_method.py", "c/test_all.py"}),
    ("hpc_hub/c/other.py", {"c/test_all.py"}),  # only who calls load_all
    ("hpc_hub/d/patched.py", {"d/test_patched.py", "d/test_shares.py"}),  # a name in a text; a test used by a test
    ("hpc_hub/d/script.py", {"d/test_script.py"}),  # Python in a text
    ("hpc_hub/d/by_path.py", {"d/test_by_path.py"}),
    ("hpc_hub/nobody.py", set()),
    ("tests/d/test_patched.py", {"d/test_patched.py", "d/test_shares.py"}),
    ("tests/e/test_1.py", {"e/test_1.py"})])
def test_a_change_needs_the_tests_that_can_load_it(tree, file, tests):
    assert chosen(tree, file) == tests


def test_several_changes_need_the_tests_of_each(tree):
    assert chosen(tree, "hpc_hub/a/mid.py", "hpc_hub/d/script.py") == {"a/test_top.py", "d/test_script.py"}


@pytest.mark.parametrize("how, file", [
    ("M", "hpc_hub/e/words.json"), ("M", "tests/helpers.py"), ("M", "tests/conftest.py"), ("A", "tests/a/world.py"),
    ("M", ".github/workflows/test.yml"), ("M", "packaging/release.py"), ("M", "packaging/test-locks/test-linux.txt"),
    ("M", "app/src/App.tsx"), ("M", "README.md"), ("D", "hpc_hub/a/low.py"), ("T", "hpc_hub/a/low.py"),
    ("A", "hpc_hub/not_there.py")])
def test_all_tests_run_when_what_a_file_does_is_not_known(tree, how, file):
    got, why = ct.choose(tree, list(TREE), [("M", "hpc_hub/a/mid.py"), (how, file)])
    assert got == {f for f in TREE if ct.is_test(f)} and file in why


def test_all_tests_run_without_a_change_and_when_a_file_can_not_be_read(tree):
    assert ct.choose(tree, list(TREE), [])[1]
    (tree / "hpc_hub/a/mid.py").write_text("def (")
    got, why = ct.choose(tree, list(TREE), [("M", "hpc_hub/b/one.py")])
    assert got == {f for f in TREE if ct.is_test(f)} and "SyntaxError" in why


def test_all_tests_run_when_a_change_reaches_most_of_them(tree):
    for f in TREE:
        if ct.is_test(f):
            (tree / f).write_text("import hpc_hub.a.low\n")
    got, why = ct.choose(tree, list(TREE), [("M", "hpc_hub/a/low.py")])
    assert got == {f for f in TREE if ct.is_test(f)} and "reaches" in why


def test_the_changes_are_gits(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.com", *args],
                       check=True, capture_output=True)
    git("init", "-q")
    for name in ("same", "changed", "gone", "old name"):
        (tmp_path / name).write_text(name * 50)
    git("add", ".")
    git("commit", "-qm", "1")
    (tmp_path / "changed").write_text("x")
    (tmp_path / "gone").unlink()
    (tmp_path / "old name").rename(tmp_path / "new name")
    git("add", "-A")
    git("commit", "-qm", "2")
    assert sorted(ct.changes(tmp_path, "HEAD~1", "HEAD")) == [
        ("A", "new name"), ("D", "gone"), ("D", "old name"), ("M", "changed")]


def test_the_report_names_the_failed_tests_that_were_not_chosen():
    records = [{"seconds": {"tests/a.py": 1, "tests/b.py": 2}, "failed": ["tests/b.py::test_x[1]"]},
               {"seconds": {"tests/a.py": 1}, "failed": ["tests/a.py::test_y"]}]
    text = ct.report({"tests/a.py"}, "", 2, records)
    assert "1 of 2 test files" in text and "50% of the test time" in text
    assert "Failed tests: 2. **Not chosen, so missed: 1.**\n- `tests/b.py::test_x[1]`\n" in text
    assert "missed: 0" in ct.report({"tests/a.py", "tests/b.py"}, "it is shared", 2, records)
    assert "not compared" in ct.report({"tests/a.py"}, "", 2, [])


def test_the_real_imports_that_no_import_line_shows():
    """The app's own dynamic ones: the methods, the job handlers, and psl.py, which is loaded by its path."""
    graph = ct.Graph(ROOT, ct.tracked(ROOT))
    methods = {f for f in graph.files if re.fullmatch(r"hpc_hub/api/methods/\w+\.py", f)}
    assert len(methods) > 20 and methods <= graph.uses["hpc_hub/api/__main__.py"]
    assert "hpc_hub/connect/psl.py" in graph.uses["hpc_hub/connect/sso.py"]
    assert "hpc_hub/agents/guard_files/answers.py" in graph.uses["hpc_hub/agents/ask_all.py"]
    papers = {f for f in graph.files if re.fullmatch(r"hpc_hub/api/methods/latex/[a-z]\w*\.py", f)}
    assert papers and papers <= graph.uses["hpc_hub/api/methods/latex/__init__.py"]
    runs = {f for f in graph.files if re.fullmatch(r"hpc_hub/multirun/[a-z]\w*\.py", f)}
    assert runs <= graph.uses["hpc_hub/multirun/handlers.py"] | {"hpc_hub/multirun/handlers.py"}
    # a new one: look whether the graph sees what it loads, and name it here
    assert {f for f in graph.files if f.startswith("hpc_hub/") and re.search(
        r"(?<!`)\b(?:import_module|iter_modules|walk_packages|spec_from_file_location)\(",
        (ROOT / f).read_text(encoding="utf-8"))} == {
            "hpc_hub/api/methods/__init__.py", "hpc_hub/api/methods/latex/__init__.py", "hpc_hub/connect/sso.py",
            "hpc_hub/core/fixload.py", "hpc_hub/multirun/handlers.py"}


def test_the_workflow_only_reports():
    test = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = re.search(r"\n  test-choice:\n(.*?)(?=\n  [\w-]+:\n|\Z)", test, re.S)[1]
    assert "github.event_name == 'pull_request'" in job and "HEAD^1 HEAD" in job and "fetch-depth: 2" in job
    parts = set(re.findall(r"\n  (python(?:-\w+)?-part):\n", test))
    assert len(parts) == 4 and set(re.search(r"needs: \[(.+)\]", job)[1].split(", ")) == parts
    assert "test-choice" not in test.replace(job, "").replace("\n  test-choice:\n", "")  # nothing waits for it


def test_a_run_writes_down_what_failed(tmp_path):
    """tests/conftest.py's record, which the report compares with."""
    out = tmp_path / "part-1.json"
    env_test = "tests/test_file_names.py"
    res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--part-record", str(out),
                          "--basetemp", str(tmp_path / "in"), env_test], cwd=ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["failed"] == [] and list(got["seconds"]) == [env_test]
