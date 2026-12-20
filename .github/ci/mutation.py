"""The pull request's mutation run (.github/workflows/mutation.yml): which changed files each tool mutates, and the
summary of the planted bugs (mutants) no test noticed. Step 6 of the test plan: mutmut for Python, StrykerJS for
TypeScript, cargo-mutants --in-diff for Rust, on changed code only, reporting and never failing the pull request.

    python .github/ci/mutation.py targets BASE      lines for $GITHUB_OUTPUT: python, python_tests, ts, rust
    python .github/ci/mutation.py mutmut-config     setup.cfg for mutmut, from $FILES and $TESTS
    python .github/ci/mutation.py summary TOOL PATH [EXIT]
                                                    Markdown for $GITHUB_STEP_SUMMARY: mutmut's results, Stryker's
                                                    JSON report, or the folder of cargo-mutants' outputs; EXIT is
                                                    the file holding the tool's exit code. Exits 1 when the run
                                                    tested no mutant, stopped part way, or the tool failed: a run
                                                    that proves nothing must not look like a clean one
    python .github/ci/mutation.py lock              .github/ci/mutation/locks/mutmut-linux.txt from requirements.in:
                                                    exact versions with their hashes (needs uv)

The tools are pinned with hashes: mutmut and pytest in .github/ci/mutation/locks/mutmut-linux.txt, Stryker in
.github/ci/mutation/package-lock.json (npm install --package-lock-only in that folder after a change).
"""

import ast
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


DOTTED = re.compile(r"hpc_hub(?:\.\w+)+")


def _imports(path: Path, module: str) -> set[str]:
    """The dotted names the file of tests/ named MODULE imports (each name it takes from a module, as module.name;
    a relative import from its own package), and strings that are such a name ("hpc_hub.core.x.f", as
    monkeypatch.setattr takes them). Empty when it can't be read."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):  # quiet: a file that isn't Python imports nothing
        return set()
    package = module.split(".")[:-1] if path.name != "__init__.py" else module.split(".")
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


def _module(path: str) -> str:
    """hpc_hub/core/x.py as hpc_hub.core.x; a package's __init__.py as the package."""
    return ".".join(Path(path).with_suffix("").parts).removesuffix(".__init__")


def python_tests(files: list[str], root: Path = ROOT) -> list[str]:
    """The test files that import each changed module, themselves or through a module of tests/ (a helper): only
    they run against its mutants. Importing a module in a package runs the package's __init__, so its importers
    count for that. A module no test imports gets the whole of tests/: which tests reach it isn't known."""
    imports = {p: _imports(p, _module(p.relative_to(root).as_posix())) for p in sorted((root / "tests").rglob("*.py"))}

    def importers(modules: set[str]) -> set[Path]:
        return {p for p, names in imports.items() if any(n == m or n.startswith(m + ".") for m in modules
                                                          for n in names)}
    found: set[Path] = set()
    for f in files:
        reach = new = importers({_module(f)})
        while new:  # and the files that import those of tests/
            new = importers({_module(p.relative_to(root).as_posix()) for p in new}) - reach
            reach |= new
        tests = {p for p in reach if p.name.startswith("test_")}
        if not tests:
            return ["tests/"]
        found |= tests
    return sorted(p.relative_to(root).as_posix() for p in found)


def ts_files(paths: list[str]) -> list[str]:
    return [p for p in paths if p.startswith("app/src/") and p.endswith((".ts", ".tsx")) and not NOT_CODE.search(p)]


def rust_crates(paths: list[str]) -> list[str]:
    return [c for c in CRATES if any(p.startswith(f"{c}/src/") and p.endswith(".rs") for p in paths)]


