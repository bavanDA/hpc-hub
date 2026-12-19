"""The pull request's mutation run (.github/workflows/mutation.yml): which changed files each tool mutates, and the
summary of the planted bugs (mutants) no test noticed. Step 6 of the test plan: mutmut for Python, StrykerJS for
TypeScript, cargo-mutants --in-diff for Rust, on changed code only, reporting and never failing the pull request.

    python .github/ci/mutation.py targets BASE      lines for $GITHUB_OUTPUT: python, python_tests, ts, rust
    python .github/ci/mutation.py mutmut-config     setup.cfg for mutmut, from $FILES and $TESTS
    python .github/ci/mutation.py summary TOOL PATH  Markdown for $GITHUB_STEP_SUMMARY: mutmut's results, Stryker's
                                                    JSON report, or the folder of cargo-mutants' outputs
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

ROOT = Path(__file__).resolve().parents[2]
MOST = 8  # files per tool: a mutant reruns the tests that reach it, so a big pull request would take hours
SHOWN = 40  # survivors listed in the summary; the rest are counted
CRATES = ("app/src-tauri", "app/vpn-helper")
# the files beside hpc_hub/ and tests/ that some tests read (en.json's users, the workflows, the shell's sources)
COPIED = ["bin/", "packaging/", ".github/", "app/", "server/", "mobile/src/", "wiki/", "README.md", "FEATURES.md"]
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


def mutmut_config(files: list[str], tests: list[str]) -> str:
    """mutmut reads [mutmut] in setup.cfg (the repository has none); mutants/ holds its copy of the tree."""
    def block(name: str, items: list[str]) -> str:
        return f"{name}=\n" + "".join(f"    {i}\n" for i in items)
    return ("[mutmut]\nsource_paths=hpc_hub/\n" + block("only_mutate", files)
            + block("pytest_add_cli_args_test_selection", tests) + block("also_copy", COPIED)
            + block("pytest_add_cli_args", ["-q", "-p", "no:cacheprovider"]))


def mutmut_outcomes(text: str) -> tuple[list[str], int]:
    """`mutmut results --all true`: every mutant tested, as `name: status`."""
    found, total = [], 0
    for line in text.splitlines():
        name, sep, status = line.strip().rpartition(": ")
        if not sep:
            continue
        total += 1
        if status in ("survived", "no tests"):
            found.append(f"`{name}` ({status})")
    return found, total


def stryker_outcomes(report: dict) -> tuple[list[str], int]:
    """Stryker's JSON report (mutation-testing-report-schema): files, each with its mutants and their status."""
    found, total = [], 0
    for name, f in sorted((report.get("files") or {}).items()):
        for m in f.get("mutants") or []:
            total += 1
            if m.get("status") in ("Survived", "NoCoverage"):
                line = ((m.get("location") or {}).get("start") or {}).get("line", "?")
                found.append(f"`{name}:{line}` {m.get('mutatorName', '?')} ({m.get('status')})")
    return found, total


# cargo-mutants' exit codes (mutants.rs/exit-codes.html): 0, 2 and 3 are finished runs, the others tested nothing
CARGO_ENDED = {0: "", 2: "", 3: "", 1: "bad arguments", 4: "the tests fail before any mutant",
               5: "the diff doesn't match the tree", 6: "the diff can't be read", 70: "an internal error"}


def cargo_outcomes(folder: Path) -> tuple[list[str], int, list[str]] | None:
    """One folder per crate under FOLDER, holding cargo-mutants' exit code in `exit` and its mutants.out: missed.txt
    lists the mutants no test caught, one a line; caught.txt, timeout.txt and unviable.txt the rest. Also the crates
    whose run did not finish. None when no crate's run finished."""
    found, total, unfinished = [], 0, []
    for crate in sorted(p for p in folder.iterdir() if p.is_dir()):
        code = (crate / "exit").read_text(encoding="utf-8").strip() if (crate / "exit").is_file() else ""
        if not code.isdigit() or CARGO_ENDED.get(int(code), "?"):
            why = CARGO_ENDED.get(int(code), f"exit {code}") if code.isdigit() else "no exit code"
            unfinished.append(f"{crate.name}: did not finish ({why})")
            continue
        for kind in ("missed", "caught", "timeout", "unviable"):  # none at all: no mutant in the changed lines
            f = crate / "mutants.out" / f"{kind}.txt"
            lines = [x.strip() for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.is_file() else []
            total += len(lines)
            if kind == "missed":
                found += [f"`{crate.name}/{x}`" for x in lines]
    if len(unfinished) == len([p for p in folder.iterdir() if p.is_dir()]):
        return None
    return found, total, unfinished


TITLES = {"mutmut": "Python (mutmut)", "stryker": "TypeScript (StrykerJS)", "cargo": "Rust (cargo-mutants)"}


def summary(tool: str, path: Path) -> str:
    title = f"### {TITLES[tool]}\n\n"
    unfinished = f"{title}No results: the run did not finish. See the job's log.\n"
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
        return unfinished
    found, total, *rest = outcome
    notes = "".join(f"\n{n}.\n" for n in (rest[0] if rest else []))
    if not total:
        return f"{title}No mutants were tested: the changed lines hold nothing to mutate.\n{notes}"
    if not found:
        return f"{title}All {total} mutants were caught by a test.\n{notes}"
    shown = "".join(f"- {s}\n" for s in found[:SHOWN])
    more = f"\nAnd {len(found) - SHOWN} more.\n" if len(found) > SHOWN else ""
    return (f"{title}{len(found)} of {total} mutants were not caught by any test (this does not fail the pull "
            f"request):\n\n{shown}{more}{notes}")


def main(argv: list[str]) -> int:
    if argv[:1] == ["targets"] and len(argv) == 2:
        sys.stdout.write(targets(argv[1]))
    elif argv == ["mutmut-config"]:
        sys.stdout.write(mutmut_config(os.environ.get("FILES", "").split(), os.environ.get("TESTS", "").split()))
    elif argv == ["lock"]:
        lock()
    elif argv[:1] == ["summary"] and len(argv) == 3:
        sys.stdout.write(summary(argv[1], Path(argv[2])))
    else:
        sys.stderr.write(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
