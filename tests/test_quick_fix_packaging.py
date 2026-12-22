import importlib.util
import json
import shlex
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("quick_fix", ROOT / "packaging" / "quick_fix.py")
quick_fix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quick_fix)


def test_rust_and_packaging_changes_need_a_build():
    assert quick_fix.needs_build(["hpc_hub/core/x.py", "app/src/App.tsx", "app/package.json"]) == []
    assert quick_fix.needs_build(["app/src-tauri/src/lib.rs", "packaging/requirements-backend.txt",
                                  "packaging/backend.py", "hpc_hub/x.py", "packaging/locks/backend-linux.txt"]) == [
        "app/src-tauri/src/lib.rs", "packaging/requirements-backend.txt", "packaging/backend.py",
        "packaging/locks/backend-linux.txt"]


def test_the_quick_fix_loader_needs_a_build():
    """The backend loads a fix with the build's own hpc_hub/core/fixload.py (packaging/backend.py), before anything of
    the fix: a fix that changes the loader would never run its change, so it is refused like the packaging."""
    assert quick_fix.needs_build(["hpc_hub/core/fixload.py", "hpc_hub/core/quickfix.py"]) == ["hpc_hub/core/fixload.py"]


def test_pack_takes_the_window_and_the_package_at_the_betas_version(tmp_path):
    dist, pkg = tmp_path / "dist", tmp_path / "hpc_hub"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>")
    (dist / "assets" / "a.js").write_text("js")
    (pkg / "__pycache__").mkdir(parents=True)
    (pkg / "__init__.py").write_text('"""doc"""\n__version__ = "0.2.5"\n')
    (pkg / "__pycache__" / "x.pyc").write_bytes(b"")
    (pkg / "m.py").write_text("x = 1\n")
    z = tmp_path / "fix.zip"
    assert quick_fix.pack(z, dist, pkg, "0.2.6-beta.9", 12) == 4
    with zipfile.ZipFile(z) as f:
        assert sorted(f.namelist()) == ["fix.json", "py/hpc_hub/__init__.py", "py/hpc_hub/m.py", "ui/assets/a.js",
                                        "ui/index.html"]
        # signed with the zip: the app takes the version and number from here, not from the feed
        assert json.loads(f.read("fix.json")) == {"base": "0.2.6-beta.9", "number": 12}
        assert '__version__ = "0.2.6-beta.9"' in f.read("py/hpc_hub/__init__.py").decode()


def test_the_signature_is_added_to_the_feed_afterwards(tmp_path):
    """The sign job runs `tauri signer sign` on the zip; --add-signature moves its .sig into the feed."""
    url = "https://github.com/bavanDA/hpc-hub/releases/download/beta/quick-fix-12.zip"
    (tmp_path / "quick-fix.json").write_text(json.dumps({"base": "0.2.6-beta.9", "number": 12, "url": url,
                                                        "signature": ""}))
    (tmp_path / "quick-fix-12.zip").write_bytes(b"zip")
    (tmp_path / "quick-fix-12.zip.sig").write_text("c2lnbmF0dXJl\n")
    assert quick_fix.add_signature(tmp_path) == "c2lnbmF0dXJl"
    assert json.loads((tmp_path / "quick-fix.json").read_text())["signature"] == "c2lnbmF0dXJl"
    assert not (tmp_path / "quick-fix-12.zip.sig").exists()


# A quick fix carries hpc_hub but not the modules the frozen backend was built without: one that imports a module
# the beta's code never did fails to load, and the app runs the built-in version (2026-12-07: filecmp, so no quick
# fix loaded on beta 101 after d34654a6). The check refuses such a fix, so it goes out as a beta build instead.

def test_imports_finds_top_level_modules_lazy_ones_too_and_leaves_out_the_package():
    src = ("import json, os.path\nfrom collections import abc\nfrom . import x\nfrom .y import z\n"
           "import hpc_hub.core\nfrom hpc_hub import text\n\ndef f():\n    import colorsys\n")
    assert quick_fix.imports([src, "this is not python ("]) == {"json", "os", "collections", "colorsys"}


