"""Which backend tests a change needs, by the imports: python .github/ci/choose_tests.py HEAD^1 HEAD [RECORDS]

A test file is chosen when it imports a changed module, directly or through others. All tests are chosen when that
can't be known: the change touches anything but a module of hpc_hub or a test file (settings, locales, workflows,
locks, test helpers, data files, a deleted file), or it reaches more than MOST of the tests.

For now this only reports. All tests still run, and RECORDS, the folder with what the parts wrote down
(tests/parts.py), tells which tests failed: one that failed and was not chosen would have been missed. A run in which
a part left no record, or stopped early, does not count: a failure there is not known."""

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
PACKAGE = "hpc_hub"
MOST = 0.5  # of the test files: a change that reaches more is one of shared code, and all run
COMMON = "tests/conftest.py"
DYNAMIC = {"import_module", "iter_modules", "walk_packages", "__import__"}
PATHS = {"Path", "PurePath", "joinpath", "with_name", "join", "open", "glob", "rglob"}  # calls that take a file's name
PARTS = [re.sub(r" \((\d+)\)$", r"-\1", job) for job, _ in JOBS if "-part (" in job]  # the records there should be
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


def made_up(node: ast.AST) -> bool:
    """A module's file name that is put together as it runs: f"{name}.py", name + ".py", "*.py"."""
    if isinstance(node, ast.JoinedStr):
        last = node.values[-1] if node.values else None
        return isinstance(last, ast.Constant) and last.value.endswith(".py") and "/" not in last.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return any(isinstance(n, ast.Constant) and str(n.value).endswith(".py") for n in (node.left, node.right))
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
        names: dict[str, set[str]] = {}  # {file: the names in it}
        for f in self.files:
            tree = ast.parse((root / f).read_text(encoding="utf-8"), f)
            self.uses[f], names[f] = self._read(f, tree)
            if f == COMMON:
                fixtures = self._fixtures(tree)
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
            said = " ".join(ast.unparse(d) for d in getattr(node, "decorator_list", ()))
            if "fixture" in said and "autouse=True" not in said:
                seen, todo, out[name] = set(), [name], set()
                while todo:
                    if (n := todo.pop()) in beside and n not in seen:
                        seen.add(n)
                        used, names = self._read(COMMON, beside[n])
                        out[name] |= used
                        todo += names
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
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and near and made_up(node.right):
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
                        called in PATHS and near and any(map(made_up, node.args))):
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
        if not (file.endswith(".py") and (file.startswith(f"{PACKAGE}/") or is_test(file))):
            return everything, f"{shown(file)} is not a module or a test file"
    try:
        graph = Graph(root, files)
    except (SyntaxError, ValueError, OSError) as e:
        return everything, f"the imports could not be read: {shown(f'{type(e).__name__}: {e}')}"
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


def unknown(records: dict[str, dict]) -> list[str]:
    """The parts whose failed tests are not all known, and why."""
    out = []
    for part in PARTS:
        if part not in records:
            out.append(f"{part} left no record")
        # 0: all passed, 1: tests failed. Others: pytest stopped before the end, or never ran a test
        elif (code := records[part].get("exit")) != 0 and not (code == 1 and records[part].get("failed")):
            out.append(f"{part} ended with exit status {code} and names " + (
                "not all that failed" if records[part].get("failed") else "no failed test"))
    return out


def report(chosen: set[str], why: str, files: int, records: dict[str, dict]) -> str:
    """records: {the part, as python-part-1: what it wrote down}."""
    lines = ["### Tests this change needs", "", "This is only a report: all the tests ran.", ""]
    if why:
        lines.append(f"**All {files} test files**, because {why}.")
    else:
        lines.append(f"**{len(chosen)} of {files} test files**, by the imports of the changed files.")
    spent: dict[str, float] = {}
    for r in records.values():
        for f, s in r.get("seconds", {}).items():
            spent[f] = spent.get(f, 0) + s
    whole, needed = sum(spent.values()), sum(s for f, s in spent.items() if f in chosen)
    if whole:
        lines.append(f"They took {needed / whole:.0%} of the test time on all systems.")
    if gaps := unknown(records):
        lines += ["", f"**This run does not count: {len(PARTS) - len(gaps)} of {len(PARTS)} parts say all that failed "
                  "in them.**", *(f"- {shown(g)}" for g in gaps)]
    failed = sorted({t for r in records.values() for t in r.get("failed", [])})
    missed = [] if why else [t for t in failed if t.split("::")[0] not in chosen]
    if records:
        lines += ["", f"Failed tests{' that are known' if gaps else ''}: {len(failed)}. "
                  f"**Not chosen, so missed: {len(missed)}.**"]
        lines += [f"- {shown(t)}" for t in missed[:50]] + [f"- and {len(missed) - 50} more"] * (len(missed) > 50)
    if not why:
        lines += ["", "<details><summary>The chosen test files</summary>", "",
                  *(f"- {shown(f)}" for f in sorted(chosen)), "", "</details>"]
    return "\n".join([*lines, ""])


def read_records(folder: Path) -> dict[str, dict]:
    """One folder for each part, with its name. A record that can't be read is one that isn't there."""
    out = {}
    for f in sorted(folder.rglob("part-*.json")):
        try:
            got = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            print(f"{shown(f.parent.name)}: {shown(str(e))}")
            continue
        if isinstance(got, dict):
            out[f.parent.name] = got
    return out


def main(argv: list[str]) -> int:
    old, new, *folder = argv
    files = tracked(ROOT)
    chosen, why = choose(ROOT, files, [("M", "hpc_hub/backup/context.py")])  # on purpose, for one run
    text = report(chosen, why, sum(map(is_test, files)), read_records(Path(folder[0])) if folder else {})
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
