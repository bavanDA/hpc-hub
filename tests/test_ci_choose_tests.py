"""Which tests a change needs (.github/ci/choose_tests.py): through every way one file loads another, and all of them
whenever that can't be known."""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "ci"))
import choose_tests as ct  # noqa: E402

# features that know nothing of each other, and tests for each, so that no change reaches most of them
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
    "hpc_hub/f/__init__.py": "",
    "hpc_hub/f/__main__.py": "from . import started\n",
    "hpc_hub/f/started.py": "",
    "hpc_hub/g/__init__.py": "",
    "hpc_hub/g/send.py": "from pathlib import Path\nHERE = Path(__file__).parent\n"
                         "def source(name):\n    return (HERE / f'{name}.py').read_text()\n",
    "hpc_hub/g/sent.py": "",
    "hpc_hub/i/__init__.py": "",
    "hpc_hub/i/suffix.py": "from pathlib import Path\nHERE = Path(__file__).parent\n"
                           "def by_suffix(n):\n    return HERE / Path(n).with_suffix('.py')\n",
    "hpc_hub/i/sent.py": "",
    "hpc_hub/j/__init__.py": "",
    "hpc_hub/j/whole.py": "from pathlib import Path\nHERE = Path(__file__).parent\n"
                          "def whole(n):\n    return (HERE / n).with_suffix('.py').read_text()\n",
    "hpc_hub/j/sent.py": "",
    "hpc_hub/k/__init__.py": "",
    "hpc_hub/k/later.py": "from pathlib import Path\nHERE = Path(__file__).parent\n"
                          "def made_first(n):\n    f = f'{n}.py'\n    return HERE / f\n"
                          "def other(f):\n    return HERE / f\n",
    "hpc_hub/k/sent.py": "",
    "hpc_hub/h/__init__.py": "",
    "hpc_hub/h/lab.py": "",
    "hpc_hub/h/server.py": "",
    "hpc_hub/nobody.py": "",
    "tests/__init__.py": "",
    "tests/conftest.py": "import pytest\nfrom hpc_hub.a import low\nfrom hpc_hub.h import server as made\n"
                         "def start():\n    return made\n@pytest.fixture\ndef server():\n    return start()\n"
                         "@pytest.fixture(autouse=True)\ndef _always():\n    low.X = 2\n"
                         "@pytest.fixture(name='api')\ndef _api():\n    from hpc_hub import l\n    l.load_more()\n",
    "hpc_hub/l/__init__.py": "import importlib\ndef load_more():\n"
                             "    for n in ('mo' + 're',):\n        importlib.import_module(__name__ + '.' + n)\n",
    "hpc_hub/l/more.py": "",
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
    "tests/f/test_run.py": "import sys\nARGS = [sys.executable, '-m', 'hpc_hub.f']\n",
    "tests/f/test_shell.py": "LINE = 'exec python3 -m hpc_hub.f --now'\n",
    "tests/f/test_says.py": "\"\"\"What python -m hpc_hub.f does.\"\"\"\n",
    "tests/g/test_sent.py": "from hpc_hub.g import send\nsend.source('se' + 'nt')\n",
    "tests/g/test_other.py": "from hpc_hub.g import send\n",
    "tests/i/test_suffix.py": "from hpc_hub.i import suffix\nsuffix.by_suffix('sent')\n",
    "tests/i/test_whole.py": "from hpc_hub.j import whole\nwhole.whole('sent')\n",
    "tests/i/test_later.py": "from hpc_hub.k import later\nlater.made_first('sent')\n",
    "tests/i/test_apart.py": "from hpc_hub.k import later\nlater.other('x')\n",
    "tests/i/test_api.py": "def test(api):\n    pass\n",
    "tests/h/conftest.py": "from hpc_hub.h import lab\n",
    "tests/h/test_lab.py": "",
    "tests/h/deep/test_deep.py": "",
    "tests/e/test_asks.py": "def test(server):\n    pass\n",
    "tests/e/test_marks.py": "import pytest\npytestmark = pytest.mark.usefixtures('server')\n",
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
    ("hpc_hub/f/started.py", {"f/test_run.py", "f/test_shell.py"}),  # python -m runs __main__.py
    ("hpc_hub/g/sent.py", {"g/test_sent.py"}),  # read by a file name made up as it runs, for who calls source
    ("hpc_hub/i/sent.py", {"i/test_suffix.py"}),
    ("hpc_hub/j/sent.py", {"i/test_whole.py"}),
    ("hpc_hub/k/sent.py", {"i/test_later.py"}),  # the name is made first and used later
    ("hpc_hub/l/more.py", {"i/test_api.py"}),  # a fixture with a name of its own calls what loads it
    ("hpc_hub/h/lab.py", {"h/test_lab.py", "h/deep/test_deep.py"}),  # by the conftest.py above them
    ("hpc_hub/h/server.py", {"e/test_asks.py", "e/test_marks.py"}),  # by a fixture they ask for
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
    ("D", "app/src/App.tsx"), ("M", "README.md"), ("D", "hpc_hub/a/low.py"), ("T", "hpc_hub/a/low.py"),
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


