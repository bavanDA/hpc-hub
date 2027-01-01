"""The pull request's mutation run (.github/workflows/mutation.yml): which changed files each tool mutates, and the
summary of the planted bugs (mutants) no test noticed. Step 6 of the test plan: mutmut for Python, StrykerJS for
TypeScript, cargo-mutants --in-diff for Rust, on changed code only, reporting and never failing the pull request.

    python .github/ci/mutation.py targets BASE [SUMMARY]
                                                    lines for $GITHUB_OUTPUT: python (files), python_functions (the
                                                    changed ones, choose), python_about (a sentence on that choice),
                                                    python_tests, ts, ts_left (changed files over the limit, MOST)
                                                    and rust. The choice, file by file, is added to the file SUMMARY
    python .github/ci/mutation.py portion           the same lines for the weekly run: this week's whole files
    python .github/ci/mutation.py mutmut-config     setup.cfg for mutmut, from $FILES and $TESTS
    python .github/ci/mutation.py first MUTANTS SUMMARY
                                                    "ready=true" for $GITHUB_OUTPUT when mutmut's first run of the
                                                    tests worked and there are mutants of $FUNCTIONS to test, with
                                                    count and shards: how many parts they are split into, by the
                                                    time they should take, and the parts that have a mutant. Exits
                                                    1 when it failed. SUMMARY says each of these
    python .github/ci/mutation.py shard-globs       mutmut run's globs for the python job's shard, $SHARD (k/n), of
                                                    the functions in $FUNCTIONS (none given: of every function)
    python .github/ci/mutation.py shard-empty MUTANTS
                                                    exits 0 when mutmut made mutants of $FUNCTIONS, none $SHARD's:
                                                    the job then tests all of them, so it never passes on nothing
    python .github/ci/mutation.py ts-shard-empty REPORT LOG
                                                    the same for Stryker's mutants
    python .github/ci/mutation.py summary TOOL PATH [EXIT [MUTANTS | LOG]]
                                                    Markdown for $GITHUB_STEP_SUMMARY: mutmut's results, Stryker's
                                                    JSON report, or the folder of cargo-mutants' outputs; EXIT is
                                                    the file holding the tool's exit code (mutmut, Stryker);
                                                    MUTANTS is mutmut's mutants/ (with $FILES: how many it made);
                                                    LOG is Stryker's output (whether it found the files, and how
                                                    many mutants it made: with $SHARD, each must be in the report).
                                                    Exits 1 when the run tested no mutant, stopped part way, the
                                                    tool failed, or a status is unknown: a run that proves nothing
                                                    must not look like a clean one. Nothing to mutate passes.
                                                    $LEFT: how many changed files were over the limit, $ABOUT: what
                                                    was chosen (both said there). $SHARDS: the shards that were
                                                    started; a mutant of mutmut's that is in none of them fails it
    python .github/ci/mutation.py lock              .github/ci/mutation/locks/mutmut-linux.txt from requirements.in:
                                                    exact versions with their hashes (needs uv)

The tools are pinned with hashes: mutmut and pytest in .github/ci/mutation/locks/mutmut-linux.txt, Stryker in
.github/ci/mutation/package-lock.json (npm install --package-lock-only in that folder after a change).
"""

import ast
import difflib
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
MOST = 8  # TypeScript files: a mutant reruns the tests that reach it, so a big pull request would take hours
SHOWN = 40  # survivors listed in the summary; the rest are counted
# The weekly run goes through hpc_hub/ in this many weeks. DEAL goes into the hash that gives each file its week: of the
# 30000 numbers tried, this one shares the files out most evenly. The fullest week then has about 4800 mutants, 200 in
# the fullest of 25 jobs: less than an hour's work, also on the slowest modules (4 a minute).
PORTIONS, DEAL = 32, 17749
CRATES = ("app/src-tauri", "app/vpn-helper")
# mutmut copies these itself (source_paths and its default also_copy): copying them again would undo the mutants
OWN = ("hpc_hub/", "tests/")
NOT_CODE = re.compile(r"(\.test\.tsx?|\.d\.ts)$|/(demo|fixtures|testdata)/")
TOOLS = ROOT / ".github" / "ci" / "mutation"
LOCK = TOOLS / "locks" / "mutmut-linux.txt"
PYTHON = "3.12"  # the python job's python-version
PLATFORM = "x86_64-manylinux_2_35"  # ubuntu-24.04 has glibc 2.39; 2.35 as packaging/lock_deps.py


def input_hash(path: Path = TOOLS / "requirements.in") -> str:
    """sha256 of requirements.in with \n line ends, so a Windows checkout gives the same."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def lock() -> None:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is needed: https://docs.astral.sh/uv/getting-started/installation/")
    out = LOCK
    subprocess.run([uv, "pip", "compile", "--quiet", "--generate-hashes", "--only-binary", ":all:",
                    "--python-platform", PLATFORM, "--python-version", PYTHON, "--no-header",
                    str((TOOLS / "requirements.in").relative_to(ROOT)), "-o", str(out.relative_to(ROOT))],
                   cwd=ROOT, check=True)
    head = (f"# The mutation job's Python libraries, Python {PYTHON} on Linux, made by python .github/ci/mutation.py"
            f" lock\n# from requirements.in, sha256 {input_hash()}. Don't edit: change that file and run it.\n")
    out.write_text(head + out.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def changed(base: str, kinds: str = "AMR") -> dict[str, str]:
    """Files the pull request adds or changes (not deleted ones: KINDS is D for those), against the merge base with
    BASE, each with its name there ("" for a new file)."""
    out = _git("diff", "--name-status", "-z", "-M", f"--diff-filter={kinds}", f"{base}...HEAD").decode()
    fields, files = iter(out.split("\0")), {}
    for status in fields:
        if status:
            old = next(fields)
            files[next(fields) if status[0] == "R" else old] = "" if status[0] == "A" else old
    return dict(sorted(files.items()))


def python_files(paths: Iterable[str]) -> list[str]:
    return [p for p in paths if p.startswith("hpc_hub/") and p.endswith(".py") and not p.startswith("hpc_hub/vendor/")]


DOTTED = re.compile(r"hpc_hub(?:\.\w+)+")  # a module's name as monkeypatch.setattr("hpc_hub.core.x.f", ...) takes it


def _module(path: str) -> str:
    """hpc_hub/core/x.py as hpc_hub.core.x; a package's __init__.py as the package."""
    return ".".join(Path(path).with_suffix("").parts).removesuffix(".__init__")


def _parsed(path: Path) -> ast.Module:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), str(path))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):  # quiet: a file that isn't Python imports nothing
        return ast.Module(body=[], type_ignores=[])


