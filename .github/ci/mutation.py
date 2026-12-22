"""The pull request's mutation run (.github/workflows/mutation.yml): which changed files each tool mutates, and the
summary of the planted bugs (mutants) no test noticed. Step 6 of the test plan: mutmut for Python, StrykerJS for
TypeScript, cargo-mutants --in-diff for Rust, on changed code only, reporting and never failing the pull request.

    python .github/ci/mutation.py targets BASE      lines for $GITHUB_OUTPUT: python, python_tests, ts, rust
    python .github/ci/mutation.py mutmut-config     setup.cfg for mutmut, from $FILES and $TESTS
    python .github/ci/mutation.py summary TOOL PATH [EXIT [MUTANTS | LOG]]
                                                    Markdown for $GITHUB_STEP_SUMMARY: mutmut's results, Stryker's
                                                    JSON report, or the folder of cargo-mutants' outputs; EXIT is
                                                    the file holding the tool's exit code (mutmut, Stryker);
                                                    MUTANTS is mutmut's mutants/ (with $FILES: how many it made);
                                                    LOG is Stryker's output (whether it found the files).
                                                    Exits 1 when the run tested no mutant, stopped part way, the
                                                    tool failed, or a status is unknown: a run that proves nothing
                                                    must not look like a clean one. Nothing to mutate passes.
    python .github/ci/mutation.py lock              .github/ci/mutation/locks/mutmut-linux.txt from requirements.in:
                                                    exact versions with their hashes (needs uv)

The tools are pinned with hashes: mutmut and pytest in .github/ci/mutation/locks/mutmut-linux.txt, Stryker in
.github/ci/mutation/package-lock.json (npm install --package-lock-only in that folder after a change).
"""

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


def python_tests(files: list[str], root: Path = ROOT) -> list[str]:
    """Each module's tests are in the folder of the same name under tests/ (CONTRIBUTING.md, Code layout); the RPC
    methods' are in tests/api. A module outside a feature folder gets the whole of tests/."""
    found = set()
    for f in files:
        parts = Path(f).parts
        folder = Path("tests", parts[1]) if len(parts) > 2 else Path("tests")
        found.add(f"{folder.as_posix()}/" if (root / folder).is_dir() else "tests/")
    return ["tests/"] if "tests/" in found else sorted(found)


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
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True, check=True).stdout
    return [p for p in out.split("\0") if p]


def copied(paths: list[str]) -> list[str]:
    """What mutmut copies into mutants/ beside hpc_hub/ and tests/: every top-level file and folder the repository
    tracks. Tests read files all over the tree (the workflows, en.json's users, the mobile app's Rust), so a hand-kept
    list would fall behind."""
    tops = {p.split("/", 1)[0] + ("/" if "/" in p else "") for p in paths}
    return sorted(t for t in tops if t not in OWN and t != "mutants/")


def mutmut_config(files: list[str], tests: list[str], also: list[str] | None = None) -> str:
    """mutmut reads [mutmut] in setup.cfg (the repository has none); mutants/ holds its copy of the tree."""
    def block(name: str, items: list[str]) -> str:
        return f"{name}=\n" + "".join(f"    {i}\n" for i in items)
    return ("[mutmut]\nsource_paths=hpc_hub/\n" + block("only_mutate", files)
            + block("pytest_add_cli_args_test_selection", tests)
            + block("also_copy", copied(tracked()) if also is None else also)
            + block("pytest_add_cli_args", ["-q", "-p", "no:cacheprovider"]))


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


def mutmut_outcomes(text: str) -> Outcome:
    """`mutmut results --all true`: every mutant, as `    name: status`; any other line is not understood."""
    items = []
    for line in text.splitlines():
        if not line.strip():
            continue
        m = MUTMUT_LINE.fullmatch(line.rstrip())
        items.append((f"`{m[1]}`", m[2]) if m else (f"line {line.strip()[:80]!r}", "(not a mutant)"))
    return _count(MUTMUT, items)