GOOD = {"part": 1, "all": ["tests/a.py::test"], "ran": [], "seconds": {}, "failed": [], "exit": 0}


def all_parts(**others) -> dict[str, dict]:
    """Every part's record, all passed, but for what is given of some (python_part_1)."""
    out = {}
    for p in ct.PARTS:
        n = int(p[-1])
        out[p] = {**GOOD, "part": n, "ran": GOOD["all"] if n == 1 else [], **others.pop(p.replace("-", "_"), {})}
    assert not others
    return out


def said(records, why="", chosen=("tests/a.py",), tried=None, attempt="1"):
    return ct.report(set(chosen), why, 2, records, tried or {}, attempt)


NOTHING = "**Nothing to learn from this run: "


def test_the_report_names_the_failed_tests_that_were_not_chosen():
    records = all_parts(
        python_part_1={"seconds": {"tests/a.py": 1, "tests/b.py": 2}, "failed": ["tests/b.py::test_x[1]"], "exit": 1},
        python_macos_part_2={"seconds": {"tests/a.py": 1}, "failed": ["tests/a.py::test_y"], "exit": 1})
    text = said(records)
    assert "1 of 2 test files" in text and "50% of the test time" in text and "Attempt 1 of this run" in text
    assert "**This run counts for the trial: " in text and "Nothing to learn" not in text
    assert "in all attempts: 2. **Not chosen, so missed: 1.**" in text
    assert "to check by hand: it may fail for another reason" in text and "\n- `tests/b.py::test_x[1]`\n" in text


def test_a_run_that_could_not_miss_a_test_teaches_nothing():
    failed = all_parts(python_part_1={"failed": ["tests/b.py::test"], "exit": 1})
    text = said(failed, why="it is shared")
    assert f"{NOTHING}all tests were chosen, so none could be missed.**" in text and "missed: 0" in text
    assert f"{NOTHING}no test is known to have failed, so nothing was compared.**" in said(all_parts())
    assert "chosen, so none could be missed; no test is known" in said(all_parts(), why="it is shared")
    for text in (said(failed, why="it is shared"), said(all_parts())):
        assert "counts for the trial" not in text and "by hand" not in text


def test_a_failure_is_kept_when_the_part_is_run_again():
    bad = {**GOOD, "failed": ["tests/b.py::test"], "exit": 1}
    tried = {(1, "python-part-1"): bad, (2, "python-part-1"): {**bad, "failed": ["tests/b.py::test", "tests/a.py::u"]}}
    text = said(all_parts(), tried=tried, attempt="3")
    assert "Attempt 3 of this run" in text and "counts for the trial" in text
    assert "in all attempts: 2. **Not chosen, so missed: 1.**" in text and "- `tests/b.py::test` (attempt 1, 2)" in text


