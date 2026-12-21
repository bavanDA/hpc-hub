"""The project's edge-case skills (.claude/skills/edge-case-hunter, edge-case-verifier): the hunter edits test files
only and cites its sources, the verifier runs in a fresh context and edits nothing, and neither adds hooks or
reaches the network (the test plan's safety notes)."""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".claude" / "skills"


def front(name: str) -> dict[str, str]:
    text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\n")
    head = text.split("---\n", 2)[1]
    return dict(line.split(": ", 1) for line in head.splitlines() if ": " in line and not line.startswith(" "))


def body(name: str) -> str:
    """The instructions, with line breaks as spaces."""
    return " ".join((SKILLS / name / "SKILL.md").read_text(encoding="utf-8").split("---\n", 2)[2].split())


def test_the_hunter_runs_only_when_asked_and_has_no_web_tools():
    f = front("edge-case-hunter")
    assert f["name"] == "edge-case-hunter" and f["disable-model-invocation"] == "true"
    assert {"WebFetch", "WebSearch"} <= set(f["disallowed-tools"].split())
    assert "allowed-tools" not in f  # it asks before running anything the session does not already allow


def test_the_verifier_is_a_fresh_context_that_cannot_edit():
    f = front("edge-case-verifier")
    assert f["name"] == "edge-case-verifier" and f["context"] == "fork"
    assert {"Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"} <= set(f["disallowed-tools"].split())
    assert "allowed-tools" not in f


@pytest.mark.parametrize("name", ["edge-case-hunter", "edge-case-verifier"])
def test_no_hooks_network_or_other_ai_services(name):
    folder = SKILLS / name
    text = "\n".join(p.read_text(encoding="utf-8") for p in folder.iterdir() if p.is_file())
    assert "hooks" not in front(name)
    assert not re.search(r"https?://", text)
    for word in ("curl ", "wget ", "pip install", "npm install", "openai", "gemini", "codex exec"):
        assert word not in text.lower(), word


def test_the_loop_keeps_its_limits():
    hunter, verifier = body("edge-case-hunter"), body("edge-case-verifier")
    assert "at most 3" in hunter and "Edit test files only" in hunter and "Cite the promise" in hunter
    assert "/edge-case-verifier" in hunter and "never weaken" in verifier
    assert "5 times" in verifier and "10" in verifier and "never in the working tree" in verifier
    for verdict in ("CONFIRMED-BUG", "VALID-GUARD", "REJECT", "UNCHECKED"):
        assert verdict in verifier
    assert "checklists.md" in hunter and (SKILLS / "edge-case-hunter" / "checklists.md").is_file()
    areas = re.findall(r"^## (A\d+) ", (SKILLS / "edge-case-hunter" / "checklists.md").read_text(encoding="utf-8"),
                       re.M)
    assert areas == [f"A{i}" for i in range(1, 24)]  # every area of the test plan


def test_the_mutation_round_runs_in_a_throwaway_worktree():
    hunter = (SKILLS / "edge-case-hunter" / "SKILL.md").read_text(encoding="utf-8")
    rnd = hunter[hunter.index("**Mutation round**"):hunter.index("## Report")]
    add, remove = rnd.index('git worktree add "$W" HEAD'), rnd.index('git worktree remove --force "$W"')
    # the tools that rewrite source files in place run only between the two, in $W
    runs = list(re.finditer(r"(?:mutmut run|stryker run|cargo mutants)[^`]*", rnd))
    assert len(runs) == 4 and all(add < run.start() < remove for run in runs)
    for tool in ("Python, in `$W`", "TypeScript, in `$W/app`", "Rust, in `$W/app/<crate>`"):
        assert tool in rnd
    assert "npx" not in rnd and "npm install" not in rnd  # Stryker from .github/ci/mutation's lock


def test_every_file_a_skill_names_exists():
    # a skill that names a missing script makes the agent skip the check or invent one
    named = set()
    for skill in ("edge-case-hunter", "edge-case-verifier"):
        text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
        named |= {p for p in re.findall(r"[\w./-]+\.(?:py|sh|js|mjs|ts|tsx|rs|md|json|toml)\b", text)
                  if "/" in p and "*" not in p}
    assert ".claude/skills/edge-case-hunter/scope.py" in named
    # ../ paths are the Stryker step's, which runs in app/
    missing = sorted(p for p in named if not (ROOT / ("app/" if p.startswith("../") else "") / p).is_file())
    assert missing == []


