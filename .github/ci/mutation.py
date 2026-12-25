"""The pull request's mutation run (.github/workflows/mutation.yml): which changed files each tool mutates, and the
summary of the planted bugs (mutants) no test noticed. Step 6 of the test plan: mutmut for Python, StrykerJS for
TypeScript, cargo-mutants --in-diff for Rust, on changed code only, reporting and never failing the pull request.

    python .github/ci/mutation.py targets BASE      lines for $GITHUB_OUTPUT: python, python_tests, ts, rust, and
                                                    python_left and ts_left (changed files over the limit, MOST)
    python .github/ci/mutation.py mutmut-config     setup.cfg for mutmut, from $FILES and $TESTS
    python .github/ci/mutation.py shard-globs       mutmut run's globs for the python job's shard, $SHARD (k/n)
    python .github/ci/mutation.py shard-empty MUTANTS
                                                    exits 0 when mutmut made mutants of $FILES and none is $SHARD's:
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
                                                    $LEFT: how many changed files were over the limit (said there)
    python .github/ci/mutation.py lock              .github/ci/mutation/locks/mutmut-linux.txt from requirements.in:
                                                    exact versions with their hashes (needs uv)

The tools are pinned with hashes: mutmut and pytest in .github/ci/mutation/locks/mutmut-linux.txt, Stryker in
.github/ci/mutation/package-lock.json (npm install --package-lock-only in that folder after a change).
"""

import ast
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
MOST = 8  # files per tool: a mutant reruns the tests that reach it, so a big pull request would take hours
SHOWN = 40  # survivors listed in the summary; the rest are counted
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


def changed(base: str) -> list[str]:
    """Files the pull request adds or changes (not deleted ones), against the merge base with BASE."""
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", f"{base}...HEAD"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return sorted(line for line in out.splitlines() if line)


def python_files(paths: list[str]) -> list[str]:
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


def ts_files(paths: list[str]) -> list[str]:
    return [p for p in paths if p.startswith("app/src/") and p.endswith((".ts", ".tsx")) and not NOT_CODE.search(p)]


def rust_crates(paths: list[str]) -> list[str]:
    return [c for c in CRATES if any(p.startswith(f"{c}/src/") and p.endswith(".rs") for p in paths)]


def spaced(names: list[str], sep: str = " ") -> str:
    """The names as one value of $GITHUB_OUTPUT. One holding a separator, a space or a line break would be read as
    two files, or as another output: the job fails, naming it."""
    if bad := [n for n in names if re.search(r"[\s\x00-\x1f]", n) or sep in n]:
        raise SystemExit(f"A file name with a space, a line break or {sep!r} can't be handed to the jobs: {bad!r}")
    return sep.join(names)


def targets(base: str) -> str:
    paths = changed(base)
    all_py, all_ts = python_files(paths), ts_files(paths)
    py, ts = all_py[:MOST], all_ts[:MOST]
    lines = {
        "python": spaced(py),
        "python_tests": spaced(python_tests(py)),
        "python_left": str(len(all_py) - len(py)),
        # Stryker's --mutate takes a comma-separated list, relative to app/
        "ts": spaced([p.removeprefix("app/") for p in ts], ","),
        "ts_left": str(len(all_ts) - len(ts)),
        "rust": " ".join(rust_crates(paths)),
    }
    return "".join(f"{k}={v}\n" for k, v in lines.items())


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
    """mutmut reads [mutmut] in setup.cfg (the repository has none); mutants/ holds its copy of the tree. The tests
    marked source_scan read the source files, where mutmut's copy holds every mutant beside the code: left out."""
    def block(name: str, items: list[str]) -> str:
        return f"{name}=\n" + "".join(f"    {i}\n" for i in items)
    return ("[mutmut]\nsource_paths=hpc_hub/\n" + block("only_mutate", files)
            + block("pytest_add_cli_args_test_selection", tests)
            + block("also_copy", copied(tracked()) if also is None else also)
            + block("pytest_add_cli_args", ["-q", "-p", "no:cacheprovider", "-m", "not source_scan"])
            # mutmut's default (fork) runs the stats and clean runs in its own process and forks each mutant from
            # it, so a mutant run inherits what those left in memory (a module's "said once" set, a thread): a test
            # could fail, or a mutant be caught, for the run before it. forkserver forks every run, stats and clean
            # ones too, from a process that never ran a test. Those children ignore SIGINT: a test that needs it
            # would fail in the stats run, which stops the job (red), and is never counted as a catch.
            + "process_isolation=forkserver\n")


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