def test_an_earlier_attempt_that_stopped_early_leaves_open_what_failed():
    records = all_parts(python_part_2={"failed": ["tests/a.py::u"], "exit": 1})
    stopped = {**GOOD, "exit": 3}
    text = said(records, tried={(1, "python-part-1"): stopped}, attempt="2")
    assert f"{NOTHING}1 of the parts" in text and "python-part-1 in attempt 1 ended with exit status 3" in text
    assert "Look at the earlier attempts too" in text and "earlier attempts" not in said(records)
    # the last attempt's own record is there twice, and is named once
    records["python-part-1"] = stopped
    assert said(records, tried={(1, "python-part-1"): stopped}).count("exit status 3") == 1


def test_a_test_file_that_can_not_be_imported_is_a_missed_one():
    text = said(all_parts(python_part_1={"failed": ["tests/b.py"], "exit": 1}))
    assert "missed: 1.**" in text and "\n- `tests/b.py`\n" in text


@pytest.mark.parametrize("record, why", [
    (None, "python-part-1 left no record"),
    ({"exit": 3}, "exit status 3 and names no failed test"),
    ({"exit": 1}, "exit status 1 and names no failed test"),
    ({"failed": ["tests/a.py"], "exit": 2}, "exit status 2 and names not all that failed"),
    ({"failed": ["gw1"], "exit": 1}, "names gw1 as failed, which is no test"),
    ({"ran": []}, "python-part: the parts did not run each test once: ran 0 times, not 1: tests/a.py::test")])
def test_a_run_whose_failures_are_not_all_known_teaches_nothing(record, why):
    records = all_parts(python_part_1=record or {}, python_part_2={"failed": ["tests/a.py::u"], "exit": 1})
    if record is None:
        del records["python-part-1"]
    text = said(records)
    assert f"{NOTHING}1 of the parts" in text and why in text and "missed: 0" in text


def test_a_run_without_any_record_teaches_nothing():
    n = len(ct.PARTS)
    assert f"{NOTHING}{n} of the parts" in said({})


def test_a_damaged_record_is_a_missing_one(tmp_path):
    texts = [json.dumps(GOOD), '{"exit"', "[]", json.dumps({"exit": 0}),
             *(json.dumps({**GOOD, k: v}) for k, v in (
                 ("seconds", [1]), ("seconds", {"tests/a.py": "1"}), ("failed", None), ("failed", [1]), ("exit", "0"),
                 ("ran", {}), ("all", "tests")))]
    for n, text in enumerate(texts):
        (tmp_path / f"python-part-{n}").mkdir()
        (tmp_path / f"python-part-{n}" / f"part-{n}.json").write_text(text)
    (tmp_path / "tried-12-python-macos-part-3").mkdir()
    (tmp_path / "tried-12-python-macos-part-3" / "part-3.json").write_text(json.dumps(GOOD))
    assert ct.read_records(tmp_path) == ({"python-part-0": GOOD}, {(12, "python-macos-part-3"): GOOD})


def test_a_name_can_not_write_into_the_report(tree):
    name = "x`\n::warning::hello\n# big\u202e" + "y" * 900
    _, why = ct.choose(tree, list(TREE), [("M", name)])
    failed = {"failed": [f"tests/{name}"], "exit": 1}
    for text in (why, said(all_parts(python_part_1=failed), chosen=[name]),
                 said(all_parts(python_part_1={**failed, "failed": [name]}))):
        assert "warning" in text and name not in text
        assert not re.search(r"^(::|# )", text, re.M) and "x`" not in text and "\u202e" not in text
        assert max(map(len, text.splitlines())) < 400


