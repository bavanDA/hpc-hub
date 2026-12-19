"""The edge-case hunter may change test files only. Prints every file this branch changes or adds, committed or
not, that is not a test, and every Rust file changed outside its #[cfg(test)] mod { ... } blocks; nothing printed
means in scope. Run from the repository root:

    python .claude/skills/edge-case-hunter/scope.py [base]

base is the branch this one started from (default HEAD: only the uncommitted changes). The changes are counted
from where the two meet (git merge-base), so commits that landed on base since are not this branch's.
"""

import re
import subprocess
import sys

TESTS = re.compile(r"^(tests/|app/vpn-helper/tests/|app/src-tauri/src/testdata/|(app|mobile)/src/.*\.test\.tsx?$)")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
TEST_MOD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+\s*\{")
CHAR = re.compile(r"'(?:\\(?:u\{[0-9a-fA-F]+\}|x[0-9a-fA-F]{2}|.)|[^\\'\n])'")
RAW = re.compile(r'b?r(#*)"')


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def closing_brace(text: str, start: int) -> int:
    """Offset of the } that closes the { at start, skipping comments, strings and char literals."""
    depth, i, n = 0, start, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            i = text.find("\n", i)
            i = n if i < 0 else i
            continue
        if text.startswith("/*", i):  # Rust block comments nest
            level, i = 1, i + 2
            while i < n and level:
                if text.startswith("/*", i):
                    level, i = level + 1, i + 2
                elif text.startswith("*/", i):
                    level, i = level - 1, i + 2
                else:
                    i += 1
            continue
        word = i and (text[i - 1].isalnum() or text[i - 1] == "_")  # r" inside a name like bar"
        raw = RAW.match(text, i) if c in "br" and not word else None
        if raw:
            end = text.find('"' + raw[1], raw.end())
            i = n if end < 0 else end + 1 + len(raw[1])
            continue
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            i += 1
            continue
        if c == "'":
            char = CHAR.match(text, i)
            i = char.end() if char else i + 1  # else a lifetime
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n


def test_blocks(text: str) -> list[tuple[int, int]]:
    """1-based line ranges, both ends included, of each #[cfg(test)] mod name { ... }: from its doc comment and
    attributes to the }."""
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    blocks = []
    for at, line in enumerate(lines):
        if line.strip() != "#[cfg(test)]":
            continue
        k = at + 1
        while k < len(lines) and (lines[k].strip().startswith(("#[", "//")) or not lines[k].strip()):
            k += 1  # more attributes, comments
        if k == len(lines) or not TEST_MOD.match(lines[k]):
            continue  # #[cfg(test)] on a function, a use, or `mod tests;` in another file: not counted
        end = closing_brace(text, offsets[k] + lines[k].index("{"))
        first = at
        while first and lines[first - 1].strip().startswith(("#[", "//")):
            first -= 1  # its doc comment and other attributes belong to it
        blocks.append((first + 1, text.count("\n", 0, end) + 1))
    return blocks


def inside(blocks: list[tuple[int, int]], line: int) -> bool:
    return any(first <= line <= last for first, last in blocks)


def rust_outside_tests(base: str, path: str) -> bool:
    """A changed .rs line that is not blank and not inside a test block, in the old or the new file, is product."""
    try:
        old = git("show", f"{base}:{path}")
    except subprocess.CalledProcessError:
        old = ""  # new file
    try:
        with open(path, encoding="utf-8") as f:
            new = f.read()
    except FileNotFoundError:
        return True  # deleted
    old_blocks, new_blocks = test_blocks(old), test_blocks(new)
    old_line = new_line = None  # None: still in the diff's header
    for line in git("diff", "--no-color", "--no-ext-diff", "-U0", base, "--", path).splitlines():
        m = HUNK.match(line)
        if m:  # -U0: the removed lines are old m[1].., the added ones new m[3]..
            old_line, new_line = int(m[1]), int(m[3])
        elif old_line is None or line.startswith("\\"):  # header, or "\ No newline at end of file"
            continue
        elif line.startswith("-"):
            if line[1:].strip() and not inside(old_blocks, old_line):
                return True
            old_line += 1
        elif line.startswith("+"):
            if line[1:].strip() and not inside(new_blocks, new_line):
                return True
            new_line += 1
    return False


def main(base: str = "HEAD") -> list[str]:
    start = git("merge-base", base, "HEAD").strip()
    tracked = set(git("diff", "--name-only", start).splitlines())
    new = set(git("ls-files", "--others", "--exclude-standard").splitlines())
    out = []
    for path in sorted(p for p in tracked | new if p):
        if TESTS.match(path):
            continue
        if path.endswith(".rs") and path in tracked and not rust_outside_tests(start, path):
            continue  # only its test blocks changed
        out.append(path)
    return out


if __name__ == "__main__":
    found = main(*sys.argv[1:2])
    print("\n".join(found))
    sys.exit(1 if found else 0)