def test_a_module_the_beta_never_imported_is_named(tmp_path, monkeypatch):
    """The beta's commit is of a repository of the test's own holding this tree's hpc_hub: the mutation job's copy of
    the tree has no repository."""
    beta, now = tmp_path / "beta", tmp_path / "now"
    shutil.copytree(ROOT / "hpc_hub", beta / "hpc_hub", ignore=lambda folder, names: [
        n for n in names if not n.endswith(".py") and not (Path(folder) / n).is_dir() or n == "__pycache__"])
    git = ["git", "-C", str(beta), "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", "-c",
           "core.autocrlf=false", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "beta"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    monkeypatch.setattr(quick_fix, "ROOT", beta)
    (now / "core").mkdir(parents=True)
    (now / "core" / "new.py").write_text("import json\n\ndef same(a, b):\n    import colorsys\n")
    (now / "__pycache__").mkdir()
    (now / "__pycache__" / "old.py").write_text("import antigravity\n")  # never looked at
    assert quick_fix.new_imports("HEAD", now) == ["colorsys"]


def test_new_imports_reads_the_betas_commit_from_a_copy_inside_the_repository(tmp_path, monkeypatch):
    """The mutation job runs the tests in mutmut's copy (mutants/, inside the checkout): the beta's files are still
    the repository's hpc_hub/, not the copy's."""
    def git(*args):
        subprocess.run(["git", "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.edu", *args], cwd=tmp_path,
                       check=True, capture_output=True)
    (tmp_path / "hpc_hub").mkdir()
    (tmp_path / "hpc_hub" / "a.py").write_text("import json\n")
    git("init", "-q")
    git("add", "hpc_hub")
    git("commit", "-q", "-m", "beta")
    copy = tmp_path / "mutants"
    (copy / "hpc_hub").mkdir(parents=True)
    (copy / "hpc_hub" / "a.py").write_text("import json\nimport colorsys\n")
    monkeypatch.setattr(quick_fix, "ROOT", copy)
    assert quick_fix.new_imports("HEAD") == ["colorsys"]


@pytest.mark.source_scan
def test_the_package_doesnt_use_filecmp_which_beta_101s_backend_lacks():
    sources = [f.read_text(encoding="utf-8") for f in (ROOT / "hpc_hub").rglob("*.py")]
    assert "filecmp" not in quick_fix.imports(sources)


def test_git_output_is_read_as_utf8_on_every_system():
    """Windows reads a pipe as cp1252 unless told: git show of a source with a non-ASCII character failed on CI."""
    import ast
    src = (ROOT / "packaging" / "quick_fix.py").read_text(encoding="utf-8")
    runs = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "run"]
    assert runs
    for call in runs:
        kw = {k.arg: k.value for k in call.keywords}
        if "text" in kw:
            assert getattr(kw.get("encoding"), "value", None) == "utf-8", ast.unparse(call)


