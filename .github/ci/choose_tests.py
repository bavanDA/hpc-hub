"""Which backend tests a change needs, by the imports: python .github/ci/choose_tests.py HEAD^1 HEAD [RECORDS]

A test file is chosen when it imports a changed module, directly or through others. All tests are chosen when that
can't be known: the change touches anything but a module of hpc_hub or a test file (settings, locales, workflows,
locks, test helpers, data files, a deleted file), or it reaches more than MOST of the tests.

For now this only reports. All tests still run, and RECORDS, the folder with what the parts wrote down
(tests/parts.py), tells which tests failed: one that failed and was not chosen would have been missed."""

import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "hpc_hub"
MOST = 0.5  # of the test files: a change that reaches more is one of shared code, and all run
DYNAMIC = {"import_module", "iter_modules", "walk_packages", "__import__"}
NAME = re.compile(rf"\b{PACKAGE}(?:\.\w+)+")
FROM = re.compile(rf"\bfrom\s+({PACKAGE}(?:\.\w+)*)\s+import\s+\(?([\w\s,]+)")


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [f for f in out.decode().split("\0") if f]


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


def module_of(file: str) -> str:
    return file.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


class Graph:
    """uses: {file: the files it can load}, from the imports anywhere in it, also in a function, and from its texts:
    a module's name (a patch, a script given to another Python), a file's name (one loaded by its path). A name that
    is made up as it runs counts as every module it could be. In a function (load_all), for the files that name that
    function: only they can have called it."""

    def __init__(self, root: Path, files: Iterable[str]):
        self.root = root
        self.files = [f for f in files if is_python(root, f) and (root / f).is_file()]
        self.modules = {module_of(f): f for f in self.files}
        self.by_name: dict[str, list[str]] = {}
        for f in self.files:
            if Path(f).name != "__init__.py":
                self.by_name.setdefault(Path(f).name, []).append(f)
        self.loaders: dict[str, set[str]] = {}  # {a function's name: what it may load}
        self.names: dict[str, set[str]] = {}  # {file: the names in it}
        self.uses = {f: self._uses(f) for f in self.files}
        for f, names in self.names.items():
            for name in names & self.loaders.keys():
                self.uses[f] |= self.loaders[name] - {f}

    def _named(self, name: str) -> set[str]:
        """The module, or the one that has the last words of name as its own, and the packages above it."""
        words, out = name.split("."), set()
        for n in range(1, len(words) + 1):
            if f := self.modules.get(".".join(words[:n])):
                out.add(f)
        return out

    def _below(self, package: str) -> set[str]:
        return {f for m, f in self.modules.items() if m == package or m.startswith(package + ".")}

    def _uses(self, file: str) -> set[str]:
        tree = ast.parse((self.root / file).read_text(encoding="utf-8"), file)
        module = module_of(file)
        package = module if file.endswith("/__init__.py") else module.rpartition(".")[0]
        out: set[str] = set()
        inside: dict[ast.AST, str] = {}  # {a node: the outermost function it is in}
        for top in ast.walk(tree):
            if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)) and top not in inside:
                inside.update((n, top.name) for n in ast.walk(top) if n is not top)
        names = self.names[file] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.alias):
                names.add(node.name)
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
                if called in DYNAMIC and not literal and package.split(".")[0] == PACKAGE:
                    if node in inside:
                        self.loaders.setdefault(inside[node], set()).update(self._below(package))
                    else:
                        out |= self._below(package)
            elif isinstance(node, ast.JoinedStr):  # f"hpc_hub.agents.{name}"
                for part in node.values:
                    if isinstance(part, ast.Constant) and (m := re.search(rf"\b({PACKAGE}(?:\.\w+)*)\.$", part.value)):
                        out |= self._below(m[1])
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                out |= self._in_text(node.value)
        return out - {file}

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
        tests/conftest.py, which each test has: what breaks there breaks the chosen tests too."""
        users: dict[str, set[str]] = {}
        for f, used in self.uses.items():
            for u in used:
                users.setdefault(u, set()).add(f)
        out, todo = set(), list(changed)
        while todo:
            if (f := todo.pop()) not in out:
                out.add(f)
                todo += [] if f == "tests/conftest.py" else users.get(f, ())
        return out

    def always(self) -> set[str]:
        """Tests that look at the files of the project, not only at what they import: which ones is not known."""
        return {f for f in self.files if is_test(f) and (
            f.count("/") == 1 or "__file__" in (self.root / f).read_text(encoding="utf-8"))}


def choose(root: Path, files: list[str], changed: list[tuple[str, str]]) -> tuple[set[str], str]:
    """(the test files, "") or (all of them, why). changed: git's letter and the file, as --name-status gives them."""
    everything = {f for f in files if is_test(f)}
    if not changed:
        return everything, "no changed file was found"
    for how, file in changed:
        if how not in ("A", "M"):
            return everything, f"`{file}` was removed, or changed its kind"
        if not (file.endswith(".py") and (file.startswith(f"{PACKAGE}/") or is_test(file))):
            return everything, f"`{file}` is not a module or a test file"
    try:
        graph = Graph(root, files)
    except (SyntaxError, ValueError, OSError) as e:
        return everything, f"the imports could not be read: {type(e).__name__}: {e}"
    if missing := [f for _, f in changed if f not in graph.uses]:
        return everything, f"`{missing[0]}` is not in the graph"
    reached = {f for f in graph.reached_by(f for _, f in changed) if is_test(f)}
    if len(reached) > MOST * len(everything):
        return everything, f"the change reaches {len(reached)} of {len(everything)} test files"
    return reached | graph.always(), ""


def changes(root: Path, old: str, new: str) -> list[tuple[str, str]]:
    out = subprocess.run(["git", "-C", str(root), "diff", "--name-status", "--no-renames", "-z", old, new, "--"],
                         capture_output=True, check=True).stdout.decode().split("\0")
    return [(how[:1], file) for how, file in zip(out[::2], out[1::2])]


def report(chosen: set[str], why: str, files: int, records: list[dict]) -> str:
    lines = ["### Tests this change needs", "", "This is only a report: all the tests ran.", ""]
    if why:
        lines.append(f"**All {files} test files**, because {why}.")
    else:
        lines.append(f"**{len(chosen)} of {files} test files**, by the imports of the changed files.")
    if records:
        spent = {}
        for r in records:
            for f, s in r.get("seconds", {}).items():
                spent[f] = spent.get(f, 0) + s
        whole, needed = sum(spent.values()), sum(s for f, s in spent.items() if f in chosen)
        if whole:
            lines.append(f"They took {needed / whole:.0%} of the test time on all systems.")
        failed = sorted({t for r in records for t in r.get("failed", [])})
        missed = [t for t in failed if t.split("::")[0] not in chosen]
        lines += ["", f"Failed tests: {len(failed)}. **Not chosen, so missed: {len(missed)}.**"]
        lines += [f"- `{t.replace('`', '')}`" for t in missed[:50]]
    else:
        lines += ["", "No record of a test run was found, so failed tests are not compared."]
    if not why:
        lines += ["", "<details><summary>The chosen test files</summary>", "",
                  *(f"- `{f}`" for f in sorted(chosen)), "", "</details>"]
    return "\n".join([*lines, ""])


def main(argv: list[str]) -> int:
    old, new, *folder = argv
    files = tracked(ROOT)
    chosen, why = choose(ROOT, files, changes(ROOT, old, new))
    records = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(Path(folder[0]).rglob("part-*.json"))
               ] if folder else []
    text = report(chosen, why, sum(map(is_test, files)), records)
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