def targets(base: str) -> str:
    paths = changed(base)
    py, ts = python_files(paths)[:MOST], ts_files(paths)[:MOST]
    lines = {
        "python": " ".join(py),
        "python_tests": " ".join(python_tests(py)),
        # Stryker's --mutate takes a comma-separated list, relative to app/
        "ts": ",".join(p.removeprefix("app/") for p in ts),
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
    tracks. Tests read files all over the tree (the workflows, en.json's users, the mobile app's Rust); a hand-kept
    list missed mobile/src-tauri/src/websignin.rs, the tests failed before any mutant and nothing was tested."""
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
            + block("pytest_add_cli_args", ["-q", "-p", "no:cacheprovider", "-m", "not source_scan"]))


# Mutants the tool made but never ran a test on. Those it stopped before (not checked, Pending) mean the run ended
# part way; the others it leaves out by design (mutmut's pragma, Stryker's ignore, mutants that don't compile).
MUTMUT_STOPPED, MUTMUT_LEFT = {"not checked", "check was interrupted by user"}, {"skipped"}
STRYKER_STOPPED, STRYKER_LEFT = {"Pending"}, {"Ignored", "CompileError"}


class Outcome(NamedTuple):
    found: list[str]  # the mutants no test caught
    total: int  # the mutants tested: each has an outcome
    stopped: int = 0  # never tested because the run stopped part way
    left: int = 0  # never tested by design
    unfinished: tuple[str, ...] = ()  # cargo: the crates whose run did not finish


def mutmut_outcomes(text: str) -> Outcome:
    """`mutmut results --all true`: every mutant, as `name: status`."""
    found, total, stopped, left = [], 0, 0, 0
    for line in text.splitlines():
        name, sep, status = line.strip().rpartition(": ")
        if not sep:
            continue
        if status in MUTMUT_STOPPED:
            stopped += 1
            continue
        if status in MUTMUT_LEFT:
            left += 1
            continue
        total += 1
        if status in ("survived", "no tests"):
            found.append(f"`{name}` ({status})")
    return Outcome(found, total, stopped, left)


def stryker_outcomes(report: dict) -> Outcome:
    """Stryker's JSON report (mutation-testing-report-schema): files, each with its mutants and their status."""
    found, total, stopped, left = [], 0, 0, 0
    for name, f in sorted((report.get("files") or {}).items()):
        for m in f.get("mutants") or []:
            if m.get("status") in STRYKER_STOPPED:
                stopped += 1
                continue
            if m.get("status") in STRYKER_LEFT:
                left += 1
                continue
            total += 1
            if m.get("status") in ("Survived", "NoCoverage"):
                line = ((m.get("location") or {}).get("start") or {}).get("line", "?")
                found.append(f"`{name}:{line}` {m.get('mutatorName', '?')} ({m.get('status')})")
    return Outcome(found, total, stopped, left)


# cargo-mutants' exit codes (mutants.rs/exit-codes.html): 0, 2 and 3 are finished runs, the others tested nothing
CARGO_ENDED = {0: "", 2: "", 3: "", 1: "bad arguments", 4: "the tests fail before any mutant",
               5: "the diff doesn't match the tree", 6: "the diff can't be read", 70: "an internal error"}


def cargo_outcomes(folder: Path) -> Outcome | None:
    """One folder per crate under FOLDER, holding cargo-mutants' exit code in `exit` and its mutants.out: missed.txt
    lists the mutants no test caught, one a line; caught.txt and timeout.txt the rest tested; unviable.txt the ones
    that don't build, so never tested. Also the crates whose run did not finish. None when no crate's run finished."""
    found, total, left, unfinished = [], 0, 0, []
    for crate in sorted(p for p in folder.iterdir() if p.is_dir()):
        code = (crate / "exit").read_text(encoding="utf-8").strip() if (crate / "exit").is_file() else ""
        if not code.isdigit() or CARGO_ENDED.get(int(code), "?"):
            why = CARGO_ENDED.get(int(code), f"exit {code}") if code.isdigit() else "no exit code"
            unfinished.append(f"{crate.name}: did not finish ({why})")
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
    if len(unfinished) == len([p for p in folder.iterdir() if p.is_dir()]):
        return None
    return Outcome(found, total, 0, left, tuple(unfinished))


TITLES = {"mutmut": "Python (mutmut)", "stryker": "TypeScript (StrykerJS)", "cargo": "Rust (cargo-mutants)"}
FAILS = ("\nThis fails the step (the job still never blocks the pull request): a run that tested nothing must not "
         "look like one where every mutant was caught.\n")


def left_out(path: Path | None) -> str:
    """The tests mutmut's run left out (tests/mutmut_guard.py): they failed in its copy before any mutant, so they
    test none. Markdown; empty when there are none."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path and path.is_file() else []
    rows = [line.split("\t", 2) + ["", ""] for line in lines if line.strip()]
    if not rows:
        return ""
    many = "tests fail" if len(rows) > 1 else "test fails"
    shown = "".join(f"- `{r[0]}` ({r[1]}): {r[2].strip()[:200]}\n" for r in rows[:SHOWN])
    more = f"\nAnd {len(rows) - SHOWN} more.\n" if len(rows) > SHOWN else ""
    return (f"\n{len(rows)} {many} only in mutmut's copy of the tree, so the run left them out and they tested no "
            f"mutant (they pass in the test jobs; make them hold in a copy too):\n\n{shown}{more}")


def report(tool: str, path: Path, ended: Path | None = None, skipped: Path | None = None) -> tuple[str, bool]:
    """The summary's Markdown, and whether the run counts: it tested at least one mutant, ran to the end, and the
    tool exited 0 (EXIT, the file holding its exit code, when given; cargo keeps one per crate). SKIPPED: mutmut's
    tests left out (left_out), listed and not failing the step."""
    title = f"### {TITLES[tool]}\n\n"
    unfinished = f"{title}No results: the run did not finish. See the job's log.\n{FAILS}"
    code = 0
    if ended is not None:
        said = ended.read_text(encoding="utf-8").strip() if ended.is_file() else ""
        if not said.lstrip("-").isdigit():
            return unfinished, False
        code = int(said)
    if tool == "cargo":
        outcome = cargo_outcomes(path) if path.is_dir() else None
    elif not path.is_file():
        outcome = None
    elif tool == "stryker":
        try:
            outcome = stryker_outcomes(json.loads(path.read_text(encoding="utf-8", errors="replace")))
        except ValueError:
            outcome = None
    else:
        outcome = mutmut_outcomes(path.read_text(encoding="utf-8", errors="replace"))
    if outcome is None:
        return unfinished, False
    found, total, stopped, left, crates = outcome
    notes = [*crates]
    if code:
        notes.insert(0, f"{tool} ended with exit {code}, so it did not finish (a test that fails before any mutant, "
                        "such as one reading a file the tool's copy lacks, stops it)")
    if stopped:
        notes.append(f"The run stopped part way: {stopped} mutants were made but never tested")
    untested = f", {stopped + left} not tested" if stopped + left else ""
    score = f" (score {100 * (total - len(found)) // total}%)" if total else ""
    counts = (f"\nCounts: {total} mutants tested, {total - len(found)} caught{score}, {len(found)} not caught"
              f"{untested}.\n")
    ok = bool(total) and not notes
    text = "".join(f"\n{n}.\n" for n in notes) + counts + left_out(skipped) + ("" if ok else FAILS)
    if not total:
        return f"{title}No mutants were tested (0 mutants), so this run says nothing about the tests.\n{text}", ok
    if not found:
        return f"{title}All {total} mutants were caught by a test.\n{text}", ok
    shown = "".join(f"- {s}\n" for s in found[:SHOWN])
    more = f"\nAnd {len(found) - SHOWN} more.\n" if len(found) > SHOWN else ""
    return (f"{title}{len(found)} of {total} mutants were not caught by any test (this does not fail the pull "
            f"request):\n\n{shown}{more}{text}"), ok


def summary(tool: str, path: Path, ended: Path | None = None, skipped: Path | None = None) -> str:
    return report(tool, path, ended, skipped)[0]


def main(argv: list[str]) -> int:
    if argv[:1] == ["targets"] and len(argv) == 2:
        sys.stdout.write(targets(argv[1]))
    elif argv == ["mutmut-config"]:
        sys.stdout.write(mutmut_config(os.environ.get("FILES", "").split(), os.environ.get("TESTS", "").split()))
    elif argv == ["lock"]:
        lock()
    elif argv[:1] == ["summary"] and len(argv) in (3, 4, 5):
        text, ok = report(argv[1], Path(argv[2]), Path(argv[3]) if len(argv) >= 4 else None,
                          Path(argv[4]) if len(argv) == 5 and argv[4] else None)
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