def ignored_paths(root: Path, paths: list[str], scratch: Path) -> set[str]:
    """Which of paths the .gitignore files of the tree at root ignore, as git reads them. They are copied (each one on
    the way to a path) into a new repository at scratch, and git reads no settings of yours or the computer's: the
    answer is the tree's own, in the repository or in a copy of the tree without one (the mutation job's)."""
    scratch.mkdir(parents=True)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(scratch)}
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    env["GIT_CEILING_DIRECTORIES"] = str(scratch.parent)
    subprocess.run(["git", "init", "-q", str(scratch)], env=env, check=True, capture_output=True)
    for path in paths:
        for folder in [Path(path).parents[i] for i in range(len(Path(path).parents))]:
            rules = root / folder / ".gitignore"
            if rules.is_file():
                (scratch / folder).mkdir(parents=True, exist_ok=True)
                (scratch / folder / ".gitignore").write_bytes(rules.read_bytes())
    out = subprocess.run(["git", "-c", "core.excludesFile=" + os.devnull, "check-ignore", "--no-index", "--stdin"],
                         cwd=scratch, env=env, input="\n".join(paths) + "\n", capture_output=True, text=True)
    assert out.returncode in (0, 1), out.stderr  # 1: none ignored; anything else: git couldn't say
    return {line for line in out.stdout.splitlines() if line}


@pytest.mark.skipif(sys.platform == "win32", reason="git check-ignore with forward-slash paths")
def test_only_the_edge_case_skills_are_shared_from_dot_claude(tmp_path):
    shared_paths = [".claude/skills/edge-case-hunter/SKILL.md", ".claude/skills/edge-case-hunter/scope.py",
                    ".claude/skills/edge-case-hunter/checklists.md", ".claude/skills/edge-case-verifier/SKILL.md"]
    local_paths = [".claude/settings.local.json", ".claude/settings.json", ".claude/skills/tdd/SKILL.md",
                   ".claude/skills/tdd/x", ".claude/agents/x.md", "app/.claude/settings.local.json",
                   "mobile/.claude/settings.json", "hpc_hub/.claude/x", "a/b/.claude/x",
                   ".claude/skills/edge-case-hunter/settings.local.json",
                   ".claude/skills/edge-case-verifier/.claude/settings.json"]
    said = ignored_paths(ROOT, shared_paths + local_paths, tmp_path / "rules")

    for shared in shared_paths:
        assert shared not in said, shared
    # main ignored .claude/ at any depth; the re-include for the two skills must not undo that below the root
    for local in local_paths:
        assert local in said, local