def test_files_changed_since_the_beta_are_read_by_their_own_names(tmp_path, monkeypatch):
    """Changed files are read with -z, by their own names (non-ASCII letters, quotes, spaces)."""
    import os
    import subprocess
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    env = {**os.environ, "GIT_AUTHOR_NAME": "jdoe", "GIT_AUTHOR_EMAIL": "jdoe@example.edu",
           "GIT_COMMITTER_NAME": "jdoe", "GIT_COMMITTER_EMAIL": "jdoe@example.edu"}

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    git("init", "-q", "-b", "main")
    (tmp_path / "README.md").write_text("x\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    for name in ("app/src-tauri/src/r\u00e9seau.rs", "app/src-tauri/src/my mod.rs", "hpc_hub/a b.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x\n")
    git("add", "-A")
    git("commit", "-qm", "change")
    changed = quick_fix.changed_since(base, tmp_path)
    assert sorted(changed) == ["app/src-tauri/src/my mod.rs", "app/src-tauri/src/r\u00e9seau.rs", "hpc_hub/a b.py"]
    assert quick_fix.needs_build(changed) == ["app/src-tauri/src/my mod.rs", "app/src-tauri/src/r\u00e9seau.rs"]


def test_the_quick_fix_compares_with_the_commit_the_release_was_built_from():
    """The quick fix takes its baseline from the release's source.json (version and commit), for the version it
    fixes, and falls back to the tag for an older release."""
    flow = (ROOT / ".github" / "workflows" / "quick-fix.yml").read_text()
    step = flow[flow.index("- name: The version it fixes"):flow.index("- uses: actions/setup-node")]
    assert 'gh release download "$T" --pattern source.json' in step
    assert "source.json').version" in step and 'C="$S"' in step
    assert step.index("source.json") > step.index('C=$(git rev-list -n 1 "$T")')


def _baseline_step() -> str:
    flow = (ROOT / ".github" / "workflows" / "quick-fix.yml").read_text()
    return flow[flow.index("- name: The version it fixes"):flow.index("- uses: actions/setup-node")]


def test_the_quick_fix_checks_source_json_was_made_by_the_build_and_stops_when_it_was_not():
    """source.json counts only with the build's own record of it: gh attestation verify, signed by build.yml of this
    repository. A file that fails the check stops the quick fix; it never falls back to the tag."""
    step = _baseline_step()
    # build.yml publishes only from main (its release environment takes no other branch), so the record must say
    # the build ran on main, not on a branch of its own
    verify = ('gh attestation verify source.json --repo "$GITHUB_REPOSITORY" '
              '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/build.yml" --source-ref refs/heads/main')
    assert verify in step
    after = step[step.index(verify):]
    assert after.index("exit 1") < after.index("\n          fi")  # its failure ends the step
    assert step.index(verify) < step.index('C="$S"')
    flow = (ROOT / ".github" / "workflows" / "quick-fix.yml").read_text()
    build = flow[flow.index("  build:"):flow.index("    steps:", flow.index("  build:"))]
    assert "attestations: read" in build


def test_the_quick_fix_falls_back_to_the_tag_only_when_the_release_has_no_source_json_or_it_cannot_be_fetched():
    """The tag is used only for a release without source.json (made before it, or the beta, whose release can't take
    new files), or when the file can't be fetched: each says so in a warning on the run."""
    step = _baseline_step()
    assert "gh release view \"$T\" --json assets" in step
    assert step.count("::warning::") >= 3
    assert "2>/dev/null; then" not in step  # a download that fails is said, not hidden


def _again() -> str:
    """The step's again(): a command GitHub's API answers, tried again a few times."""
    step = _baseline_step()
    start = step.index("again() {")
    return "\n".join(line.strip() for line in step[start:step.index("\n          }", start) + 12].splitlines())


def test_what_the_quick_fix_asks_githubs_api_for_is_tried_again_before_it_falls_back_or_stops():
    """Listing the release's files, downloading source.json and checking its record each go through again(), so a
    passing API error neither sends the quick fix to the tag nor stops it."""
    step = _baseline_step()
    for call in ('again gh release view "$T" --json assets', 'again gh release download "$T" --pattern source.json',
                 "again gh attestation verify source.json"):
        assert call in step, call


@pytest.mark.parametrize("fails, ok", [(0, True), (2, True), (3, False)])
def test_again_tries_a_failing_command_three_times_in_all(tmp_path, fails, ok):
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("no bash")
    count = shlex.quote(str(tmp_path / "n"))
    script = (_again() + "\nsleep() { :; }\n"
              f"try() {{ echo x >> {count}; [ $(wc -l < {count}) -gt {fails} ]; }}\nagain try")
    res = subprocess.run([bash, "-c", script], capture_output=True, text=True, timeout=30)
    assert (res.returncode == 0) == ok, res.stderr
    assert len((tmp_path / "n").read_text().splitlines()) == min(fails + 1, 3)


def test_the_docs_say_what_the_beta_quick_fix_compares_with():
    """The beta release can't take new files, so it has no source.json: docs/releasing.md says the beta's quick fix
    compares with the beta tag's commit, and that only a release made since has the file."""
    text = " ".join((ROOT / "docs" / "releasing.md").read_text().split())
    assert "the `beta` release takes no new files, so it has no `source.json`" in text
    assert "a quick fix for the beta compares with the `beta` tag's commit" in text
