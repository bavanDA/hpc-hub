"""Which backend tests a change needs, by the imports: python .github/ci/choose_tests.py [--list] HEAD^1 HEAD [RECORDS]

A test file is chosen when it imports a changed module, directly or through others. All tests are chosen when that
can't be known: the change touches anything but a module of hpc_hub or a test file (settings, locales, workflows,
locks, test helpers, data files, a deleted file), or it reaches more than MOST of the tests. The screens and the
documents (APART) need only the tests that look at the project's files.

--list prints the chosen files, one a line, and nothing when all are: a pull request into dev runs only those (dev.yml).

Without it this only reports. All tests run, and RECORDS, the folder with what the parts wrote down
(tests/parts.py), tells which tests failed: one that failed and was not chosen would have been missed. The report says
itself whether the run counts for the trial: only one with a real choice, a failed test, and every part's record."""

import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from security_checks import JOBS

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests import parts  # noqa: E402

PACKAGE = "hpc_hub"
MOST = 0.5  # of the test files: a change that reaches more is one of shared code, and all run
COMMON = "tests/conftest.py"
APART = ("app/", "mobile/", "docs/", "wiki/")  # no module loads these: only tests that look at the project's files
DYNAMIC = {"import_module", "iter_modules", "walk_packages", "__import__"}
PATHS = {"Path", "PurePath", "joinpath", "with_name", "join", "open", "glob", "rglob"}  # calls that take a file's name
PARTS = [re.sub(r" \((\d+)\)$", r"-\1", job) for job, _ in JOBS if "-part (" in job]  # the records there should be
TRIED = re.compile(r"tried-(\d+)-(.+)")  # the record of a part that failed, kept when the part is run again
RUN = re.compile(rf"-m\s+({PACKAGE}(?:\.\w+)*)")  # python -m
NAME = re.compile(rf"\b{PACKAGE}(?:\.\w+)+")
FROM = re.compile(rf"\bfrom\s+({PACKAGE}(?:\.\w+)*)\s+import\s+\(?([\w\s,]+)")


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [f for f in out.decode("utf-8", "surrogateescape").split("\0") if f]


def is_test(file: str) -> bool:
    return file.startswith("tests/") and Path(file).name.startswith("test_") and file.endswith(".py")


def is_python(root: Path, file: str) -> bool:
    """A .py file, or a script that says so in its first line."""
    if file.endswith(".py"):
        return True
    if "." in Path(file).name or not (root / file).is_file():
        return False
    with open(root / file, "rb") as f:
        first = f.readline(200)
    return first.startswith(b"#!") and b"python" in first


def by_suffix(node: ast.AST) -> bool:
    """path.with_suffix(".py")"""
    return isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "with_suffix" and any(
        isinstance(a, ast.Constant) and a.value == ".py" for a in node.args)