def mutmut_made(mutants: Path, files: list[str]) -> int | None:
    """How many mutants mutmut made of FILES (from mutants/<file>.meta), or None when one of them has no record:
    mutmut stopped before making them."""
    made = 0
    for f in files:
        try:
            made += len(json.loads((mutants / f"{f}.meta").read_text(encoding="utf-8"))["exit_code_by_key"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return made if files else None


def stryker_outcomes(report: dict) -> Outcome:
    """Stryker's JSON report (mutation-testing-report-schema): files, each with its mutants and their status."""
    files = report.get("files") if isinstance(report, dict) else None
    if not isinstance(files, dict) or not all(isinstance(f, dict) and isinstance(f.get("mutants", []), list)
                                              and all(isinstance(m, dict) for m in f.get("mutants", []))
                                              for f in files.values()):
        raise ValueError("not a mutation-testing-report-schema report")
    items = []
    for name, f in sorted(files.items()):
        for m in f.get("mutants") or []:
            line = ((m.get("location") or {}).get("start") or {}).get("line", "?")
            items.append((f"`{name}:{line}` {m.get('mutatorName', '?')}", str(m.get("status"))))
    return _count(STRYKER, items)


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


def report(tool: str, path: Path, ended: Path | None = None, made: int | None = None,
           log: Path | None = None) -> tuple[str, bool]:
    """The summary's Markdown, and whether the run counts: it tested at least one mutant, ran to the end, the tool
    exited 0 (ENDED, the file holding its exit code: mutmut and Stryker need it; cargo keeps one per crate), and
    every status was understood. A run that made no mutant at all is neutral: it passes, saying so, when the tool
    shows it found the code: MADE is how many mutants mutmut made (mutmut_made), as mutmut stops with exit 1 when
    there are none; Stryker's LOG says it found the files; cargo lists the diff's mutants (cargo_outcomes)."""
    title = f"### {TITLES[tool]}\n\n"
    unfinished = f"{title}No results: the run did not finish. See the job's log.\n{FAILS}"
    nothing = (f"{title}Nothing to mutate: the changed code holds no mutant, so there is nothing to test here.\n")
    code, listed = 0, False
    if tool != "cargo":
        said = ended.read_text(encoding="utf-8", errors="replace").strip() if ended and ended.is_file() else ""
        if not EXIT.fullmatch(said):
            return unfinished, False
        code = int(said)
    if tool == "mutmut" and made == 0:
        return nothing, True
    if tool == "cargo":
        outcome = cargo_outcomes(path) if path.is_dir() else None
    elif not path.is_file():
        outcome = None
    elif tool == "stryker":
        try:
            parsed = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            outcome = stryker_outcomes(parsed)
            listed = bool(parsed["files"])  # the files it mutated, with or without mutants
        except ValueError:
            outcome = None
    else:
        outcome = mutmut_outcomes(path.read_text(encoding="utf-8", errors="replace"))
    if outcome is None:
        return unfinished, False
    found, total, stopped, left, crates = outcome
    if not (total or stopped or left or crates or code) and tool == "cargo":
        return nothing, True
    if not (total or stopped or left or code) and tool == "stryker":
        said = log.read_text(encoding="utf-8", errors="replace") if log and log.is_file() else ""
        if listed or STRYKER_FOUND.search(said):
            return nothing, True
        return (f"{title}Stryker found no file to mutate (its log says no \"Found ... file(s) to be mutated\"), so "
                f"--mutate matched nothing and nothing was tested.\n{FAILS}"), False
    notes = [*crates]
    if code:
        notes.insert(0, f"{tool} ended with exit {code}, so it did not finish (a test that fails before any mutant, "
                        "such as one reading a file the tool's copy lacks, stops it)")
    if stopped:
        notes.append(f"The run stopped part way: {stopped} mutants were made but never tested")
    untested = f", {stopped + left} not tested" if stopped + left else ""
    counts = f"\nCounts: {total} mutants tested, {total - len(found)} caught, {len(found)} not caught{untested}.\n"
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
    elif argv[:1] == ["summary"] and len(argv) in (3, 4, 5) and argv[1] in TITLES:
        extra = Path(argv[4]) if len(argv) == 5 else None
        made = mutmut_made(extra, os.environ.get("FILES", "").split()) if extra and argv[1] == "mutmut" else None
        text, ok = report(argv[1], Path(argv[2]), Path(argv[3]) if len(argv) >= 4 else None, made,
                          log=extra if argv[1] == "stryker" else None)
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