def load_scope():
    spec = importlib.util.spec_from_file_location("scope", SKILLS / "edge-case-hunter" / "scope.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.skipif(sys.platform == "win32", reason="a scratch git repository with POSIX paths")
def test_the_scope_check_lists_every_change_that_is_not_a_test(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", *args], cwd=tmp_path,
                       check=True, capture_output=True)
    rust = "pub fn f() -> u8 {\n    1\n}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn one() {}\n}\n"
    files = {"hpc_hub/a.py": "x = 1\n", "tests/test_a.py": "", "app/src/rpc.ts": "", "app/src-tauri/src/l.rs": rust}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    monkeypatch.chdir(tmp_path)
    scope = load_scope()
    assert scope.main() == []

    (tmp_path / "tests/test_a.py").write_text("def test_x():\n    pass\n")
    (tmp_path / "tests/core").mkdir()
    (tmp_path / "tests/core/test_new.py").write_text("")
    (tmp_path / "app/src/rpc.props.test.ts").write_text("")
    (tmp_path / "app/src-tauri/src/l.rs").write_text(rust.replace("fn one() {}", "fn one() {}\n    #[test]\n"
                                                                  "    fn two() {}"))
    assert scope.main() == []  # tests, and a Rust change inside its test module, are in scope

    (tmp_path / "hpc_hub/a.py").write_text("x = 2\n")
    (tmp_path / "app/src/new.ts").write_text("")
    (tmp_path / "app/src-tauri/src/l.rs").write_text(rust.replace("    1\n", "    2\n"))
    assert scope.main() == ["app/src-tauri/src/l.rs", "app/src/new.ts", "hpc_hub/a.py"]

    (tmp_path / "app/src-tauri/src/l.rs").write_text(rust)
    (tmp_path / "hpc_hub/a.py").unlink()
    assert scope.main() == ["app/src/new.ts", "hpc_hub/a.py"]  # a deleted product file is out of scope too


@pytest.mark.skipif(sys.platform == "win32", reason="a scratch git repository with POSIX paths")
def test_the_scope_check_counts_from_the_branch_point_and_only_inside_test_blocks(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", *args],
                              cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    # braces in a char, a string, a raw string and comments must not end the test block early
    rust = ('pub fn f() -> u8 {\n    1\n}\n\n/// Checks f.\n#[cfg(test)]\nmod tests {\n    #[test]\n'
            '    fn one() {\n        let _ = (\'}\', "}", r#"a"}"#); // }\n        /* } */\n    }\n}\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src/l.rs").write_text(rust)
    (tmp_path / "a.py").write_text("x = 1\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "side")  # the base branch moves on after this branch starts
    (tmp_path / "a.py").write_text("x = 2\n")
    git("commit", "-qam", "on the base branch")
    git("checkout", "-q", "-")
    monkeypatch.chdir(tmp_path)
    scope = load_scope()
    assert scope.main("side") == []  # the base branch's own commits are not this branch's changes

    props = "\n/// Property: f is 1.\n#[cfg(test)]\nmod props {\n    #[test]\n    fn is_one() {}\n}\n"
    inner = rust.replace("/* } */", "/* } */\n        assert_eq!(super::f(), 1);")
    (tmp_path / "src/l.rs").write_text(inner.replace("    }\n}\n", "    }\n\n    #[test]\n    fn two() {}\n}\n")
                                       + props)
    assert scope.main("side") == []  # inside the old test block, and a new block with its doc comment

    (tmp_path / "src/l.rs").write_text(rust + "\npub fn g() -> u8 {\n    2\n}\n")
    assert scope.main("side") == ["src/l.rs"]  # after the test block is product code, not test code
    (tmp_path / "src/l.rs").write_text(rust.replace("/// Checks f.\n", "/// Checks f.\n#[cfg(test)]\nfn h() {}\n"))
    assert scope.main("side") == ["src/l.rs"]  # #[cfg(test)] on a function is not a test block
    (tmp_path / "src/l.rs").write_text(rust.replace("pub fn f() -> u8 {\n    1", "pub fn f() -> u8 {\n    3"))
    assert scope.main("side") == ["src/l.rs"]


@pytest.mark.skipif(sys.platform == "win32", reason="git check-ignore with forward-slash paths")
def test_the_ignore_rules_are_read_from_the_tree_alone(tmp_path):
    """The rules are checked in a scratch repository holding only the tree's .gitignore files, so they read the same
    in a copy of the tree with no repository around it (the mutation job's) and no settings of yours can change the
    answer. A rule taken away is noticed."""
    copy = tmp_path / "copy"
    for f in (".gitignore", "app/.gitignore", "mobile/.gitignore"):
        (copy / f).parent.mkdir(parents=True, exist_ok=True)
        (copy / f).write_bytes((ROOT / f).read_bytes())
    paths = [".claude/settings.local.json", "app/.claude/agents/x.md",
             ".claude/skills/edge-case-hunter/SKILL.md"]
    assert ignored_paths(copy, paths, tmp_path / "scratch") == {".claude/settings.local.json",
                                                                 "app/.claude/agents/x.md"}
    rules = (copy / ".gitignore").read_text(encoding="utf-8")
    (copy / ".gitignore").write_text(rules.replace("/*/**/.claude/\n", ""), encoding="utf-8")
    assert "app/.claude/agents/x.md" not in ignored_paths(copy, paths, tmp_path / "again")