def names_made_up(nodes: Iterable[ast.AST]) -> set[str]:
    """The names that such a file name is given to before it is used."""
    out = set()
    for node in nodes:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value:
            targets, value = [node.target], node.value
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            targets, value = [node.target], node.iter
        else:
            continue
        if any(map(made_up, ast.walk(value))):
            out |= {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return out


def made_up(node: ast.AST) -> bool:
    """A module's file name that is put together as it runs: f"{name}.py", name + ".py", "*.py"."""
    if isinstance(node, ast.JoinedStr):
        last = node.values[-1] if node.values else None
        return isinstance(last, ast.Constant) and last.value.endswith(".py") and "/" not in last.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return any(isinstance(n, ast.Constant) and str(n.value).endswith(".py") for n in (node.left, node.right))
    if by_suffix(node):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return isinstance(node.func.value, ast.Constant) and str(node.func.value.value).endswith("}.py")
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith("*.py")


def module_of(file: str) -> str:
    return file.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


class Graph:
    """uses: {file: the files it can load}, from the imports anywhere in it, also in a function, and from its texts:
    a module's name (a patch, a script given to another Python), a file's name (one loaded by its path). A name that
    is made up as it runs counts as every module it could be. In a function (load_all), for the files that name that
    function: only they can have called it. A test also uses the conftest.py of its folders, and what the fixtures of
    tests/conftest.py that it names use."""

    def __init__(self, root: Path, files: Iterable[str]):
        self.root = root
        self.files = [f for f in files if is_python(root, f) and (root / f).is_file()]
        self.modules = {module_of(f): f for f in self.files}
        self.by_name: dict[str, list[str]] = {}
        for f in self.files:
            if Path(f).name != "__init__.py":
                self.by_name.setdefault(Path(f).name, []).append(f)
        self.loaders: dict[str, set[str]] = {}  # {a function's name: what it may load}
        self.uses: dict[str, set[str]] = {}
        common = ast.Module([], [])
        names: dict[str, set[str]] = {}  # {file: the names in it}
        for f in self.files:
            tree = ast.parse((root / f).read_text(encoding="utf-8"), f)
            self.uses[f], names[f] = self._read(f, tree)
            if f == COMMON:
                common = tree
        fixtures = self._fixtures(common)  # once all loaders are known
        for f in self.files:
            for name in names[f] & self.loaders.keys():
                self.uses[f] |= self.loaders[name]
            if f.startswith("tests/") and f != COMMON:
                self.uses[f].update(*(fixtures[n] for n in names[f] & fixtures.keys()))
                self.uses[f] |= {c for above in Path(f).parents if (c := f"{above.as_posix()}/conftest.py") != COMMON
                                 and c in self.uses}
            self.uses[f].discard(f)

    def _named(self, name: str) -> set[str]:
        """The module, or the one that has the last words of name as its own, and the packages above it."""
        words, out = name.split("."), set()
        for n in range(1, len(words) + 1):
            if f := self.modules.get(".".join(words[:n])):
                out.add(f)
        return out

    def _below(self, package: str) -> set[str]:
        return {f for m, f in self.modules.items() if m == package or m.startswith(package + ".")}

    def _fixtures(self, tree: ast.Module) -> dict[str, set[str]]:
        """{a fixture of tests/conftest.py that a test has to ask for: what it can load}, also through the functions
        and values beside it."""
        beside: dict[str, ast.stmt] = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                beside[node.name] = node
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                beside.update(((a.asname or a.name).split(".")[0], ast.Module([type(node)(**{
                    **dict(ast.iter_fields(node)), "names": [a]})], [])) for a in node.names)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                beside.update((n.id, node) for t in targets for n in ast.walk(t) if isinstance(n, ast.Name))
        out = {}
        for name, node in beside.items():
            for d in getattr(node, "decorator_list", ()):
                options = {k.arg: getattr(k.value, "value", None) for k in getattr(d, "keywords", ())}
                if "fixture" not in ast.unparse(d) or options.get("autouse"):
                    continue
                loads, seen, todo = set(), set(), [name]
                while todo:
                    if (n := todo.pop()) in seen:
                        continue
                    seen.add(n)
                    loads |= self.loaders.get(n, set())
                    if n in beside:
                        used, names = self._read(COMMON, beside[n])
                        loads |= used
                        todo += names
                out[options.get("name") or name] = loads  # @pytest.fixture(name="api"): what the tests call it
        return out

    def _read(self, file: str, tree: ast.AST) -> tuple[set[str], set[str]]:
        """(the files that this code of file can load, the names in it)."""
        module = module_of(file)
        package = module if file.endswith("/__init__.py") else module.rpartition(".")[0]
        out: set[str] = set()
        inside: dict[ast.AST, str] = {}  # {a node: the outermost function it is in}
        for top in ast.walk(tree):
            if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) and top not in inside:
                inside.update((n, top.name) for n in ast.walk(top) if n is not top)
        names: set[str] = set()
        mine = package.split(".")[0] == PACKAGE
        near = mine and "__file__" in (self.root / file).read_text(encoding="utf-8")  # knows its own folder
        docs = {n.value for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # texts that nothing reads

        by_place: dict[str, list[ast.AST]] = {}  # {a function's name, "" for none: what is in it}
        for node in ast.walk(tree) if near else ():
            by_place.setdefault(inside.get(node, ""), []).append(node)
        built = {place: names_made_up(nodes) for place, nodes in by_place.items()}

        def loose(node: ast.AST) -> bool:
            known = built.get("", set()) | built.get(inside.get(node, ""), set())
            return any(made_up(n) or isinstance(n, ast.Name) and n.id in known for n in ast.walk(node))

        def anything_here(node: ast.AST) -> None:
            if node in inside:
                self.loaders.setdefault(inside[node], set()).update(self._below(package))
            else:
                out.update(self._below(package))

        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.alias):
                names.add(node.name)
            elif isinstance(node, ast.arg):  # a fixture
                names.add(node.arg)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and near and loose(node.right):
                anything_here(node)  # HERE / f"{name}.py"
            if isinstance(node, ast.Import):
                for a in node.names:
                    out |= self._named(a.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    above = package.split(".")[:len(package.split(".")) - node.level + 1]
                    base = ".".join([*above, *([base] if base else [])])
                for a in node.names:
                    out |= self._below(base) if a.name == "*" else self._named(f"{base}.{a.name}")
            elif isinstance(node, ast.Call):
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                literal = node.args and isinstance(node.args[0], ast.Constant)
                if called in DYNAMIC and not literal and mine or (
                        near and (by_suffix(node) or called in PATHS and any(map(loose, node.args)))):
                    anything_here(node)
            elif isinstance(node, ast.JoinedStr):  # f"hpc_hub.agents.{name}"
                for part in node.values:
                    if isinstance(part, ast.Constant) and (m := re.search(rf"\b({PACKAGE}(?:\.\w+)*)\.$", part.value)):
                        out |= self._below(m[1])
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                out |= self._in_text(node.value)
                if node.value.isidentifier():  # usefixtures("sshd")
                    names.add(node.value)
                if node not in docs:  # python -m hpc_hub.api runs its __main__.py
                    for name in {node.value, *RUN.findall(node.value)}:
                        out |= self._named(f"{name}.__main__") if f"{name}.__main__" in self.modules else set()
        return out - {file}, names

    def _in_text(self, text: str) -> set[str]:
        out: set[str] = set()
        for name in NAME.findall(text):
            out |= self._named(name)
        for base, names in FROM.findall(text):
            for name in re.findall(r"\w+", names):
                out |= self._named(f"{base}.{name}")
        if "\n" not in text:
            out.update(self.by_name.get(text.rsplit("/", 1)[-1], ()))
        return out

    def reached_by(self, changed: Iterable[str]) -> set[str]:
        """Every file that loads one of them, directly or through others, and they themselves. Not through
        tests/conftest.py, which each test has: an import or an autouse fixture that breaks there breaks the chosen
        tests too. The run then has hundreds of "missed" tests, and that is no hole in the choice. The other fixtures
        break only the tests that ask for them, so these have an edge of their own."""
        users: dict[str, set[str]] = {}
        for f, used in self.uses.items():
            for u in used:
                users.setdefault(u, set()).add(f)
        out, todo = set(), list(changed)
        while todo:
            if (f := todo.pop()) not in out:
                out.add(f)
                todo += [] if f == COMMON else users.get(f, ())
        return out

    def always(self) -> set[str]:
        """Tests that look at the files of the project, not only at what they import: which ones is not known."""
        return {f for f in self.files if is_test(f) and (
            f.count("/") == 1 or "__file__" in (self.root / f).read_text(encoding="utf-8"))}


def shown(text: str) -> str:
    """A name from the pull request, as code on the run's page: it can't end the code, start a line or be endless."""
    text = "".join(c if c.isprintable() and c != "`" else "?" for c in text)
    return f"`{text if len(text) <= 200 else text[:200] + '...'}`"


def choose(root: Path, files: list[str], changed: list[tuple[str, str]]) -> tuple[set[str], str]:
    """(the test files, "") or (all of them, why). changed: git's letter and the file, as --name-status gives them."""
    everything = {f for f in files if is_test(f)}
    if not changed:
        return everything, "no changed file was found"
    for how, file in changed:
        if how not in ("A", "M"):
            return everything, f"{shown(file)} was removed, or changed its kind"
        if file.startswith(APART):
            continue
        if not (file.endswith(".py") and (file.startswith(f"{PACKAGE}/") or is_test(file))):
            return everything, f"{shown(file)} is not a module or a test file"
    if odd := [f for f in everything if not f.isprintable()]:  # --list has one name a line
        return everything, f"{shown(odd[0])} is no name for a list"
    try:
        graph = Graph(root, files)
    except (SyntaxError, ValueError, OSError) as e:
        return everything, f"the imports could not be read: {shown(f'{type(e).__name__}: {e}')}"
    changed = [(how, f) for how, f in changed if not f.startswith(APART)]
    if missing := [f for _, f in changed if f not in graph.uses]:
        return everything, f"{shown(missing[0])} is not in the graph"
    reached = {f for f in graph.reached_by(f for _, f in changed) if is_test(f)}
    if len(reached) > MOST * len(everything):
        return everything, f"the change reaches {len(reached)} of {len(everything)} test files"
    return reached | graph.always(), ""


def changes(root: Path, old: str, new: str) -> list[tuple[str, str]]:
    out = subprocess.run(["git", "-C", str(root), "diff", "--name-status", "--no-renames", "-z", old, new, "--"],
                         capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape").split("\0")
    return [(how[:1], file) for how, file in zip(out[::2], out[1::2])]


def left_open(part: str, record: dict) -> str:
    """Why this record doesn't name all that failed, or ""."""
    code, failed = record["exit"], record["failed"]
    # 0: all passed, 1: tests failed. Others: pytest stopped before the end, or never ran a test
    if code != 0 and not (code == 1 and failed):
        return f"{part} ended with exit status {code} and names " + (
            "not all that failed" if failed else "no failed test")
    if other := [t for t in failed if not t.startswith("tests/")]:  # a worker, when they found other tests
        return f"{part} names {other[0]} as failed, which is no test"
    return ""


def unknown(records: dict[str, dict], tried: dict[tuple[int, str], dict]) -> list[str]:
    """The parts whose failed tests are not all known, in the last attempt and in those before, and why."""
    out = []
    systems: dict[str, list[str]] = {}
    for part in PARTS:
        systems.setdefault(part.rpartition("-")[0], []).append(part)
    for system, mine in systems.items():
        before = len(out)
        for part in mine:
            if part not in records:
                out.append(f"{part} left no record")
            elif why := left_open(part, records[part]):
                out.append(why)
        if len(out) == before and (wrong := parts.missed([records[p] for p in mine], len(mine))):
            out.append(f"{system}: the parts did not run each test once: {wrong[0]}")
    # a part's newest record is there under both names: said once
    return out + [why for (n, part), r in sorted(tried.items()) if r != records.get(part)
                  and (why := left_open(f"{part} in attempt {n}", r))]


def report(chosen: set[str], why: str, files: int, records: dict[str, dict], tried: dict[tuple[int, str], dict],
           attempt: str = "1") -> str:
    """records: {the part, as python-part-1: what it wrote down the last time}. tried: {(the attempt, the part): what
    it wrote down when it failed}, so that running it again hides nothing."""
    lines = ["### Tests this change needs", "", f"Attempt {attempt} of this run. This is only a report: all the tests "
             "ran.", ""]
    if why:
        lines.append(f"**All {files} test files**, because {why}.")
    else:
        lines.append(f"**{len(chosen)} of {files} test files**, by the imports of the changed files.")
    spent: dict[str, float] = {}
    for r in records.values():
        for f, s in r["seconds"].items():
            spent[f] = spent.get(f, 0) + s
    whole, needed = sum(spent.values()), sum(s for f, s in spent.items() if f in chosen)
    if whole:
        lines.append(f"They took {needed / whole:.0%} of the test time on all systems.")
    failed: dict[str, set[int]] = {}  # {a test: the attempts it is known to have failed in}
    for r in records.values():
        for t in r["failed"]:
            failed.setdefault(t, set())
    for (n, _), r in tried.items():
        for t in r["failed"]:
            failed.setdefault(t, set()).add(n)
    failed = {t: n for t, n in failed.items() if t.startswith("tests/")}
    gaps = unknown(records, tried)
    nothing = [*([f"{len(gaps)} of the parts or their checks leave open what failed"] if gaps else []),
               *(["all tests were chosen, so none could be missed"] if why else []),
               *(["no test is known to have failed, so nothing was compared"] if not failed else [])]
    lines += ["", f"**Nothing to learn from this run: {'; '.join(nothing)}.**" if nothing else
              "**This run counts for the trial: not all tests were chosen, and at least one failed.**"]
    lines += [f"- {shown(g)}" for g in gaps]
    if attempt != "1":
        lines += ["", "Look at the earlier attempts too: a part that left no record there is not named here."]
    missed = [] if why else sorted(t for t in failed if t.split("::")[0] not in chosen)
    lines += ["", f"Failed tests that are known, in all attempts: {len(failed)}. "
              f"**Not chosen, so missed: {len(missed)}.**"]
    if missed:
        lines += ["", "Each one is to check by hand: it may fail for another reason than this change.", ""]
    for t in missed[:50]:
        at = ", ".join(map(str, sorted(failed[t])))
        lines.append(f"- {shown(t)}" + (f" (attempt {at})" if at else ""))
    lines += [f"- and {len(missed) - 50} more"] * (len(missed) > 50)
    if not why:
        lines += ["", "<details><summary>The chosen test files</summary>", "",
                  *(f"- {shown(f)}" for f in sorted(chosen)), "", "</details>"]
    return "\n".join([*lines, ""])


def is_record(got) -> bool:
    """What tests/conftest.py writes, with the kinds of values it has there."""
    return (isinstance(got, dict) and all(isinstance(got.get(k), int) for k in ("part", "exit"))
            and all(isinstance(got.get(k), list) and all(isinstance(t, str) for t in got[k])
                    for k in ("all", "ran", "failed"))
            and isinstance(got.get("seconds"), dict)
            and all(isinstance(s, (int, float)) for s in got["seconds"].values()))


def read_records(folder: Path) -> tuple[dict[str, dict], dict[tuple[int, str], dict]]:
    """(the parts' newest records, those of the attempts that failed), from one folder for each. A record that can't
    be read, or has other kinds of values, is one that isn't there."""
    newest, tried = {}, {}
    for f in sorted(folder.rglob("part-*.json")):
        name = f.parent.name
        try:
            got = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            print(f"{shown(name)}: {shown(str(e))}")
            continue
        if not is_record(got):
            print(f"{shown(name)}: not what a part writes down")
        elif m := TRIED.fullmatch(name):
            tried[int(m[1]), m[2]] = got
        else:
            newest[name] = got
    return newest, tried


def main(argv: list[str]) -> int:
    only_list = argv[0] == "--list"
    old, new, *folder = argv[only_list:]
    files = tracked(ROOT)
    chosen, why = choose(ROOT, files, changes(ROOT, old, new))
    if only_list:
        print("".join(f"{f}\n" for f in sorted(chosen)) if not why else "", end="")
        print(f"{len(chosen)} test files: {why or 'by the imports of the changed files'}", file=sys.stderr)
        return 0
    records, tried = read_records(Path(folder[0])) if folder else ({}, {})
    text = report(chosen, why, sum(map(is_test, files)), records, tried, os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
