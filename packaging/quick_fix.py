"""A quick fix for the current beta (hpc_hub/core/quickfix.py): the window's files (app/dist, built first) and the
hpc_hub package, zipped for apps on exactly that beta, plus quick-fix.json, which those apps read every minute.

    python packaging/quick_fix.py <out folder> <beta version> <number> [notes file] [--check <beta commit>] [--unsigned]
    python packaging/quick_fix.py --add-signature <out folder>

The zip is signed with the update key (TAURI_SIGNING_PRIVATE_KEY, as for updates; `tauri signer sign`). With
--unsigned the feed is written without a signature: the workflow builds in a job that never sees the key (npm ci runs
hundreds of packages' code there), then signs in another that installs nothing but the Tauri CLI, and --add-signature
puts the zip's .sig into the feed. --check
refuses a fix that can't work without a new build: one that changes the Rust side, the packaging or the Python
libraries the frozen backend carries. The Quick fix workflow (.github/workflows/quick-fix.yml) runs this."""

import ast
import json
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "bavanDA/hpc-hub"
# changed since the beta, these need a new build: the window's Rust, what it bundles, the backend's libraries
# hpc_hub/core/fixload.py loads a fix, so the build's own copy is always the one that runs (packaging/backend.py)
NEEDS_BUILD = ("app/src-tauri/", "app/vpn-helper/", "packaging/backend", "packaging/build_backend.py",
               "packaging/requirements-backend.txt", "packaging/locks/", "packaging/tauri.", "pyproject.toml", "bin/",
               "hpc_hub/core/fixload.py")


def changed_since(base_commit: str, root: Path = ROOT) -> list[str]:
    """The files changed from base_commit to HEAD, by their own names: NUL-separated (-z), as git quotes a name with
    letters beyond ASCII, a quote or a TAB otherwise, and a space would split it."""
    out = subprocess.run(["git", "diff", "-z", "--name-only", base_commit, "HEAD"], cwd=root, check=True,
                         capture_output=True, text=True, encoding="utf-8").stdout
    return [f for f in out.split("\0") if f]


def needs_build(changed: list[str]) -> list[str]:
    return [f for f in changed if f.startswith(NEEDS_BUILD)]


def imports(sources) -> set[str]:
    """The top-level modules these Python sources import (lazy imports in functions too), hpc_hub's own left out."""
    out: set[str] = set()
    for src in sources:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                out |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and not n.level and n.module:
                out.add(n.module.split(".")[0])
    return out - {"hpc_hub"}


