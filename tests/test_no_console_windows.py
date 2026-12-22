"""Ensure background subprocess calls on Windows never pop up a blank console / Windows Terminal window."""

import ast
from pathlib import Path

import pytest

from hpc_hub.core import paths

ROOT = Path(__file__).resolve().parents[1] / "hpc_hub"

# Modules whose subprocess calls either run strictly on Linux/macOS/Android, launch a visible GUI app (Chrome/browser),
# or live inside remote shell/cluster scripts.
EXEMPT_FILES = {
    "agents/guard_files/answers.py",  # runs on remote Linux clusters
    "agents/guard_files/remote_lock.py",  # runs on remote Linux clusters
    "agents/guard_files/headless.py",  # runs on remote Linux clusters
    "agents/guard_files/own_folder.py",  # runs on remote Linux clusters (its ls is for a Mac running the tests)
    "agents/lock/qr.py",  # Linux qrencode helper
    "backup/context.py",  # remote cluster script
    "compute/sizing/size_measure.py",  # remote cluster script
    "connect/chrome_window.py",  # launches visible Chrome GUI
    "connect/network.py",  # Linux ip/nmcli diagnostics
    "connect/vpn_android.py",  # Android-only base class (Windows uses vpn_local._spawn)
    "core/browser.py",  # launches visible Chrome GUI
    "core/downloads.py",  # launches system file/URL opener
}

# Specific POSIX-only functions in cross-platform files (never reached on Windows).
EXEMPT_FUNCS = {
    ("connect/vpn.py", "end_stale_sign_ins"),
    ("connect/vpn.py", "_nmcli"),
    ("connect/vpn_helper.py", "_run_osascript"),  # macOS only
    ("connect/vpn_local.py", "image"),  # macOS ps branch
    ("connect/vpn_local.py", "started"),  # macOS ps branch
    ("connect/vpn_local.py", "_spawn"),  # POSIX branch (Windows branch right above passes CREATE_NO_WINDOW)
    ("core/reset.py", "parent_of"),  # macOS ps branch
    ("core/reset.py", "after_quit"),  # POSIX /bin/sh branch (Windows uses _start_windows with NO_WINDOW)
    ("core/ssh_keeper.py", "ensure_keeper"),  # POSIX branch (the Windows one right above is detached, no window)
}


def _passes_no_window(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "creationflags":
            return True
        if kw.arg is None:  # **kwargs or **no_window()
            if (isinstance(kw.value, ast.Call) and isinstance(kw.value.func, ast.Name)
                    and kw.value.func.id == "no_window"):
                return True
            if isinstance(kw.value, ast.Name) and kw.value.id == "kwargs":
                return True
    return False


def test_no_window_helper(monkeypatch):
    monkeypatch.setattr(paths, "WINDOWS", True)
    assert paths.no_window() == {"creationflags": paths.CREATE_NO_WINDOW}
    assert paths.no_window(0x200) == {"creationflags": paths.CREATE_NO_WINDOW | 0x200}
    monkeypatch.setattr(paths, "WINDOWS", False)
    assert paths.no_window() == {}
    assert paths.no_window(0x200) == {}


@pytest.mark.source_scan
def test_all_windows_background_subprocesses_hide_console_window():
    missing: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in EXEMPT_FILES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

        def walk(node: ast.AST, func_name: str = "") -> None:
            cur = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else func_name
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess" \
                        and node.func.attr in ("Popen", "run"):
                    if (rel, cur) not in EXEMPT_FUNCS and not _passes_no_window(node):
                        missing.append(f"{rel}:{node.lineno} ({cur or '<module>'})")
            for child in ast.iter_child_nodes(node):
                walk(child, cur)

        walk(tree)
    assert missing == [], f"Background subprocess calls missing CREATE_NO_WINDOW / no_window(): {missing}"


def test_wrappers_keep_a_callers_flags_and_add_no_window(monkeypatch):
    """stall.popen and ssh's version check, as on Windows: no console, and a caller's own flags kept."""
    import subprocess

    from hpc_hub.core import ssh, stall

    seen: list[dict] = []

    def fake_popen(argv, **kw):
        seen.append(kw)
        raise OSError("not started in this test")

    def fake_run(argv, **kw):
        seen.append(kw)
        return subprocess.CompletedProcess(argv, 0, "", "OpenSSH_for_Windows_9.5p1")

    monkeypatch.setattr(paths, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subprocess, "run", fake_run)
    try:
        stall.popen(["scp", "a", "b"], creationflags=0x200, env={"A": "1"})
    except OSError:  # quiet: the fake never starts anything; only its arguments are checked
        pass
    assert seen[-1]["creationflags"] == paths.CREATE_NO_WINDOW | 0x200
    assert seen[-1]["env"] == {"A": "1"}
    monkeypatch.setattr(ssh, "_scp_sftp", None)
    assert ssh.scp_sftp() is True
    assert seen[-1]["creationflags"] == paths.CREATE_NO_WINDOW


@pytest.mark.source_scan
def test_create_no_window_never_combined_with_detached_process():
    """Win32 CreateProcess ignores CREATE_NO_WINDOW when DETACHED_PROCESS is also set, opening a visible cmd window."""
    bad: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        src = path.read_text(encoding="utf-8")
        if "DETACHED_PROCESS" not in src or "CREATE_NO_WINDOW" not in src:
            continue
        tree = ast.parse(src, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "creationflags":
                names = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
                if "DETACHED_PROCESS" in names and "CREATE_NO_WINDOW" in names:
                    bad.append(f"{rel}:{node.lineno}")
    assert bad == [], f"DETACHED_PROCESS combined with CREATE_NO_WINDOW (breaks window hiding): {bad}"