def _imports(path: Path, module: str) -> set[str]:
    """The dotted names the file of MODULE imports: each module, and each name it takes from one as module.name
    (relative imports read from its own package), and strings that are such a name. Empty when it can't be read."""
    tree = _parsed(path)
    package = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = ".".join((package[:len(package) - node.level + 1] if node.level else [])
                            + ([node.module] if node.module else []))
            names.add(base)
            names.update(f"{base}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and DOTTED.fullmatch(node.value):
            names.add(node.value)
    return names


# the marks (tests/conftest.py) of the tests that mutmut's runs leave out, and what the summary says of them
UNFIT = {"source_scan": "read the backend's source files", "by_the_clock": "go by the clock"}


def unfit(tests: list[str], root: Path = ROOT) -> str:
    """How many of TESTS (files, or folders ending in /) mutmut's runs leave out, and why: only numbers. "" for none."""
    files = {f for t in tests for f in ((root / t).rglob("test_*.py") if t.endswith("/") else [root / t])}
    marks = Counter(m for f in files for node in ast.walk(_parsed(f))
                    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                    for m in UNFIT.keys() & {ast.unparse(d).removeprefix("pytest.mark.") for d in node.decorator_list})
    if not marks:
        return ""
    return ("Tests left out, so a bug that only they notice counts as not caught: "
            + ", ".join(f"{marks[m]} that {why}" for m, why in UNFIT.items() if marks[m]) + ".")


def _folder_tests(f: str, root: Path) -> str:
    """Each module's tests are in the folder of the same name under tests/ (CONTRIBUTING.md, Code layout); the RPC
    methods' are in tests/api. A module outside a feature folder gets the whole of tests/."""
    parts = Path(f).parts
    folder = Path("tests", parts[1]) if len(parts) > 2 else Path("tests")
    return f"{folder.as_posix()}/" if (root / folder).is_dir() else "tests/"


@functools.lru_cache(maxsize=4)
def _importers(root: Path) -> dict[str, frozenset[Path]]:
    """A module's name -> the files of hpc_hub/ and tests/ that import it (or a name in it), read once per tree."""
    by_name: dict[str, set[Path]] = {}
    for top in ("hpc_hub", "tests"):
        for p in sorted((root / top).rglob("*.py")) if (root / top).is_dir() else []:
            for n in _imports(p, _module(p.relative_to(root).as_posix())):
                parts = n.split(".")
                for i in range(1, len(parts) + 1):
                    by_name.setdefault(".".join(parts[:i]), set()).add(p)
    return {k: frozenset(v) for k, v in by_name.items()}


def _is_fixture(d: ast.expr) -> bool:
    d = d.func if isinstance(d, ast.Call) else d
    return (d.attr if isinstance(d, ast.Attribute) else getattr(d, "id", "")) == "fixture"


def _fixtures(conftest: Path) -> tuple[set[str], bool]:
    """The names of a conftest.py's fixtures that a test asks for, and whether it has one every test there gets
    (autouse)."""
    names, every = set(), False
    for node in _parsed(conftest).body:
        for d in getattr(node, "decorator_list", []):
            if _is_fixture(d):
                kw = {k.arg: getattr(k.value, "value", None) for k in d.keywords} if isinstance(d, ast.Call) else {}
                every = every or bool(kw.get("autouse"))
                if not kw.get("autouse"):
                    names.add(str(kw.get("name") or node.name))
    return names, every


@functools.lru_cache(maxsize=4)
def _words(root: Path) -> dict[Path, frozenset[str]]:
    """Each file of tests/ -> its functions' arguments and its strings: a fixture is asked for as either."""
    return {p: frozenset(n.arg if isinstance(n, ast.arg) else n.value for n in ast.walk(_parsed(p))
                         if isinstance(n, ast.arg) or (isinstance(n, ast.Constant) and isinstance(n.value, str)))
            for p in sorted((root / "tests").rglob("*.py"))}


def _through_conftest(conftest: Path, root: Path) -> set[Path]:
    """The files that reach a module through this conftest.py, which nothing imports: those below its folder that ask
    for one of its fixtures, or all of them when it has an autouse one. tests/conftest.py's autouse fixtures are left
    out: they run for the tests of the module's own folder too, which are always selected."""
    names, every = _fixtures(conftest)
    every = every and conftest.parent != root / "tests"
    return {p for p, words in _words(root).items()
            if p != conftest and conftest.parent in p.parents and (every or words & names)}


def python_tests(files: list[str], root: Path = ROOT) -> list[str]:
    """The tests that run against each module's mutants: its own folder of tests (_folder_tests), and every test file
    that reaches it through imports, by way of other modules of hpc_hub/ and helpers of tests/ (importing a module
    runs its package's __init__, so that counts too) or through a conftest.py's fixtures (_through_conftest). Never
    fewer than the folder alone; tests/ when that's its folder."""
    by_name = _importers(root)
    folders, found = set(), set()
    for f in files:
        folders.add(_folder_tests(f, root))
        seen, todo = {_module(f)}, [_module(f)]
        while todo:  # and whatever imports those, in hpc_hub/ or tests/
            m = todo.pop()
            fixtures = root.joinpath(*m.split(".")).with_suffix(".py") if m.endswith(".conftest") else None
            for p in by_name.get(m, frozenset()) | (_through_conftest(fixtures, root) if fixtures else set()):
                found |= {p.relative_to(root).as_posix()} if p.name.startswith("test_") else set()
                if (m := _module(p.relative_to(root).as_posix())) not in seen:
                    seen.add(m)
                    todo.append(m)
    if "tests/" in folders:
        return ["tests/"]
    return sorted(folders | {t for t in found if not any(t.startswith(d) for d in folders)})


def ts_files(paths: Iterable[str]) -> list[str]:
    return [p for p in paths if p.startswith("app/src/") and p.endswith((".ts", ".tsx")) and not NOT_CODE.search(p)]


def rust_crates(paths: Iterable[str]) -> list[str]:
    return [c for c in CRATES if any(p.startswith(f"{c}/src/") and p.endswith(".rs") for p in paths)]


def spaced(names: list[str], sep: str = " ") -> str:
    """The names as one value of $GITHUB_OUTPUT. One holding a separator, a space or a line break would be read as
    two files, or as another output: the job fails, naming it."""
    if bad := [n for n in names if re.search(r"[\s\x00-\x1f]", n) or sep in n]:
        raise SystemExit(f"A file name with a space, a line break or {sep!r} can't be handed to the jobs: {bad!r}")
    return sep.join(names)


class Code(NamedTuple):
    functions: dict[str, str]  # mutmut's name of each function it can plant a bug in -> its code, without comments
    left: dict[str, str]  # the functions it plants none in
    why: dict[str, str]  # and the reason for each of those
    rest: list[tuple[str, int, int]]  # what is in no function, statement by statement, and its first and last line


# What mutmut 3.10 leaves out by itself (mutation/file_mutation.py); tests/test_workflow_mutation.py asks mutmut too
SPECIAL = {"__getattribute__", "__setattr__", "__new__"}
ENUMS, ENUM_HOOKS = {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}, {"__init__", "_generate_next_value_"}
TYPING = {"typing", "typing_extensions"}
PRAGMA = re.compile(r"# pragma:.*no mutate")
PRAGMA_BLOCK = re.compile(r":\s*# pragma:.*no mutate[: ]*block\b")  # after a def or class line: all of it


def _protocols(tree: ast.Module) -> set[str]:
    """The names, as written in a class's bases, that are typing's Protocol in this module."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {f"{a.asname or a.name}.Protocol" for a in node.names if a.name in TYPING}
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module in TYPING:
            names |= {a.asname or "Protocol" for a in node.names if a.name in ("Protocol", "*")}
    return names


def read_code(source: bytes) -> Code:
    """A module as mutmut sees it: it plants bugs only in the functions at the top of a module and in the methods of
    the classes there. A function inside one belongs to it; one in an if block or an inner class is in the rest."""
    code, tree = Code({}, {}, {}, []), ast.parse(source)
    protocols, lines = _protocols(tree), source.decode("utf-8", "replace").splitlines()

    def left_out(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> str:
        return "pragma" if any(map(PRAGMA_BLOCK.search, lines[node.lineno - 1:node.body[0].lineno - 1])) else ""

    def take(node: ast.stmt, cls: str = "", why: str = "", hooks: Iterable[str] = ()) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            name = f"xǁ{cls}ǁ{node.name}" if cls else f"x_{node.name}"
            by = [getattr(d, "id", "") for d in node.decorator_list]
            why = why or ("special method" if node.name in SPECIAL else "Enum" if node.name in hooks else "") or (
                "" if by in ([], ["staticmethod"], ["classmethod"]) else "decorator") or left_out(node)
            into = code.left if why else code.functions
            into[name] = into.get(name, "") + ast.dump(node)  # a property's getter and setter have one name
            if why:
                code.why[name] = why
        elif isinstance(node, ast.ClassDef) and not cls:
            bases = [ast.unparse(b.value if isinstance(b, ast.Subscript) else b) for b in node.bases]
            why = "Protocol" if protocols & set(bases) else left_out(node)
            hooks = ENUM_HOOKS if ENUMS & {b.rpartition(".")[2] for b in bases} else ()
            body, node.body = node.body, []
            code.rest.append((ast.dump(node), node.lineno, node.lineno))  # its name, bases and decorators
            for child in body:
                take(child, node.name, why, hooks)
        else:
            code.rest.append((f"{cls}: {ast.dump(node)}", node.lineno, node.end_lineno or node.lineno))

    for node in tree.body:
        take(node)
    return code


class Choice(NamedTuple):
    total: int  # the functions in the file
    chosen: list[str]  # those to plant bugs in, by mutmut's name with the module
    left: list[tuple[str, str]]  # changed as well, but mutmut plants nothing in them, and why
    removed: list[str]  # the functions that are gone: nothing is left to plant a bug in
    outside: list[str]  # the lines changed outside every function ("3-9"): nothing is planted there either
    pragmas: list[str]  # the lines with a "no mutate" comment, which keeps mutmut away from code


def _outside(old: list[tuple[str, int, int]], now: list[tuple[str, int, int]]) -> list[str]:
    """The lines of NOW's code outside functions that are new, changed or in another order than in OLD."""
    spans, removed = [], False
    texts = [text for text, *_ in old]
    fewer = Counter(texts) - Counter(text for text, *_ in now)  # one of two equal statements can be gone
    for kind, a, b, c, d in difflib.SequenceMatcher(None, texts, [t for t, *_ in now], autojunk=False).get_opcodes():
        if kind == "equal":
            continue
        removed = removed or (b - a > d - c and any(t in fewer for t in texts[a:b]))
        for _, first, last in now[c:d]:
            if spans and first <= spans[-1][1] + 1:
                spans[-1][1] = last
            else:
                spans.append([first, last])
    return [str(a) if a == b else f"{a}-{b}" for a, b in spans] + ["removed lines"] * removed


def choose(path: str, source: bytes, before: bytes) -> Choice:
    """The functions of PATH whose code is not what it was BEFORE (b"": a new file). The code is compared, not the
    lines: a comment, or a function that only moved within the file, changes nothing, while a deleted line, a decorator
    or a new name does. What mutmut can't plant a bug in chooses nothing, and the summary names it."""
    try:
        now = read_code(source)
    except (SyntaxError, ValueError, RecursionError) as e:
        raise SystemExit(f"{path} can't be read as Python, so its functions can't be chosen: {e!r}") from None
    try:
        old = read_code(before)
    except (SyntaxError, ValueError, RecursionError):
        old = read_code(b"")
    names, module = now.functions | now.left, _module(path)
    # a function can be in both parts (typing's overload): each is compared with what the same part held
    chosen = [n for n, text in now.functions.items() if (old.functions.get(n) or old.left.get(n)) != text]
    left = [n for n, text in now.left.items() if (old.left.get(n) or old.functions.get(n)) != text]
    return Choice(len(names), [f"{module}.{n}" for n in chosen], [(f"{module}.{n}", now.why[n]) for n in left],
                  [f"{module}.{n}" for n in old.functions | old.left if n not in names],
                  _outside(old.rest, now.rest),
                  [str(i) for i, line in enumerate(source.decode("utf-8", "replace").splitlines(), 1)
                   if PRAGMA.search(line)])


def not_tested(choices: dict[str, Choice]) -> str:
    """What this change touches and mutmut can't test: only numbers, nothing of the pull request's text."""
    counts = {"changed functions mutmut plants no bug in (decorated ones and others)": sum(len(c.left) for c in
                                                                                         choices.values()),
              "removed functions": sum(len(c.removed) for c in choices.values()),
              "files changed outside functions (constants, imports, class bodies)": sum(bool(c.outside) for c in
                                                                                        choices.values()),
              "lines with a \"no mutate\" comment": sum(len(c.pragmas) for c in choices.values())}
    return ", ".join(f"{what}: {n}" for what, n in counts.items() if n)


def about(choices: dict[str, Choice]) -> str:
    """What was chosen, in one line for every job's summary: only numbers, as in not_tested."""
    text = (f"Chosen: {sum(len(c.chosen) for c in choices.values())} of the {sum(c.total for c in choices.values())} "
            f"functions in the changed Python files ({len(choices)}), those whose code this change touches.")
    if missed := not_tested(choices):
        text += f" Not tested by this check: {missed}. The summary of mutation-targets lists them."
    return text


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def chosen_summary(choices: dict[str, Choice], said: str = "") -> str:
    """The choice file by file, with the lines outside functions, as Markdown. The names are safe there: targets lets
    no other path through, and a function's name is a Python identifier."""
    text = f"### Python (mutmut): what is tested\n\n{said or about(choices)}\n\n"
    if not any(c.chosen for c in choices.values()):
        text += "Nothing to mutate: no function to plant a bug in changed, so no mutation-python job runs.\n\n"
    for path, c in choices.items():
        text += f"- `{path}`: {len(c.chosen)} of {c.total} functions chosen"
        text += f"; changed, but mutmut leaves out: {_some([f'`{n}` ({w})' for n, w in c.left])}" if c.left else ""
        text += f"; removed: {_some([f'`{n}`' for n in c.removed])}" if c.removed else ""
        text += f"; changed outside functions: {_some(c.outside)}" if c.outside else ""
        text += f"; \"no mutate\" comments: {_some(c.pragmas)}" if c.pragmas else ""
        text += "\n"
    return text


def targets(base: str) -> tuple[str, str, str]:
    """The lines for $GITHUB_OUTPUT, the summary of the choice of Python functions ("" with no Python change), and
    what in it can't be tested."""
    paths = changed(base)
    gone = python_files([*changed(base, "D"),
                         *(old for new, old in paths.items() if old != new and not python_files([new]))])  # moved away
    all_py, all_ts = sorted(python_files(paths) + gone), ts_files(paths)
    spaced(all_py)
    if bad := [p for p in all_py if not re.fullmatch(r"[\w./-]+", p)]:  # it goes into globs, setup.cfg and Markdown
        raise SystemExit(f"A Python file's name has an unusual character, so it can't be handed to the jobs: {bad!r}")
    start = _git("merge-base", base, "HEAD").decode().strip() if all_py else ""
    choices = {p: choose(p, b"" if p in gone else (ROOT / p).read_bytes(),
                         _git("show", f"{start}:{was}") if (was := paths.get(p, p)) else b"") for p in all_py}
    py, ts = [p for p, c in choices.items() if c.chosen], all_ts[:MOST]
    tests = python_tests(py) if py else []
    said = f"{about(choices)} {unfit(tests)}".strip() if choices else ""
    lines = {
        "python": spaced(py),
        "python_functions": spaced([n for c in choices.values() for n in c.chosen]),
        "python_about": said,
        "python_tests": spaced(tests),
        # Stryker's --mutate takes a comma-separated list, relative to app/
        "ts": spaced([p.removeprefix("app/") for p in ts], ","),
        "ts_left": str(len(all_ts) - len(ts)),
        "rust": " ".join(rust_crates(paths)),
    }
    text = chosen_summary(choices, said) if choices else ""
    return "".join(f"{k}={v}\n" for k, v in lines.items()), text, not_tested(choices)


def portion(files: list[str], week: int) -> list[str]:
    """The weekly run's files: each has its own week of every PORTIONS, by its name, so none is passed over when
    others come or go."""
    return [f for f in files
            if int(hashlib.sha256(f"{DEAL} {f}".encode()).hexdigest()[:16], 16) % PORTIONS == week % PORTIONS]


def weekly(now: float) -> str:
    week = int(now // (7 * 24 * 3600))
    files = portion(python_files(tracked()), week)
    said = f"Weekly run: every function of {len(files)} files, portion {week % PORTIONS + 1} of {PORTIONS} of hpc_hub/."
    tests = python_tests(files)
    said += f" mutmut plants no bug outside functions or in most decorated ones. {unfit(tests)}"
    # all of them by name, as each function's place among them is what makes the shards even (in_shard)
    every = [n for f in files for n in choose(f, (ROOT / f).read_bytes(), b"").chosen]
    return (f"python={spaced(files)}\npython_functions={spaced(every)}\npython_about={said.strip()}\n"
            f"python_tests={spaced(tests)}\n")


def tracked(root: Path = ROOT) -> list[str]:
    # ":/" and --full-name: the whole repository from its top, even from a copy inside it (mutmut's mutants/)
    out = subprocess.run(["git", "ls-files", "-z", "--full-name", "--", ":/"], cwd=root, capture_output=True, text=True,
                         check=True).stdout
    return [p for p in out.split("\0") if p]


def copied(paths: list[str]) -> list[str]:
    """What mutmut copies into mutants/ beside hpc_hub/ and tests/: every top-level file and folder the repository
    tracks. Tests read files all over the tree (the workflows, en.json's users, the mobile app's Rust), so a hand-kept
    list would fall behind."""
    tops = {p.split("/", 1)[0] + ("/" if "/" in p else "") for p in paths}
    return sorted(t for t in tops if t not in OWN and t != "mutants/")


def mutmut_config(files: list[str], tests: list[str], also: list[str] | None = None) -> str:
    """mutmut reads [mutmut] in setup.cfg (the repository has none); mutants/ holds its copy of the tree. Two
    marks (UNFIT) are left out. The tests marked source_scan read the source files, where mutmut's copy holds every
    mutant beside the code. Those marked by_the_clock fail when the computer is slow, as it is with four mutants at
    once, and a test that fails counts as one that caught the bug."""
    def block(name: str, items: list[str]) -> str:
        return f"{name}=\n" + "".join(f"    {i}\n" for i in items)
    return ("[mutmut]\nsource_paths=hpc_hub/\n" + block("only_mutate", files)
            + block("pytest_add_cli_args_test_selection", tests)
            + block("also_copy", copied(tracked()) if also is None else also)
            + block("pytest_add_cli_args", ["-q", "-p", "no:cacheprovider", "-m",
                                            " and ".join(f"not {m}" for m in UNFIT)])
            # mutmut's default (fork) runs the stats and clean runs in its own process and forks each mutant from
            # it, so a mutant run inherits what those left in memory (a module's "said once" set, a thread): a test
            # could fail, or a mutant be caught, for the run before it. forkserver forks every run, stats and clean
            # ones too, from a process that never ran a test. A mutant's process ignores SIGINT: a test that sends
            # itself one would fail there for that alone, and count as a catch (none of the tests does).
            + "process_isolation=forkserver\n"
            # how long a mutant may take: (its tests' own time + the constant, in seconds) * the multiplier. mutmut's
            # default is 15 times, so one that hung in a function with 5 minutes of tests held its job up for 80
            + f"timeout_multiplier={SLOWER}\ntimeout_constant={SPARE}\n")


# Each status a tool gives a mutant (mutmut 3.10's stats.py; Stryker's mutation-testing-report-schema): tested and
# caught, tested and not caught (suspicious: no clear answer, so not counted as caught), stopped before it was tested
# (the run ended part way), or left out by design (mutmut's pragma, Stryker's ignore, mutants that don't compile).
# A status not listed here fails the summary: a newer tool's word is never guessed to mean "caught".
MUTMUT = {"caught": {"killed", "timeout", "segfault", "caught by type check"},
          "missed": {"survived", "no tests", "suspicious"},
          "stopped": {"not checked", "check was interrupted by user"}, "left": {"skipped"}}
STRYKER = {"caught": {"Killed", "Timeout", "RuntimeError"}, "missed": {"Survived", "NoCoverage"},
           "stopped": {"Pending"}, "left": {"Ignored", "CompileError"}}
MUTMUT_LINE = re.compile(r"\s+(\S+): (.+)")  # `mutmut results` prints `    <mutant>: <status>`, nothing else


class Outcome(NamedTuple):
    found: list[str]  # the mutants no test caught
    total: int  # the mutants tested: each has an outcome
    stopped: int = 0  # never tested because the run stopped part way
    left: int = 0  # never tested by design
    unfinished: tuple[str, ...] = ()  # the crates whose run did not finish, and what the parser didn't know


def _count(kinds: dict[str, set[str]], items: list[tuple[str, str]]) -> Outcome:
    found, total, stopped, left, unknown = [], 0, 0, 0, []
    for name, status in items:
        if status in kinds["stopped"]:
            stopped += 1
        elif status in kinds["left"]:
            left += 1
        elif status in kinds["caught"] or status in kinds["missed"]:
            total += 1
            if status in kinds["missed"]:
                found.append(f"{name} ({status})")
        else:
            unknown.append(f"{name}: unknown status {status!r}, so the run can't be read")
    return Outcome(found, total, stopped, left, tuple(unknown[:5]))


def mutmut_items(text: str, part: tuple[int, int] | None = None,
                 chosen: dict[str, int] | None = None) -> list[tuple[str, str]]:
    """`mutmut results --all true`: every mutant, as `    name: status`; any other line is not understood, nor is a
    mutant without a number (no shard would count it). Only the shard's mutants count (the others are the other
    jobs', or in functions that were not CHOSEN)."""
    items = []
    for line in text.splitlines():
        if not line.strip():
            continue
        m = MUTMUT_LINE.fullmatch(line.rstrip())
        if m and not NUMBERED.search(m[1]):
            items.append((f"`{m[1]}`", "(no mutant number)"))
            continue
        if m and not in_shard(m[1], part, chosen):
            continue
        items.append((f"`{m[1]}`", m[2]) if m else (f"line {line.strip()[:80]!r}", "(not a mutant)"))
    return items


def mutmut_outcomes(text: str, part: tuple[int, int] | None = None, chosen: dict[str, int] | None = None) -> Outcome:
    return _count(MUTMUT, mutmut_items(text, part, chosen))


# The python job's mutants are split between some jobs by their number's last digits (x_f__mutmut_<n>), which mutmut
# run takes as globs, so that each finishes in its time. With chosen functions, each one's numbers start a shard further
# on than those of the function before it: most functions have few mutants, and all their numbers 1 in one shard would
# make that one long and the last ones short. So each shard has about as much to do as the others.
SHARDS = (1, 2, 5, 10, 20, 25)  # how many jobs there can be: these divide 100, so two digits say the shard

# How long a shard takes, from the times of the tests in mutmut's first run. As measured on 1354 mutants (2026-12-26):
# four at a time, each needs a few seconds to start and up to a third of its tests' time, as most are caught early.
SLOWER, SPARE = 4, 10  # the time limit of one mutant (mutmut_config): so many times its tests' own time, and seconds
START, PART, AT_ONCE = 5, 0.4, 4
LIMIT = 240  # minutes that mutmut has in each job (mutation.yml)
# and those a shard may be expected to take. Well below LIMIT: a bug that no test notices runs all of its function's
# tests, not a third, and some shards have many of those (one planned for 110 minutes had not ended after 130)
GOAL = 110
# A shard with this many mutants or more, all timed out, proves nothing: more likely its tests are too slow for the
# limit than that each bug is an endless loop. One or two can be real ones (a loop's own step), so those pass, and the
# summary says that they timed out.
ALL_HUNG = 3


SHARD = re.compile(r"(\d+)/(\d+)")
NUMBERED = re.compile(r"__mutmut_(\d+)$")


def ts_shard(said: str) -> tuple[int, int] | None:
    """$SHARD of the typescript job: any 0 <= k < n. None when not split."""
    m = SHARD.fullmatch(said)
    if said and (not m or int(m[1]) >= int(m[2])):
        raise ValueError(f"SHARD must be <k>/<n> with k < n, not {said!r}")
    return (int(m[1]), int(m[2])) if m else None


def shard(said: str) -> tuple[int, int] | None:
    """$SHARD, "<k>/<n>": this job's part of the mutants (0 <= k < n, n one of SHARDS). None when not split."""
    if not said:
        return None
    m = SHARD.fullmatch(said)
    if not m or int(m[2]) not in SHARDS or int(m[1]) >= int(m[2]):
        raise ValueError(f"SHARD must be <k>/<n> with k < n and n one of {SHARDS}, not {said!r}")
    return int(m[1]), int(m[2])


def functions(said: str) -> dict[str, int]:
    """$FUNCTIONS, the chosen functions (<module>.x_f, <module>.xǁCǁm), each with its place in the list. None chosen:
    whole files."""
    return {name: i for i, name in enumerate(said.split())}


def in_shard(name: str, part: tuple[int, int] | None, chosen: dict[str, int] | None = None) -> bool:
    """Is the mutant NAME this shard's: its function is one of CHOSEN (if any are), and its number, plus the
    function's place there, has the remainder k by n."""
    m = NUMBERED.search(name)
    if chosen and (not m or name[:m.start()] not in chosen):
        return False
    if part is None:
        return True
    return bool(m) and (int(m[1]) + (chosen[name[:m.start()]] if chosen else 0)) % part[1] == part[0]


def shard_globs(part: tuple[int, int] | None, chosen: dict[str, int] | None = None) -> list[str]:
    """mutmut run's arguments for the shard: for each chosen function (or for all of them at once), one glob per last
    digit, or per last two where n doesn't divide 10. None when neither split nor chosen: all mutants."""
    if part is None:
        return [f"{f}__mutmut_*" for f in chosen or ()]
    ends = [(d, [f"*{d}"]) for d in range(10)]
    if 10 % part[1]:
        ends = [(d, [f"*{d:02}"] + [str(d)] * (d < 10)) for d in range(100)]
    return [f"{f}__mutmut_{end}" for f, at in (chosen or {"*": 0}).items()
            for d, globs in ends if (d + at) % part[1] == part[0] for end in globs]


class Made(NamedTuple):
    mine: int  # the shard's mutants
    all: int  # every shard's
    unread: tuple[str, ...] = ()  # files with no record, or one not understood: mutmut stopped before making theirs
    bare: tuple[str, ...] = ()  # the chosen functions with no mutant at all
    unknown: tuple[str, ...] = ()  # functions with mutants that read_code doesn't know: no choice could hold them
    names: tuple[str, ...] = ()  # every shard's mutants, by name


def mutmut_made(mutants: Path, files: list[str], part: tuple[int, int] | None = None,
                chosen: dict[str, int] | None = None) -> Made:
    """How many mutants mutmut made of FILES (from mutants/<file>.meta), or of the CHOSEN functions in them. A name
    without a number is no shard's, so the file's record is not understood. With CHOSEN, each function in the record
    must be one read_code finds in the file (beside MUTANTS): Python reads some letters as others, mutmut doesn't."""
    made, unread, unknown = [], [], []
    for f in files:
        try:
            keys = list(json.loads((mutants / f"{f}.meta").read_text(encoding="utf-8"))["exit_code_by_key"])
        except (OSError, ValueError, KeyError, TypeError):
            unread.append(f)
            continue
        if not all(NUMBERED.search(k) for k in keys):
            unread.append(f)
        made += [k for k in keys if in_shard(k, None, chosen)]
        if chosen:
            try:
                known = read_code((mutants.parent / f).read_bytes())
            except (OSError, SyntaxError, ValueError, RecursionError):
                unread.append(f)
                continue
            unknown += sorted({NUMBERED.sub("", k) for k in keys}
                              - {f"{_module(f)}.{n}" for n in known.functions | known.left})
    planted = {NUMBERED.sub("", k) for k in made}
    return Made(sum(in_shard(k, part, chosen) for k in made), len(made), tuple(unread),
                tuple(n for n in chosen or () if n not in planted), tuple(unknown), tuple(made))


class Plan(NamedTuple):
    count: int  # the parts the mutants are split into
    shards: tuple[int, ...]  # those that have a mutant: a job for each
    minutes: int  # what the fullest should take
    hung: int  # and with a mutant that hangs at the end


def plan(stats: dict, mutants: list[str], chosen: dict[str, int] | None = None) -> Plan:
    """The fewest shards that each end within GOAL, by the times in mutmut's STATS. When no number is enough, the
    smallest one with the shortest fullest shard: more jobs than that would not end sooner."""
    times, tests = stats["duration_by_test"], stats["tests_by_mangled_function_name"]
    takes = {f: sum(times[t] for t in tests.get(f, ())) for f in {NUMBERED.sub("", m) for m in mutants}}
    clean = sum(times[t] for t in {t for f in takes for t in tests.get(f, ())})  # each of them once, before any mutant
    work = {m: (START + PART * takes[NUMBERED.sub("", m)]) / AT_ONCE for m in mutants}
    hangs = SLOWER * (max(takes.values()) + SPARE)
    best, least = Plan(1, (0,), 0, 0), float("inf")
    for n in SHARDS:
        loads = {k: sum(w for m, w in work.items() if in_shard(m, (k, n), chosen)) for k in range(n)}
        if max(loads.values()) < least:
            least = max(loads.values())
            minutes = 3 + (clean + least) / 60  # 3: the job's own start, and planting the bugs
            best = Plan(n, tuple(k for k in loads if loads[k]), round(minutes), round(minutes + hangs / 60))
            if minutes + hangs / 60 <= GOAL:
                break
    return best


def first_run(mutants: Path, made: Made, said: str,
              chosen: dict[str, int] | None = None) -> tuple[Plan | None, bool, str]:
    """After mutmut's first run of the tests: how the shards share the mutants (None: none can start), did the run
    work, and what to say."""
    title = f"### {TITLES['mutmut']}, the tests of each function\n\n{said}\n\n"
    if not (made.all or made.unread or made.unknown):
        names = f" mutmut plants no bug in: {_some([f'`{n}`' for n in made.bare])}." if made.bare else ""
        return None, True, f"{title}Nothing to mutate: the changed code holds no mutant.{names}\n"
    try:
        stats = json.loads((mutants / "mutmut-stats.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):  # quiet: mutmut writes it only after a run that worked, and the text says the rest
        return None, False, (f"{title}No mutant was tested: the tests failed without one, didn't end in time, or none "
                             f"of them reaches the changed files. See the job's log.\n{FAILS}")
    # mutants whose record can't be read are none here: one shard then says so, and fails
    p = plan(stats, made.names, chosen) if made.names else Plan(1, (0,), 0, 0)
    text = (f"{title}{made.all} mutants, split between {len(p.shards)} job{'s' * (len(p.shards) > 1)}. The fullest "
            f"should take about {p.minutes} minutes, or {p.hung} when a mutant hangs.\n")
    if p.hung > GOAL:  # not LIMIT: a shard can take much longer than planned
        text += (f"\nThat is over the goal of {GOAL} minutes, and a job is stopped after {LIMIT}, so some mutants may "
                 "not be reached: that job is then red.\n")
    return p, True, text


def shard_empty(made: Made) -> bool:
    """Mutants were made and none is this shard's (no function has that many): it tests all of them instead."""
    return made.all > 0 and made.mine == 0 and not made.unread


# The typescript job's shards. Stryker can only be told files and line ranges: one file can be too long for a job, and
# a mutant across a range's border is in neither range. So each job gives Stryker every file, and a checker
# (mutation/shard.mjs) lets the shard's mutants through and marks the others "shard <k>" in the report.
TS_SHARDS = 8
MARK = re.compile(r"shard \d+")
STRYKER_MADE = re.compile(r"Instrumented \d+ source file\(s\) with (\d+) mutant\(s\)")


def ts_shard_of(file: str, mutant: dict, count: int) -> int:
    """Which of COUNT shards tests the mutant, as shard.mjs's shardOf says it: from what the mutant is, so the same
    in every job, and exactly one."""
    start, end = mutant["location"]["start"], mutant["location"]["end"]
    key = ":".join(map(str, (file, mutant["mutatorName"], start["line"], start["column"], end["line"], end["column"])))
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % count


def _stryker_mutants(report: dict) -> list[tuple[str, dict]]:
    files = report.get("files") if isinstance(report, dict) else None
    if not isinstance(files, dict) or not all(isinstance(f, dict) and isinstance(f.get("mutants", []), list)
                                              and all(isinstance(m, dict) for m in f.get("mutants", []))
                                              for f in files.values()):
        raise ValueError("not a mutation-testing-report-schema report")
    return [(name, m) for name, f in sorted(files.items()) for m in f.get("mutants") or []]


def stryker_outcomes(report: dict) -> Outcome:
    """Stryker's JSON report (mutation-testing-report-schema): files, each with its mutants and their status."""
    return _stryker_count(_stryker_mutants(report))


def _stryker_count(mutants: list[tuple[str, dict]]) -> Outcome:
    items = []
    for name, m in mutants:
        line = ((m.get("location") or {}).get("start") or {}).get("line", "?")
        items.append((f"`{name}:{line}` {m.get('mutatorName', '?')}", str(m.get("status"))))
    return _count(STRYKER, items)


class Split(NamedTuple):
    outcome: Outcome  # the shard's mutants; its `stopped` counts those the report leaves out
    made: Made  # from Stryker's log: a run the time limit stopped reports only the mutants it got to
    whole: bool = False  # none was the shard's, so it tested all of them


def _marked(m: dict) -> bool:
    return m.get("status") == "CompileError" and bool(MARK.fullmatch(str(m.get("statusReason"))))


def stryker_split(report: dict, log: str, part: tuple[int, int]) -> Split:
    """A shard's report: every mutant Stryker made, the other shards' marked with theirs. Each mark is worked out
    again here: a mutant that this job leaves to a shard that doesn't test it, or that two test, fails the summary."""
    mutants = _stryker_mutants(report)
    try:
        shards = [ts_shard_of(name, m, part[1]) for name, m in mutants]
    except (KeyError, TypeError):
        raise ValueError("a mutant without its kind or place") from None
    said = STRYKER_MADE.findall(log)
    whole = bool(mutants) and part[0] not in shards and not any(_marked(m) for _, m in mutants)
    mine, wrong = [], []
    for (name, m), k in zip(mutants, shards, strict=True):
        ours = whole or k == part[0]
        # what Stryker leaves out by itself ("Ignored") it never asks the checker about, in any shard
        left = _marked(m) and m["statusReason"] == f"shard {k}"
        if _marked(m) if ours else not left and m.get("status") != "Ignored":
            wrong.append(f"`{name}` mutant {m.get('id')} is shard {k}'s, but the report says {m.get('status')} "
                         f"({str(m.get('statusReason'))[:80]})")
        elif ours:
            mine.append((name, m))
    outcome, total = _stryker_count(mine), int(said[-1]) if said else len(mutants)
    missing = total - len(mutants)
    problems = wrong[:5]
    if not said:
        problems.append("Stryker's log doesn't say how many mutants it made, so some may be missing here")
    if missing < 0:
        problems.append(f"Stryker made {total} mutants, but its report has {len(mutants)}")
    return Split(outcome._replace(stopped=outcome.stopped + max(missing, 0),
                                  unfinished=(*outcome.unfinished, *problems)),
                 Made(len(mine) + len(wrong) + max(missing, 0), total), whole)


def ts_shard_empty(report: Path, log: Path, part: tuple[int, int] | None) -> bool:
    """Stryker finished, made mutants, and left every one to another shard: the job then tests all of them."""
    if not part:
        return False
    try:
        split = stryker_split(json.loads(_read(report)), _read(log), part)
    except ValueError:
        return False
    return split.made.all > 0 and split.made.mine == 0 and not split.whole and not split.outcome.unfinished


# cargo-mutants' exit codes (mutants.rs/exit-codes.html): 0, 2 and 3 are finished runs, the others tested nothing
CARGO_ENDED = {0: "", 2: "", 3: "", 1: "bad arguments", 4: "the tests fail before any mutant",
               5: "the diff doesn't match the tree", 6: "the diff can't be read", 70: "an internal error"}


EXIT = re.compile(r"-?\d+")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""


def cargo_outcomes(folder: Path) -> Outcome | None:
    """One folder per crate under FOLDER, holding cargo-mutants' exit code in `exit` and its mutants.out: missed.txt
    lists the mutants no test caught, one a line; caught.txt and timeout.txt the rest tested; unviable.txt the ones
    that don't build, so never tested. cargo-mutants writes no mutants.out when the diff holds no mutant, so a crate
    without one counts as finished only when `listed` (cargo mutants --list of the same diff, exit code in
    `listed-exit`) is empty. Also the crates whose run did not finish, and why. None when no crate ran."""
    found, total, left, unfinished = [], 0, 0, []
    for crate in sorted(p for p in folder.iterdir() if p.is_dir()):
        code = _read(crate / "exit")
        if not EXIT.fullmatch(code) or CARGO_ENDED.get(int(code), "?"):
            why = CARGO_ENDED.get(int(code), f"exit {code}") if EXIT.fullmatch(code) else "no exit code"
            unfinished.append(f"{crate.name}: did not finish ({why})")
            continue
        if not (crate / "mutants.out").is_dir():
            none = (crate / "listed").is_file() and _read(crate / "listed-exit") == "0" and not _read(crate / "listed")
            if not none:
                unfinished.append(f"{crate.name}: finished with no mutants.out, though the diff was not shown to hold "
                                  "no mutant (cargo mutants --list)")
            continue
        for kind in ("missed", "caught", "timeout", "unviable"):  # none at all: no mutant in the changed lines
            f = crate / "mutants.out" / f"{kind}.txt"
            lines = [x.strip() for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.is_file() else []
            if kind == "unviable":
                left += len(lines)
                continue
            total += len(lines)
            if kind == "missed":
                found += [f"`{crate.name}/{x}`" for x in lines]
    if not any(p.is_dir() for p in folder.iterdir()):
        return None  # no crate ran at all
    return Outcome(found, total, 0, left, tuple(unfinished))


TITLES = {"mutmut": "Python (mutmut)", "stryker": "TypeScript (StrykerJS)", "cargo": "Rust (cargo-mutants)"}
FAILS = ("\nThis fails the step (the job still never blocks the pull request): a run that tested nothing must not "
         "look like one where every mutant was caught.\n")


# Stryker's log line when --mutate matched files (fs/project.js); without it, a report with no file is a run whose
# globs matched nothing, not changed code with no mutant
STRYKER_FOUND = re.compile(r"Found ([1-9]\d*) of \d+ file\(s\) to be mutated")


def report(tool: str, path: Path, ended: Path | None = None, made: Made | None = None,
           part: tuple[int, int] | None = None, left_out: int = 0, log: Path | None = None,
           chosen: dict[str, int] | None = None, said: str = "", started: list | None = None) -> tuple[str, bool]:
    """The summary's Markdown, and whether the run counts: it tested at least one mutant, ran to the end, the tool
    exited 0 (ENDED, the file holding its exit code: mutmut and Stryker need it; cargo keeps one per crate), and
    every status was understood. A run that made no mutant at all is neutral: it passes, saying so, when the tool
    shows it found the code: MADE is how many mutants mutmut made (mutmut_made), as mutmut stops with exit 1 when
    there are none, and each of them must be in the results; Stryker's LOG says it found the files; cargo lists the
    diff's mutants (cargo_outcomes). PART: the job's shard, whose mutants alone count, or all of them when it has
    none (shard_empty, stryker_split). LEFT_OUT: the changed files over the limit, which no job mutates. CHOSEN: the
    functions whose mutants alone count (mutmut), and SAID, the sentence on how they were chosen.
    STARTED: the shards that have a job, so that no mutant is in one without."""
    title = f"### {TITLES[tool]}" + (f", shard {part[0] + 1} of {part[1]}" if part else "") + "\n\n"
    if left_out:
        title += (f"Only the first {MOST} changed files are mutated: {left_out} more "
                  f"{'was' if left_out == 1 else 'were'} left out.\n\n")
    if said:
        title += f"{said}\n\n"
    if made and made.bare:
        title += ("mutmut plants no bug in these chosen functions, so nothing in them is tested: "
                  f"{_some([f'`{n}`' for n in made.bare])}.\n\n")
    lost = 0
    if part and made and started is not None:
        lost = sum(not any(in_shard(n, (k, part[1]), chosen) for k in started) for n in made.names)
    if part and made and shard_empty(made):
        title += f"None of the {made.all} mutants has a number of this shard's, so it tested all of them.\n\n"
        made, part = made._replace(mine=made.all), None
    unfinished = f"{title}No results: the run did not finish. See the job's log.\n{FAILS}"
    nothing = (f"{title}Nothing to mutate: the changed code holds no mutant, so there is nothing to test here.\n")
    code, listed, tally = 0, False, Counter()
    if tool != "cargo":
        ending = ended.read_text(encoding="utf-8", errors="replace").strip() if ended and ended.is_file() else ""
        if not EXIT.fullmatch(ending):
            return unfinished, False
        code = int(ending)
    if tool == "cargo":
        outcome = cargo_outcomes(path) if path.is_dir() else None
    elif not path.is_file():
        outcome = None
    elif tool == "stryker":
        try:
            parsed = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if part:
                outcome, made, whole = stryker_split(parsed, _read(log) if log else "", part)
                if whole:
                    title += f"None of the {made.all} mutants is this shard's, so it tested all of them.\n\n"
            else:
                outcome = stryker_outcomes(parsed)
            listed = bool(parsed["files"])  # the files it mutated, with or without mutants
        except ValueError:
            outcome = None
    else:
        items = mutmut_items(path.read_text(encoding="utf-8", errors="replace"), part, chosen)
        outcome, tally = _count(MUTMUT, items), Counter(status for _, status in items)
    if outcome is None:
        return unfinished, False
    found, total, stopped, left, crates = outcome
    if not (total or stopped or left or crates):
        none = made and not (made.all or made.unread or made.unknown)
        if tool == "mutmut" and none and code in (0, 1):  # it stops with 1 when it has none to test
            return nothing, True
        if tool == "cargo" and not code:
            return nothing, True
        if tool == "stryker" and made and made.all:
            return (f"{title}None of the {made.all} mutants is this shard's, and it did not test the others' either.\n"
                    f"{FAILS}"), False
        if tool == "stryker" and not code:
            output = log.read_text(encoding="utf-8", errors="replace") if log and log.is_file() else ""
            if listed or STRYKER_FOUND.search(output):
                return nothing, True
            return (f"{title}Stryker found no file to mutate (its log says no \"Found ... file(s) to be mutated\"), so "
                    f"--mutate matched nothing and nothing was tested.\n{FAILS}"), False
    notes = [*crates]
    if made and made.unread:
        notes.append(f"mutmut's record of its mutants is missing or not understood for {', '.join(made.unread)}")
    if made and made.unknown:
        notes.append("mutmut planted bugs in functions this check doesn't know by that name, so they may be untested: "
                     + _some([f"`{n}`" for n in made.unknown]))
    if lost:
        notes.append(f"{lost} of the {made.all} mutants are in a shard that was not started, so no job tests them")
    if made and made.mine != total + stopped + left:
        notes.append(f"{tool} made {made.mine} mutants, but its results tell of {total + stopped + left}")
    if tool == "stryker" and code == 124:  # timeout's own exit code
        notes.insert(0, "The job's time limit stopped Stryker, so it did not finish")
    elif code:
        notes.insert(0, f"{tool} ended with exit {code}, so it did not finish (a test that fails before any mutant, "
                        "such as one reading a file the tool's copy lacks, stops it)")
    if stopped:
        notes.append(f"The run stopped part way: {stopped} mutants were made but never tested")
    ran = total - tally["no tests"]  # mutmut runs nothing for a mutant that no test reaches
    if total and not ran:
        notes.append("No mutant was tested: no test reaches any of them")
    if tally["timeout"] == ran >= ALL_HUNG:
        notes.append(f"All {ran} mutants that were tested timed out. No test failed on any of them, so this says "
                     "nothing about the tests: they may be too slow for the time limit")
    tested = f"{ran} of {made.mine} mutants tested" if made else f"{ran} mutants tested"
    counts = f"\nCounts: {tested}, {total - len(found)} caught, "
    if tool == "mutmut":
        counts += (f"{tally['survived']} survived, {tally['timeout']} timed out (counted as caught), "
                   f"{tally['no tests']} had no test, {stopped} not reached")
        counts += f", {tally['suspicious']} without a clear answer" if tally["suspicious"] else ""
        counts += f", {left} left out by design.\n" if left else ".\n"
        if hung := [name for name, status in items if status == "timeout"]:
            counts += f"\nTimed out, so a bug that only makes the code slow can be among them: {_some(hung)}.\n"
    else:
        counts += f"{len(found)} not caught" + (f", {stopped + left} not tested.\n" if stopped + left else ".\n")
    ok = bool(ran) and not notes
    text = "".join(f"\n{n}.\n" for n in notes) + counts + ("" if ok else FAILS)
    if not total:
        return f"{title}No mutants were tested (0 mutants), so this run says nothing about the tests.\n{text}", ok
    if not found:
        caught = "caught or timed out" if tally["timeout"] else "caught by a test"
        return f"{title}All {total} mutants were {caught}.\n{text}", ok
    shown = "".join(f"- {s}\n" for s in found[:SHOWN])
    more = f"\nAnd {len(found) - SHOWN} more.\n" if len(found) > SHOWN else ""
    return (f"{title}{len(found)} of {total} mutants were not caught by any test (this does not fail the pull "
            f"request):\n\n{shown}{more}{text}"), ok


def summary(tool: str, path: Path, ended: Path | None = None) -> str:
    return report(tool, path, ended)[0]


USAGE_SUMMARY = "summary mutmut RESULTS EXIT [MUTANTS] | summary stryker REPORT EXIT [LOG] | summary cargo FOLDER"


def main(argv: list[str]) -> int:
    chosen = functions(os.environ.get("FUNCTIONS", ""))
    if argv[:1] == ["targets"] and len(argv) in (2, 3):
        lines, text, missed = targets(argv[1])
        sys.stdout.write(lines)
        if missed:  # shown on the run's page; not on stdout, which is $GITHUB_OUTPUT
            sys.stderr.write(f"::warning title=Not tested by the planted-bug check::{missed}\n")
        if len(argv) == 3:
            with open(argv[2], "a", encoding="utf-8") as f:
                f.write(text)
    elif argv == ["portion"]:
        sys.stdout.write(weekly(time.time()))
    elif argv[:1] == ["first"] and len(argv) == 3:
        made = mutmut_made(Path(argv[1]), os.environ.get("FILES", "").split(), None, chosen)
        split, ok, text = first_run(Path(argv[1]), made, os.environ.get("ABOUT", ""), chosen)
        sys.stdout.write(f"ready={str(split is not None).lower()}\n")
        if split:
            sys.stdout.write(f"count={split.count}\nshards={json.dumps(split.shards)}\n")
        with open(argv[2], "a", encoding="utf-8") as f:
            f.write(text)
        return 0 if ok else 1
    elif argv == ["mutmut-config"]:
        sys.stdout.write(mutmut_config(os.environ.get("FILES", "").split(), os.environ.get("TESTS", "").split()))
    elif argv == ["lock"]:
        lock()
    elif argv == ["shard-globs"]:
        sys.stdout.write("".join(f"{g}\n" for g in shard_globs(shard(os.environ.get("SHARD", "")), chosen)))
    elif argv[:1] == ["shard-empty"] and len(argv) == 2:
        part = shard(os.environ.get("SHARD", ""))
        files = os.environ.get("FILES", "").split()
        return 0 if shard_empty(mutmut_made(Path(argv[1]), files, part, chosen)) else 1
    elif argv[:1] == ["ts-shard-empty"] and len(argv) == 3:
        return 0 if ts_shard_empty(Path(argv[1]), Path(argv[2]), ts_shard(os.environ.get("SHARD", ""))) else 1
    elif argv[:1] == ["summary"] and len(argv) in (3, 4, 5) and argv[1] in TITLES:
        part = {"mutmut": shard, "stryker": ts_shard}.get(argv[1], lambda _: None)(os.environ.get("SHARD", ""))
        extra = Path(argv[4]) if len(argv) == 5 else None
        files = os.environ.get("FILES", "").split()
        made = mutmut_made(extra, files, part, chosen) if extra and argv[1] == "mutmut" else None
        started = json.loads(os.environ["SHARDS"]) if "SHARDS" in os.environ else None
        text, ok = report(argv[1], Path(argv[2]), Path(argv[3]) if len(argv) >= 4 else None, made, part=part,
                          left_out=int(os.environ.get("LEFT") or 0), log=extra if argv[1] == "stryker" else None,
                          chosen=chosen, said=os.environ.get("ABOUT", ""), started=started)
        sys.stdout.write(text)
        if not ok:
            sys.stderr.write(f"{argv[1]}: no mutant was tested, or the run did not finish (see the summary)\n")
            return 1
    else:
        sys.stderr.write(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