def mutmut_outcomes(text: str, part: tuple[int, int] | None = None) -> Outcome:
    """`mutmut results --all true`: every mutant, as `    name: status`; any other line is not understood, nor is a
    mutant without a number (no shard would count it). Only the shard's mutants count (the others are the other
    jobs')."""
    items = []
    for line in text.splitlines():
        if not line.strip():
            continue
        m = MUTMUT_LINE.fullmatch(line.rstrip())
        if m and not NUMBERED.search(m[1]):
            items.append((f"`{m[1]}`", "(no mutant number)"))
            continue
        if m and not in_shard(m[1], part):
            continue
        items.append((f"`{m[1]}`", m[2]) if m else (f"line {line.strip()[:80]!r}", "(not a mutant)"))
    return _count(MUTMUT, items)


# The python job's mutants are split between SHARDS jobs by their number's last digit (x_f__mutmut_<n>), which
# mutmut run takes as globs: each job tests a tenth of them, so a big module finishes in the job's time.
SHARDS = 10
SHARD = re.compile(r"(\d+)/(\d+)")
NUMBERED = re.compile(r"__mutmut_(\d+)$")


def ts_shard(said: str) -> tuple[int, int] | None:
    """$SHARD of the typescript job: any 0 <= k < n. None when not split."""
    m = SHARD.fullmatch(said)
    if said and (not m or int(m[1]) >= int(m[2])):
        raise ValueError(f"SHARD must be <k>/<n> with k < n, not {said!r}")
    return (int(m[1]), int(m[2])) if m else None


def shard(said: str) -> tuple[int, int] | None:
    """$SHARD, "<k>/<n>": this job's part of the mutants (0 <= k < n, n dividing 10). None when not split."""
    if not said:
        return None
    m = SHARD.fullmatch(said)
    if not m or int(m[2]) not in (1, 2, 5, 10) or int(m[1]) >= int(m[2]):
        raise ValueError(f"SHARD must be <k>/<n> with k < n and n one of 1, 2, 5, 10, not {said!r}")
    return int(m[1]), int(m[2])


def in_shard(name: str, part: tuple[int, int] | None) -> bool:
    """Is the mutant NAME this shard's: its number's remainder by n is k."""
    if part is None:
        return True
    m = NUMBERED.search(name)
    return bool(m) and int(m[1]) % part[1] == part[0]


def shard_globs(part: tuple[int, int] | None) -> list[str]:
    """mutmut run's arguments for the shard: one glob per last digit (n divides 10, so the last digit says the
    remainder). None when not split: all of them."""
    if part is None:
        return []
    return [f"*__mutmut_*{d}" for d in range(10) if d % part[1] == part[0]]


class Made(NamedTuple):
    mine: int  # the shard's mutants
    all: int  # every shard's
    unread: tuple[str, ...] = ()  # files with no record, or one not understood: mutmut stopped before making theirs