# source_scan: these read git's list of the files, which the mutation job's copy of the tree doesn't have
@pytest.mark.source_scan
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
    sent = {f"hpc_hub/backup/{n}.py" for n in ("classify", "summarize", "context", "listfilter")}
    assert sent <= graph.uses["hpc_hub/backup/scan.py"]
    assert all({"tests/backup/test_flow.py", "tests/api/test_backup.py"} <= graph.reached_by([f]) for f in sent)
    assert graph.uses["tests/vpnlab/test_lab.py"] >= {"tests/vpnlab/conftest.py"}
    assert "tests/fake_sshd.py" in graph.uses["tests/core/test_ssh_async.py"]
    # a new one: look whether the graph sees what it loads, and name it here
    assert {f for f in graph.files if f.startswith("hpc_hub/") and re.search(
        r"(?<!`)\b(?:import_module|iter_modules|walk_packages|spec_from_file_location)\(",
        (ROOT / f).read_text(encoding="utf-8"))} == {
            "hpc_hub/api/methods/__init__.py", "hpc_hub/api/methods/latex/__init__.py", "hpc_hub/connect/sso.py",
            "hpc_hub/core/fixload.py", "hpc_hub/multirun/handlers.py"}


def parsed():
    """The app's files and the tests' helpers. Tests that know their own folder always run."""
    for f in ct.tracked(ROOT):
        if f.startswith(("hpc_hub/", "tests/")) and f.endswith(".py"):
            yield f, ast.parse((ROOT / f).read_text(encoding="utf-8"))


READS = {
    ("hpc_hub/agents/permissions.py", "FILES / name"),  # who calls it says the whole name, a text the graph follows
    ("hpc_hub/backup/scan.py", "HERE / f'{n}.py'"),  # counts as any module of the folder
    ("hpc_hub/compute/job_size.py", "SIZING / name"),  # the names in SOURCES
    ("hpc_hub/multirun/run_files.py", "BIN / name"),  # shell scripts: a change there runs all tests
    ("tests/vpnlab/conftest.py", "ROOT / 'app' / 'vpn-helper' / 'target' / kind"),  # a built program
}


@pytest.mark.source_scan
def test_files_read_by_a_name_made_as_the_app_runs():
    """A path below the file's own folder whose last part is no fixed text: what it can read has to be in the graph."""
    found = set()
    for f, tree in parsed():
        if ct.is_test(f):
            continue
        own = {"__file__"}  # and the names made from it
        for node in tree.body:
            if isinstance(node, ast.Assign) and own & {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}:
                own |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        for node in ast.walk(tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                parts = [node.right]
            elif isinstance(node, ast.Call) and (getattr(node.func, "attr", "") or getattr(node.func, "id", "")
                                                 ) in ct.PATHS:
                parts = node.args
            else:
                continue
            at = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} & own
            if at and any(isinstance(p, ast.Name) and p.id not in own or ct.made_up(p) for p in parts):
                found.add((f, ast.unparse(node)))
    # a new one: look whether the graph sees what it reads, and name it here
    assert found == READS
    graph = ct.Graph(ROOT, ct.tracked(ROOT))
    for folder in ("agents/guard_files", "compute/sizing"):
        shipped = {f for f in graph.files if re.fullmatch(rf"hpc_hub/{folder}/(?!__init__)\w+(\.py)?", f)}
        users = {u for f, used in graph.uses.items() if f.startswith("hpc_hub/") for u in used}
        assert shipped and shipped <= users


@pytest.mark.source_scan
def test_modules_started_with_python_m():
    """[sys.executable, "-m", ...]: the graph has the module, or its package's __main__.py. A name that is no fixed text
    is listed here, once it is clear that the graph has it by another way."""
    graph, unclear, started = ct.Graph(ROOT, ct.tracked(ROOT)), set(), set()
    for f, tree in parsed():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.List, ast.Tuple)):
                continue
            texts = [n.value if isinstance(n, ast.Constant) else None for n in node.elts]
            if "-m" not in texts[:-1] or "python" not in ast.unparse(node.elts[0]) + "python" * any(
                    "executable" in ast.unparse(n) for n in node.elts[:texts.index("-m")]):
                continue
            name = texts[texts.index("-m") + 1]
            if name is None:
                unclear.add((f, ast.unparse(node.elts[texts.index("-m") + 1])))
            elif name.startswith("hpc_hub"):
                started.add(f)
                file = graph.modules.get(f"{name}.__main__") or graph.modules[name]
                assert file in graph.uses[f], (f, name)
    assert "tests/api/test_hub.py" in started
    assert unclear == {("hpc_hub/core/ssh_keeper.py", "CHILD")}
    from hpc_hub.core import ssh_keeper
    assert graph.modules[ssh_keeper.CHILD] in graph.uses["hpc_hub/core/ssh_keeper.py"] | {"hpc_hub/core/ssh_keeper.py"}