def new_imports(base_commit: str, package: Path | None = None) -> list[str]:
    """Modules hpc_hub imports now that it imported nowhere at the beta's commit. The frozen backend carries only
    what its own code imported when it was built, so a quick fix that needs one never loads: the app runs the
    built-in version instead (2026-12-07: filecmp, and no quick fix loaded on beta 101 after that)."""
    package = package or ROOT / "hpc_hub"
    # --full-tree: hpc_hub/ at the repository's top even from a copy inside it (mutmut's mutants/)
    listed = subprocess.run(["git", "ls-tree", "-r", "-z", "--full-tree", "--name-only", base_commit, "hpc_hub"],
                            cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout.split("\0")
    # utf-8 everywhere: Windows reads git's output as cp1252, and a source with é or → failed (CI, 2026-12-08)
    before = (subprocess.run(["git", "show", f"{base_commit}:{f}"], cwd=ROOT, check=True, capture_output=True,
                             text=True, encoding="utf-8").stdout for f in listed if f.endswith(".py"))
    now = (f.read_text(encoding="utf-8") for f in package.rglob("*.py") if "__pycache__" not in f.parts)
    return sorted(imports(now) - imports(before))


def files(folder: Path):
    for f in sorted(folder.rglob("*")):
        if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
            yield f


PINS = "backend_pins"  # what the build pinned into the frozen backend (packaging/backend_pins.py): never in a fix


def carries_pins(names) -> list[str]:
    """The names (zip entries or paths) that are, or would shadow, the build's pins."""
    return [n for n in names if Path(n).name == PINS or Path(n).name.startswith(PINS + ".")]


def pack(zip_path: Path, dist: Path, package: Path, version: str, number: int) -> int:
    """ui/ from the built window, py/hpc_hub/ from the package, its __version__ set to the beta's own, and fix.json
    naming the version and number: the feed isn't signed, so the app takes those from the signed zip. Refuses
    anything named like the build's pins (backend_pins): the frozen backend's own copy is the only one."""
    pins = carries_pins(str(f) for f in [*files(dist), *files(package)])
    if pins:
        raise SystemExit(f"a quick fix can't carry {PINS}: {pins}")
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("fix.json", json.dumps({"base": version, "number": number}) + "\n")
        for f in files(dist):
            z.write(f, "ui/" + f.relative_to(dist).as_posix())
            count += 1
        for f in files(package):
            name = "py/hpc_hub/" + f.relative_to(package).as_posix()
            if name == "py/hpc_hub/__init__.py":
                text = f.read_text(encoding="utf-8")
                lines = [f'__version__ = "{version}"' if ln.startswith("__version__ =") else ln
                         for ln in text.splitlines()]
                z.writestr(name, "\n".join(lines) + "\n")
            else:
                z.write(f, name)
            count += 1
    return count


def sign(path: Path) -> str:
    """The base64 minisign signature `tauri signer sign` writes next to the file."""
    npx = "npx.cmd" if sys.platform == "win32" else "npx"
    path = path.resolve()  # tauri runs in app/
    subprocess.run([npx, "--no", "--", "tauri", "signer", "sign", str(path)], cwd=ROOT / "app", check=True,
                   stdout=subprocess.DEVNULL)
    sig = path.with_name(path.name + ".sig")
    text = sig.read_text().strip()
    sig.unlink()
    return text


def add_signature(out: Path) -> str:
    """The .sig `tauri signer sign` wrote next to the zip, moved into the feed. Standard library only."""
    feed_path = out / "quick-fix.json"
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    zip_path = out / feed["url"].rsplit("/", 1)[-1]
    sig = zip_path.with_name(zip_path.name + ".sig")
    feed["signature"] = sig.read_text().strip()
    if not feed["signature"]:
        raise SystemExit(f"{sig} is empty")
    feed_path.write_text(json.dumps(feed, indent=2) + "\n", encoding="utf-8")
    sig.unlink()
    return feed["signature"]


def main() -> int:
    args = list(sys.argv[1:])
    if args[:1] == ["--add-signature"] and len(args) == 2:
        add_signature(Path(args[1]))
        return 0
    unsigned = "--unsigned" in args
    if unsigned:
        args.remove("--unsigned")
    base_commit = ""
    if "--check" in args:
        i = args.index("--check")
        base_commit = args[i + 1]
        del args[i:i + 2]
    if len(args) not in (3, 4):
        print(__doc__, file=sys.stderr)
        return 2
    out, version, number = Path(args[0]), args[1], int(args[2])
    notes = Path(args[3]).read_text(encoding="utf-8").strip() if len(args) == 4 else ""

    if base_commit:
        if blocked := needs_build(changed_since(base_commit)):
            print("This change needs a new beta build, not a quick fix:\n  " + "\n  ".join(blocked), file=sys.stderr)
            return 1
        if added := new_imports(base_commit):
            print("This change imports modules the beta's backend may not carry, so it needs a new beta build, not a "
                  "quick fix:\n  " + "\n  ".join(added), file=sys.stderr)
            return 1

    npm = "npm.cmd" if sys.platform == "win32" else "npm"
    subprocess.run([npm, "run", "build"], cwd=ROOT / "app", check=True)
    out.mkdir(parents=True, exist_ok=True)
    zip_path = out / f"quick-fix-{number}.zip"
    count = pack(zip_path, ROOT / "app" / "dist", ROOT / "hpc_hub", version, number)
    feed = {"base": version, "number": number, "notes": notes or f"Quick fix {number}",
            "url": f"https://github.com/{REPO}/releases/download/beta/{zip_path.name}",
            "signature": "" if unsigned else sign(zip_path), "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    (out / "quick-fix.json").write_text(json.dumps(feed, indent=2) + "\n", encoding="utf-8")
    print(f"Quick fix {number} for {version}: {count} files, {zip_path.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
