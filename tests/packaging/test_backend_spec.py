"""The frozen backend (packaging/backend.spec) holds every module the backend imports by name at run time: PyInstaller
can't see those, and a missing one shows only in a built app (2026-12-14: the Runs section said "No module named
'hpc_hub.multirun.ops'")."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = (ROOT / "packaging" / "backend.spec").read_text(encoding="utf-8")


def test_the_packages_imported_by_name_are_frozen_whole():
    hidden = SPEC[SPEC.index("hiddenimports=["):]
    hidden = hidden[:hidden.index("],") + 1]
    for package in ("hpc_hub.api.methods", "hpc_hub.multirun", "asyncssh"):
        assert f'collect_submodules("{package}")' in hidden, package


@pytest.mark.source_scan
def test_every_import_module_in_the_backend_names_a_frozen_package():
    """importlib.import_module(f"{__package__}.{name}") and the like: the package around it must be collected."""
    found = set()
    for py in (ROOT / "hpc_hub").rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        if re.search(r"importlib\.import_module\(f\"\{__(?:package|name)__\}", text):
            rel = py.relative_to(ROOT).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            else:
                parts = parts[:-1]  # __package__: the folder the file is in
            found.add(".".join(parts))
    assert found, "the search found nothing: the pattern no longer matches the code"
    for package in found:  # collect_submodules takes a package's subpackages with it
        parents = [".".join(package.split(".")[:n]) for n in range(1, package.count(".") + 2)]
        assert any(f'collect_submodules("{p}")' in SPEC for p in parents), f"{package} imports by name, not collected"