def test_the_workflow_only_reports():
    test = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = re.search(r"\n  test-choice:\n(.*?)(?=\n  [\w-]+:\n|\Z)", test, re.S)[1]
    assert "github.event_name == 'pull_request'" in job and "HEAD^1 HEAD" in job and "fetch-depth: 2" in job
    assert "\n    continue-on-error: true" in job and job.count("\n        continue-on-error: true") == 2
    assert "pattern: '{python*-part-*,tried-*}'" in job and "steps.records.outcome == 'failure'" in job
    parts = set(re.findall(r"\n  (python(?:-\w+)?-part):\n", test))
    assert len(parts) == 4 and set(re.search(r"needs: \[(.+)\]", job)[1].split(", ")) == parts
    assert "test-choice" not in test.replace(job, "").replace("\n  test-choice:\n", "")  # nothing waits for it


def test_every_part_sends_its_record_also_when_a_test_failed():
    test = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    names = []
    for job, text in re.findall(r"\n  (python(?:-\w+)?-part):\n(.*?)(?=\n  [\w-]+:\n)", test, re.S):
        numbers = re.search(r"\n +part: \[([\d, ]+)\]\n", text)[1].split(", ")
        names += [f"{job}-{n}" for n in numbers]
        assert re.search(r"actions/upload-artifact@\S+ # \S+\n        if: \$\{\{ !cancelled\(\) \}\}", text), job
        # and once more under a name of its own when it failed, which a part that is run again leaves alone
        kept = text[text.index("if: ${{ failure() }}"):]
        assert f"name: tried-${{{{ github.run_attempt }}}}-{job}-${{{{ matrix.part }}}}\n" in kept
        assert "overwrite" not in kept
        paths = re.findall(r"\n          path: (\S.*part-\S+ .*)\n", text)
        assert len(paths) == 2 and len(set(paths)) == 1
    assert sorted(names) == sorted(ct.PARTS)


def test_a_run_writes_down_what_failed(tmp_path):
    """tests/conftest.py's record, which the report compares with."""
    out = tmp_path / "part-1.json"
    env_test = "tests/test_file_names.py"
    res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--part-record", str(out),
                          "--basetemp", str(tmp_path / "in"), env_test], cwd=ROOT, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["failed"] == [] and got["exit"] == 0 and list(got["seconds"]) == [env_test]


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["alone", "two workers"])
@pytest.mark.parametrize("bad, name, code", [
    ("def test_it():\n    assert 1 == 2\n", "tests/test_bad.py::test_it", 1),
    ("import pytest\n@pytest.fixture\ndef f():\n    1 / 0\ndef test_it(f):\n    pass\n", "tests/test_bad.py::test_it",
     1),
    ("from hpc_hub import no_such_name\n", "tests/test_bad.py", 2)], ids=["fails", "set-up fails", "no import"])
def test_a_run_writes_down_a_failure(tmp_path, workers, bad, name, code):
    """The same conftest.py, in a small project with one bad file. A file that can't be imported stops pytest before
    the other tests, but not with workers."""
    (tmp_path / "tests").mkdir()
    for f in ("__init__.py", "conftest.py", "parts.py", "helpers.py"):
        shutil.copy(ROOT / "tests" / f, tmp_path / "tests" / f)
    (tmp_path / "tests" / "test_bad.py").write_text(bad)
    (tmp_path / "tests" / "test_good.py").write_text("def test_it():\n    pass\n")
    out = tmp_path / "part-1.json"
    res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *workers, "--part-record",
                          str(out), "--basetemp", str(tmp_path / "in"), "tests"], cwd=tmp_path, capture_output=True,
                         text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert out.is_file(), res.stdout + res.stderr
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["failed"] == [name] and res.returncode == got["exit"] == (1 if workers else code), res.stdout
    assert ("tests/test_good.py::test_it" in got["ran"]) == (got["exit"] == 1)