def mutmut_made(mutants: Path, files: list[str], part: tuple[int, int] | None = None) -> Made:
    """How many mutants mutmut made of FILES (from mutants/<file>.meta). A name without a number is no shard's, so
    the file's record is not understood."""
    mine, total, unread = 0, 0, []
    for f in files:
        try:
            keys = list(json.loads((mutants / f"{f}.meta").read_text(encoding="utf-8"))["exit_code_by_key"])
        except (OSError, ValueError, KeyError, TypeError):
            unread.append(f)
            continue
        if not all(NUMBERED.search(k) for k in keys):
            unread.append(f)
        mine += sum(in_shard(k, part) for k in keys)
        total += len(keys)
    return Made(mine, total, tuple(unread))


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
           part: tuple[int, int] | None = None, left_out: int = 0,
           log: Path | None = None) -> tuple[str, bool]:
    """The summary's Markdown, and whether the run counts: it tested at least one mutant, ran to the end, the tool
    exited 0 (ENDED, the file holding its exit code: mutmut and Stryker need it; cargo keeps one per crate), and
    every status was understood. A run that made no mutant at all is neutral: it passes, saying so, when the tool
    shows it found the code: MADE is how many mutants mutmut made (mutmut_made), as mutmut stops with exit 1 when
    there are none, and each of them must be in the results; Stryker's LOG says it found the files; cargo lists the
    diff's mutants (cargo_outcomes). PART: the job's shard, whose mutants alone count, or all of them when it has
    none (shard_empty, stryker_split). LEFT_OUT: the changed files over the limit, which no job mutates."""
    title = f"### {TITLES[tool]}" + (f", shard {part[0] + 1} of {part[1]}" if part else "") + "\n\n"
    if left_out:
        title += (f"Only the first {MOST} changed files are mutated: {left_out} more "
                  f"{'was' if left_out == 1 else 'were'} left out.\n\n")
    if part and made and shard_empty(made):
        title += f"None of the {made.all} mutants has a number of this shard's, so it tested all of them.\n\n"
        made, part = made._replace(mine=made.all), None
    unfinished = f"{title}No results: the run did not finish. See the job's log.\n{FAILS}"
    nothing = (f"{title}Nothing to mutate: the changed code holds no mutant, so there is nothing to test here.\n")
    code, listed = 0, False
    if tool != "cargo":
        said = ended.read_text(encoding="utf-8", errors="replace").strip() if ended and ended.is_file() else ""
        if not EXIT.fullmatch(said):
            return unfinished, False
        code = int(said)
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
        outcome = mutmut_outcomes(path.read_text(encoding="utf-8", errors="replace"), part)
    if outcome is None:
        return unfinished, False
    found, total, stopped, left, crates = outcome
    if not (total or stopped or left or crates):
        if tool == "mutmut" and made == Made(0, 0) and code in (0, 1):  # it stops with 1 when it has none to test
            return nothing, True
        if tool == "cargo" and not code:
            return nothing, True
        if tool == "stryker" and made and made.all:
            return (f"{title}None of the {made.all} mutants is this shard's, and it did not test the others' either.\n"
                    f"{FAILS}"), False
        if tool == "stryker" and not code:
            said = log.read_text(encoding="utf-8", errors="replace") if log and log.is_file() else ""
            if listed or STRYKER_FOUND.search(said):
                return nothing, True
            return (f"{title}Stryker found no file to mutate (its log says no \"Found ... file(s) to be mutated\"), so "
                    f"--mutate matched nothing and nothing was tested.\n{FAILS}"), False
    notes = [*crates]
    if made and made.unread:
        notes.append(f"mutmut's record of its mutants is missing or not understood for {', '.join(made.unread)}")
    if made and made.mine != total + stopped + left:
        notes.append(f"{tool} made {made.mine} mutants, but its results tell of {total + stopped + left}")
    if tool == "stryker" and code == 124:  # timeout's own exit code
        notes.insert(0, "The job's time limit stopped Stryker, so it did not finish")
    elif code:
        notes.insert(0, f"{tool} ended with exit {code}, so it did not finish (a test that fails before any mutant, "
                        "such as one reading a file the tool's copy lacks, stops it)")
    if stopped:
        notes.append(f"The run stopped part way: {stopped} mutants were made but never tested")
    untested = f", {stopped + left} not tested" if stopped + left else ""
    tested = f"{total} of {made.mine} mutants tested" if made else f"{total} mutants tested"
    counts = f"\nCounts: {tested}, {total - len(found)} caught, {len(found)} not caught{untested}.\n"
    ok = bool(total) and not notes
    text = "".join(f"\n{n}.\n" for n in notes) + counts + ("" if ok else FAILS)
    if not total:
        return f"{title}No mutants were tested (0 mutants), so this run says nothing about the tests.\n{text}", ok
    if not found:
        return f"{title}All {total} mutants were caught by a test.\n{text}", ok
    shown = "".join(f"- {s}\n" for s in found[:SHOWN])
    more = f"\nAnd {len(found) - SHOWN} more.\n" if len(found) > SHOWN else ""
    return (f"{title}{len(found)} of {total} mutants were not caught by any test (this does not fail the pull "
            f"request):\n\n{shown}{more}{text}"), ok


def summary(tool: str, path: Path, ended: Path | None = None) -> str:
    return report(tool, path, ended)[0]


USAGE_SUMMARY = "summary mutmut RESULTS EXIT [MUTANTS] | summary stryker REPORT EXIT [LOG] | summary cargo FOLDER"


def main(argv: list[str]) -> int:
    if argv[:1] == ["targets"] and len(argv) == 2:
        sys.stdout.write(targets(argv[1]))
    elif argv == ["mutmut-config"]:
        sys.stdout.write(mutmut_config(os.environ.get("FILES", "").split(), os.environ.get("TESTS", "").split()))
    elif argv == ["lock"]:
        lock()
    elif argv == ["shard-globs"]:
        sys.stdout.write("".join(f"{g}\n" for g in shard_globs(shard(os.environ.get("SHARD", "")))))
    elif argv[:1] == ["shard-empty"] and len(argv) == 2:
        part = shard(os.environ.get("SHARD", ""))
        return 0 if shard_empty(mutmut_made(Path(argv[1]), os.environ.get("FILES", "").split(), part)) else 1
    elif argv[:1] == ["ts-shard-empty"] and len(argv) == 3:
        return 0 if ts_shard_empty(Path(argv[1]), Path(argv[2]), ts_shard(os.environ.get("SHARD", ""))) else 1
    elif argv[:1] == ["summary"] and len(argv) in (3, 4, 5) and argv[1] in TITLES:
        part = {"mutmut": shard, "stryker": ts_shard}.get(argv[1], lambda _: None)(os.environ.get("SHARD", ""))
        extra = Path(argv[4]) if len(argv) == 5 else None
        files = os.environ.get("FILES", "").split()
        made = mutmut_made(extra, files, part) if extra and argv[1] == "mutmut" else None
        text, ok = report(argv[1], Path(argv[2]), Path(argv[3]) if len(argv) >= 4 else None, made, part=part,
                          left_out=int(os.environ.get("LEFT") or 0), log=extra if argv[1] == "stryker" else None)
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
