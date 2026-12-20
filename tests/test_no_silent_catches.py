"""No error swallowed without a word: an `except` whose body does nothing (pass, ..., continue, break, or a return of
a constant) must say why it is silent, with a `# quiet: <why>` comment on its `except` line or its first body line.
Otherwise it logs (a cluster session's _log, or applog.note) or shows the error. 2026-12-06: a friend's VPN and SSH
kept dropping on Windows and nothing anywhere said why, as the errors that explained it were swallowed."""

import ast
import io
import tokenize
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "hpc_hub"
SKIP = ("vendor",)
RULE = ("An `except` that swallows the error silently. Log it (inside a cluster session its _log, elsewhere "
        "applog.note(...)) or show it to the user; if silence is truly right, mark it on the `except` line or "
        "the first line under it: `# quiet: <why>`.")


def _quiet_lines(source: str) -> set[int]:
    lines = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT and "# quiet:" in tok.string:
                lines.add(tok.start[0])
    except (tokenize.TokenError, SyntaxError):  # quiet: ast.parse below reports a broken file
        pass
    return lines


def _empty_literal(node: ast.expr | None) -> bool:
    if node is None or isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.keys
    return False


def _does_nothing(stmt: ast.stmt) -> bool:
    if isinstance(stmt, (ast.Pass, ast.Continue, ast.Break)):
        return True
    if isinstance(stmt, ast.Expr):  # `...`, or a lone string
        return isinstance(stmt.value, ast.Constant)
    if isinstance(stmt, ast.Return):
        return _empty_literal(stmt.value)
    return False


def silent_catches(source: str, filename: str = "<snippet>") -> list[int]:
    """The line of each `except` that swallows its error with no `# quiet:` mark."""
    quiet = _quiet_lines(source)
    found = []
    for node in ast.walk(ast.parse(source, filename)):
        if not isinstance(node, ast.ExceptHandler) or not all(_does_nothing(s) for s in node.body):
            continue
        # the except line, a multi-line `except (A,\n B):` header, or the first line under it
        if not quiet.intersection(range(node.lineno, node.body[0].lineno + 1)):
            found.append(node.lineno)
    return sorted(found)


def _files():
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if rel.parts[0] not in SKIP:
            yield path, rel


def offenders() -> list[str]:
    out = []
    for path, rel in _files():
        for line in silent_catches(path.read_text(encoding="utf-8"), str(path)):
            out.append(f"hpc_hub/{rel.as_posix()}:{line}")
    return out


@pytest.mark.source_scan
def test_no_except_swallows_an_error_without_a_word():
    found = offenders()
    per_folder = Counter(f.split("/")[1] if f.count("/") > 1 else "hpc_hub" for f in found)
    assert not found, f"{RULE}\n{len(found)} of them ({dict(per_folder.most_common())}):\n" + "\n".join(found)


def test_a_bare_pass_is_caught():
    src = "try:\n    f()\nexcept:\n    pass\n"
    assert silent_catches(src) == [3]


@pytest.mark.parametrize("body", ["...", "continue", "break", "return", "return None", "return False", "return []",
                                  "return {}", "return ''", "'ignored'", "pass\n            continue"])
def test_each_do_nothing_body_is_caught(body):
    src = f"def g():\n    for x in y:\n        try:\n            f()\n        except OSError:\n            {body}\n"
    assert silent_catches(src) == [5]


def test_quiet_on_the_except_line_or_the_first_body_line_passes():
    assert silent_catches("try:\n    f()\nexcept OSError:  # quiet: gone is fine\n    pass\n") == []
    assert silent_catches("try:\n    f()\nexcept OSError:\n    pass  # quiet: gone is fine\n") == []
    assert silent_catches("try:\n    f()\nexcept (OSError,\n        ValueError):  # quiet: optional\n    pass\n") == []


def test_quiet_further_down_or_in_a_string_does_not_count():
    assert silent_catches("try:\n    f()\nexcept OSError:\n    pass\n# quiet: too far\n") == [3]
    assert silent_catches("try:\n    f()\nexcept OSError:\n    return '# quiet: a string'\n") == [3]


def test_a_handler_that_logs_or_does_something_passes():
    assert silent_catches("try:\n    f()\nexcept OSError as e:\n    applog.note(f'f failed: {e}')\n") == []
    assert silent_catches("try:\n    f()\nexcept OSError:\n    raise\n") == []
    assert silent_catches("try:\n    f()\nexcept OSError:\n    x = 1\n") == []
    assert silent_catches("try:\n    f()\nexcept OSError as e:\n    return str(e)\n") == []
    assert silent_catches("try:\n    f()\nexcept OSError:\n    return [1]\n") == []


def test_the_guard_sees_the_package():
    assert sum(1 for _ in _files()) > 50
    assert not any(rel.parts[0] == "vendor" for _, rel in _files())
