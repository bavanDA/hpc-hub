"""Files the packaged app ships as source and runs alone (packaging/backend.spec): openconnect, ssh and the voice's
own Python start them by path, where hpc_hub can't be imported. One of them importing it broke the VPN sign-in."""

import ast
import re
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parent.parent / "hpc_hub"
ALONE = ["connect/sso.py", "connect/psl.py", "connect/askpass.py", "pdf/readaloud/worker.py",
         "pdf/readaloud/words_worker.py"]


@pytest.mark.source_scan
@pytest.mark.parametrize("name", ALONE)
def test_runs_without_the_app(name):
    tree = ast.parse((PKG / name).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and not (node.module or "").startswith("hpc_hub"), f"{name}:{node.lineno}"
        elif isinstance(node, ast.Import):
            assert not any(a.name.startswith("hpc_hub") for a in node.names), f"{name}:{node.lineno}"


def test_the_spec_ships_them_as_source():
    spec = (PKG.parent / "packaging" / "backend.spec").read_text()
    for name in ALONE:
        assert Path(name).name in spec


def test_the_spec_ships_the_public_suffix_list():
    """sso.py loads psl.py by path, and psl.py reads the list next to it."""
    spec = (PKG.parent / "packaging" / "backend.spec").read_text()
    assert '"public_suffix_list.dat"' in spec and (PKG / "connect" / "public_suffix_list.dat").is_file()


def test_the_spec_ships_what_backups_paste_into_their_scripts():
    spec = (PKG.parent / "packaging" / "backend.spec").read_text()
    used = {n for f in (PKG / "backup").glob("*.py") for call in re.findall(r"remote_source\(([^)]*)\)", f.read_text())
            for n in re.findall(r"""['"](\w+)['"]""", call)}
    assert used >= {"context", "classify", "summarize", "listfilter"}
    for name in used:
        assert f'"{name}"' in spec

