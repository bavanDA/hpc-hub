"""The edge-case hunter may change test files only. Prints every changed or new file, or Rust change, that is not a
test; nothing printed means in scope. Run from the repository root:

    python .claude/skills/edge-case-hunter/scope.py [base]     (base: a commit, default HEAD)
"""

import re
import subprocess
import sys

TESTS = re.compile(r"^(tests/|app/vpn-helper/tests/|app/src-tauri/src/testdata/|(app|mobile)/src/.*\.test\.tsx?$)")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def first_test_module(text: str) -> int:
    """1-based line of the file's first #[cfg(test)], or past the end when it has none."""
    lines = text.splitlines()
    return next((i for i, line in enumerate(lines, 1) if line.strip() == "#[cfg(test)]"), len(lines) + 1)


def rust_outside_tests(base: str, path: str) -> bool:
    """A change to a .rs file above its #[cfg(test)] module, in the old or the new file, is product code."""
    try:
        old = git("show", f"{base}:{path}")
    except subprocess.CalledProcessError:
        old = ""
    try:
        with open(path, encoding="utf-8") as f:
            new = f.read()
    except FileNotFoundError:
        return True  # deleted
    old_tests, new_tests = first_test_module(old), first_test_module(new)
    for line in git("diff", "-U0", base, "--", path).splitlines():
        m = HUNK.match(line)
        if not m:
            continue
        old_start, old_len = int(m[1]), int(m[2] or 1)
        new_start, new_len = int(m[3]), int(m[4] or 1)
        if (old_len and old_start < old_tests) or (new_len and new_start < new_tests):
            return True
    return False


def main(base: str = "HEAD") -> list[str]:
    tracked = set(git("diff", "--name-only", base).splitlines())
    new = set(git("ls-files", "--others", "--exclude-standard").splitlines())
    out = []
    for path in sorted(p for p in tracked | new if p):
        if TESTS.match(path):
            continue
        if path.endswith(".rs") and path in tracked and not rust_outside_tests(base, path):
            continue  # only its test module changed
        out.append(path)
    return out


if __name__ == "__main__":
    found = main(*sys.argv[1:2])
    print("\n".join(found))
    sys.exit(1 if found else 0)
