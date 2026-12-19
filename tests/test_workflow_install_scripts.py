"""No CI job runs a third-party npm package's install script (preinstall, install, postinstall, prepare): most npm
malware runs from one, at install time, before any of its code is imported. Every npm ci / npm install takes
--ignore-scripts, and npx takes --no --, so it runs the locked copy and never fetches one from npm: in CI (no terminal)
an npx of a name that isn't installed downloads and runs whatever package has that name, and `tsc` on npm is not
TypeScript. The -- too: after a bare --no, npx takes the command's --version for its own.

The CLI flag, not ignore-scripts=true in an .npmrc: the .npmrc would also skip the project's own pre/post scripts of
`npm run X`, and on a developer's machine too, where nothing would say so. Read as text, like
tests/test_workflow_secrets.py: CI's test runs have no YAML library."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# what CI runs: the workflows, the scripts they call, and the scripts that build the phone app's parts
SCRIPTS = sorted([*(ROOT / ".github" / "workflows").glob("*.yml"), *(ROOT / ".github").glob("*.sh"),
                  *(ROOT / ".github" / "ci").glob("*.py"), *(ROOT / "packaging").glob("*.sh"),
                  *(ROOT / "packaging").glob("*.ps1"), *(ROOT / "packaging").glob("*.py"),
                  *(ROOT / "mobile").glob("**/build.sh")])
PACKAGES = [ROOT / "app" / "package.json", ROOT / "mobile" / "package.json",
            ROOT / ".github" / "ci" / "mutation" / "package.json"]
LOCKS = [p.with_name("package-lock.json") for p in PACKAGES]

INSTALL = re.compile(r"\bnpm\s+(?:ci|install|i|add|update|rebuild)\b")
OTHER_MANAGERS = re.compile(r"\b(?:pnpm|yarn|bun)\s+(?:install|add|i|dlx|x)\b|\bnpm\s+exec\b")
NPX = re.compile(r"\bnpx\b")
# subprocess.run([npm, "ci", ...]) or (["npx", "tauri", ...]): the program, a name or a string, and its arguments
ARGV = re.compile(r"""\[\s*["']?(?:npm|npx|pnpm|yarn)["']?\s*,[^\]]*\]""")

# A package whose install script the lock records, and why skipping it is safe. Anything new here needs a look at
# what its script does: if the build or the tests need it, run only that package's (npm rebuild <package>) with a
# comment saying why, never all of them.
ALLOWED_INSTALL_SCRIPTS = {
    # Vite's optional macOS file watcher for the dev server (not the build or the tests). Its script is
    # `node-gyp rebuild`, but the package ships fsevents.node already built (universal) and loads it as it is.
    "node_modules/fsevents",
}


def commands(path: Path) -> list[tuple[int, str]]:
    """The lines that aren't comments, with their numbers. A Python script runs npm as a list (packaging/quick_fix.py:
    [npx, "--no", "--", "tauri", ...]): its lines become the command they run, and the rest (docstrings that name npm
    commands) is left out."""
    found = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if path.suffix == ".py":
            m = ARGV.search(line)
            if m:
                found.append((number, " ".join(w.strip(" \"'") for w in m.group(0).strip("[]").split(","))))
            continue
        code = line.split(" # ")[0]
        if not code.lstrip().startswith("#"):
            found.append((number, code))
    return found


def package_scripts() -> list[tuple[str, str]]:
    return [(f"{p.relative_to(ROOT)}:{name}", script) for p in PACKAGES
            for name, script in json.loads(p.read_text(encoding="utf-8")).get("scripts", {}).items()]


def test_the_scan_sees_ci():
    names = {p.relative_to(ROOT).as_posix() for p in SCRIPTS}
    assert {".github/workflows/test.yml", ".github/workflows/build.yml", ".github/workflows/quick-fix.yml",
            ".github/workflows/e2e-desktop.yml", ".github/workflows/mutation.yml", "packaging/quick_fix.py",
            "mobile/python/build.sh", "mobile/vpn/build.sh"} <= names
    installs = [line for p in SCRIPTS for _, line in commands(p) if INSTALL.search(line)]
    assert len(installs) >= 10, installs  # every npm ci of the workflows


def test_every_npm_install_skips_install_scripts():
    for path in SCRIPTS:
        for number, line in commands(path):
            for part in re.split(r"&&|\|\||;", line):
                if INSTALL.search(part):
                    assert "--ignore-scripts" in part, f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
    for name, script in package_scripts():
        for part in re.split(r"&&|\|\||;", script):
            assert not INSTALL.search(part) or "--ignore-scripts" in part, f"{name}: {script}"


def test_npx_never_fetches_a_package():
    for path in SCRIPTS:
        for number, line in commands(path):
            for m in NPX.finditer(line):
                assert line[m.end():].startswith(" --no -- "), f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
    for name, script in package_scripts():
        assert not NPX.search(script) or "npx --no -- " in script, f"{name}: {script}"


def test_only_npm_installs_packages():
    """pnpm, yarn, bun and npm exec would each need the same check; CI uses none of them."""
    for path in SCRIPTS:
        for number, line in commands(path):
            assert not OTHER_MANAGERS.search(line), f"{path.relative_to(ROOT)}:{number}: {line.strip()}"


def test_no_npmrc_turns_install_scripts_back_on():
    for npmrc in [ROOT / ".npmrc", *(p.with_name(".npmrc") for p in PACKAGES)]:
        if npmrc.exists():
            assert not re.search(r"^\s*ignore-scripts\s*=\s*false", npmrc.read_text(encoding="utf-8"), re.M), npmrc


@pytest.mark.parametrize("lock", LOCKS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_locked_package_needs_its_install_script(lock):
    """--ignore-scripts is safe while every package with one is known not to need it. The native tools (rolldown,
    lightningcss, @tailwindcss/oxide, oxlint, @tauri-apps/cli) come as one optional package per system, with no
    install script, and npm picks the one for this system without running anything."""
    packages = json.loads(lock.read_text(encoding="utf-8"))["packages"]
    scripts = {k for k, v in packages.items() if v.get("hasInstallScript")}
    assert scripts <= ALLOWED_INSTALL_SCRIPTS, sorted(scripts - ALLOWED_INSTALL_SCRIPTS)
    for name in scripts:
        assert packages[name].get("optional") and packages[name].get("dev"), name  # never in what is shipped