def test_workers_that_find_other_tests_leave_the_failures_open(tmp_path):
    """pytest-xdist then runs none, and names a worker as failed."""
    (tmp_path / "tests").mkdir()
    for f in ("__init__.py", "conftest.py", "parts.py", "helpers.py"):
        shutil.copy(ROOT / "tests" / f, tmp_path / "tests" / f)
    (tmp_path / "tests" / "test_odd.py").write_text(
        "import os\nimport pytest\n@pytest.mark.parametrize('n', [os.getpid()])\ndef test_it(n):\n    pass\n")
    out = tmp_path / "part-1.json"
    res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "2", "--part-record",
                          str(out), "--basetemp", str(tmp_path / "in"), "tests"], cwd=tmp_path, capture_output=True,
                         text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    got = json.loads(out.read_text(encoding="utf-8"))
    assert res.returncode == got["exit"] != 0 and got["ran"] == [], res.stdout
    text = said(all_parts(python_part_1=got))
    assert NOTHING in text and "python-part-1" in text and "missed: 0" in text


def test_a_change_of_the_screens_needs_the_tests_that_look_at_the_files(tree):
    mine = ct.Graph(tree, TREE).always()
    got, why = ct.choose(tree, list(TREE), [("M", "app/src/App.tsx"), ("A", "docs/new.md")])
    assert got == mine and not why
    got, why = ct.choose(tree, list(TREE), [("M", "app/src/App.tsx"), ("M", "hpc_hub/a/mid.py")])
    assert got == mine | {"tests/a/test_top.py"} and not why


def test_a_list_of_the_chosen_files_for_dev(tmp_path, capsys, monkeypatch):
    """Nothing when all tests run: pytest then takes them all."""
    monkeypatch.setattr(ct, "changes", lambda *a: [("M", "tests/test_parts.py")])
    assert ct.main(["--list", "a", "b"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "tests/test_parts.py" in lines and all(map(ct.is_test, lines)) and len(lines) < 200
    monkeypatch.setattr(ct, "changes", lambda *a: [("M", "hpc_hub/locales/en.json")])
    assert ct.main(["--list", "a", "b"]) == 0 and capsys.readouterr().out == ""


def test_dev_runs_the_chosen_tests_and_main_every_one():
    flows = ROOT / ".github" / "workflows"
    test, dev = ((flows / f).read_text(encoding="utf-8") for f in ("test.yml", "dev.yml"))
    assert "  pull_request:" in test and "    branches: [main]\n  workflow_dispatch:" in test
    assert "paths-ignore" not in test[test.index("  pull_request:"):test.index("  workflow_dispatch:")]
    assert test.count("choose_tests.py --list HEAD^1 HEAD") == 1 and "        default: false\n" in test
    assert "    branches: [dev]\n" in dev and "      quick: true\n" in dev
    # its checks have names of their own: one that is skipped there never stands for one that main requires
    assert re.findall(r"\n  ([\w-]+):\n", dev[dev.index("\njobs:"):]) == ["quick", "dev-tests"]
    assert "if: ${{ always() }}" in dev and "write" not in dev and "schedule" not in dev
    assert "--ref dev" in (flows / "nightly.yml").read_text(encoding="utf-8")


def test_a_test_with_an_odd_name_makes_all_tests_run(tree):
    """--list has one name a line, and pytest takes a line as an argument."""
    got, why = ct.choose(tree, [*TREE, "tests/a\n-k=none/test_x.py"], [("M", "hpc_hub/a/mid.py")])
    assert "no name for a list" in why and {"tests/a/test_top.py"} < got
