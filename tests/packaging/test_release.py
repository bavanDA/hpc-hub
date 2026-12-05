"""packaging/release.py: the built files renamed for the release, and latest.json, which the app's updater reads."""

import importlib.util
import json
from pathlib import Path

import pytest

# by its path: "packaging" is also the name of a library Python tools install
SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "release.py"
_spec = importlib.util.spec_from_file_location("release", SCRIPT)
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)

BASE = "https://github.com/bavanDA/hpc-hub/releases/download/v0.2.1"


def built(tmp_path, names):
    for name in names:
        f = tmp_path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"sig of {f.name}" if name.endswith(".sig") else "x")
    return tmp_path


def test_names_and_latest_json(tmp_path):
    src = built(tmp_path / "in", [
        "appimage/HPC Hub_0.2.1_amd64.AppImage", "appimage/HPC Hub_0.2.1_amd64.AppImage.sig",
        "deb/HPC Hub_0.2.1_amd64.deb", "rpm/HPC Hub-0.2.1-1.x86_64.rpm",
        "nsis/HPC Hub_0.2.1_x64-setup.exe", "nsis/HPC Hub_0.2.1_x64-setup.exe.sig",
        "msi/HPC Hub_0.2.1_x64_en-US.msi", "msi/HPC Hub_0.2.1_x64_en-US.msi.sig",
        "dmg/HPC Hub_0.2.1_aarch64.dmg", "macos/HPC Hub.app.tar.gz", "macos/HPC Hub.app.tar.gz.sig"])
    out = tmp_path / "out"
    latest = release.collect(src, out, "0.2.1", "Fixes", "2026-11-12T20:00:00Z")
    names = sorted(p.name for p in out.iterdir())
    assert "HPC-Hub_0.2.1_linux_x86_64.AppImage" in names and "HPC-Hub_0.2.1_windows_x64-setup.exe" in names
    assert "HPC-Hub_0.2.1_macos_apple-silicon.app.tar.gz" in names and "latest.json" in names
    assert "SHA256SUMS.txt" in names and not any(n.endswith(".sig") for n in names)  # signatures live in latest.json
    p = latest["platforms"]
    assert p["linux-x86_64"] == {"url": f"{BASE}/HPC-Hub_0.2.1_linux_x86_64.AppImage",
                                 "signature": "sig of HPC Hub_0.2.1_amd64.AppImage.sig"}
    assert p["windows-x86_64"]["url"].endswith("_windows_x64-setup.exe")  # NSIS by default
    assert p["windows-x86_64-msi"]["url"].endswith("_windows_x64.msi")
    assert p["darwin-aarch64"]["url"].endswith("_macos_apple-silicon.app.tar.gz")
    assert "linux-x86_64-deb" not in p  # no signature, so not offered as an update
    assert (latest["version"], latest["notes"]) == ("0.2.1", "Fixes")
    assert json.loads((out / "latest.json").read_text()) == latest


EVERY_SYSTEM = ["appimage/HPC Hub_0.2.1_amd64.AppImage", "appimage/HPC Hub_0.2.1_amd64.AppImage.sig",
                "nsis/HPC Hub_0.2.1_x64-setup.exe", "nsis/HPC Hub_0.2.1_x64-setup.exe.sig",
                "macos/HPC Hub.app.tar.gz", "macos/HPC Hub.app.tar.gz.sig"]


def test_no_signatures_at_all_stops(tmp_path):
    src = built(tmp_path / "in", ["appimage/HPC Hub_0.2.1_amd64.AppImage"])
    with pytest.raises(SystemExit, match="TAURI_SIGNING_PRIVATE_KEY"):
        release.collect(src, tmp_path / "out", "0.2.1", "", "2026-11-12T20:00:00Z")


def test_a_release_missing_a_system_stops_and_names_it(tmp_path):
    """A partial latest.json would give those users updater errors: every system or no release."""
    src = built(tmp_path / "in", EVERY_SYSTEM[:4])  # no macOS
    with pytest.raises(SystemExit, match="darwin-aarch64"):
        release.collect(src, tmp_path / "out", "0.2.1", "", "2026-11-12T20:00:00Z")


def test_the_windows_one_line_installer_goes_into_the_release(tmp_path):
    src = built(tmp_path / "in", EVERY_SYSTEM)
    out = tmp_path / "out"
    release.collect(src, out, "0.2.1", "", "2026-11-12T20:00:00Z")
    script = (out / "install.ps1").read_text()
    assert "irm https://github.com/bavanDA/hpc-hub/releases/latest/download/install.ps1 | iex" in script
    assert "install.ps1" not in (out / "SHA256SUMS.txt").read_text()  # the list is for the installers it checks
    unix = (out / "install.sh").read_text()
    assert "curl -fsSL https://github.com/bavanDA/hpc-hub/releases/latest/download/install.sh | sh" in unix
    assert "install.sh" not in (out / "SHA256SUMS.txt").read_text()


def test_a_beta_goes_to_the_beta_release_and_may_be_one_system(tmp_path):
    src = built(tmp_path / "in", ["appimage/HPC Hub_0.2.6-beta.12_amd64.AppImage",
                                  "appimage/HPC Hub_0.2.6-beta.12_amd64.AppImage.sig"])
    latest = release.collect(src, tmp_path / "out", "0.2.6-beta.12", "A fix", "2026-11-15T20:00:00Z", beta=True)
    assert latest["platforms"]["linux-x86_64"]["url"] == (
        "https://github.com/bavanDA/hpc-hub/releases/download/beta/HPC-Hub_0.2.6-beta.12_linux_x86_64.AppImage")
    assert list(latest["platforms"]) == ["linux-x86_64"]
    with pytest.raises(SystemExit, match="build every system"):  # a release still needs all three
        release.collect(src, tmp_path / "out2", "0.2.6", "", "2026-11-15T20:00:00Z")


def test_the_beta_release_has_one_line_installers_that_install_the_beta(tmp_path):
    """2026-12-05, the owner: a one-line install of the beta, like the release's. The beta release's copies of
    install.ps1 and install.sh pick the beta; the release's copies stay as they are."""
    src = built(tmp_path / "in", ["nsis/HPC Hub_0.2.10-beta.86_x64-setup.exe",
                                  "nsis/HPC Hub_0.2.10-beta.86_x64-setup.exe.sig"])
    release.collect(src, tmp_path / "beta", "0.2.10-beta.86", "", "2026-12-05T20:00:00Z", beta=True)
    ps1, sh = (tmp_path / "beta" / "install.ps1").read_text(), (tmp_path / "beta" / "install.sh").read_text()
    assert "$beta = $true" in ps1 and "$beta = [bool]$env:HPCHUB_BETA" not in ps1
    assert "\nbeta=1\n" in sh and "beta=${HPCHUB_BETA:-}" not in sh
    assert "irm https://github.com/bavanDA/hpc-hub/releases/download/beta/install.ps1 | iex" in ps1
    assert "curl -fsSL https://github.com/bavanDA/hpc-hub/releases/download/beta/install.sh | sh" in sh

    release.collect(built(tmp_path / "in2", EVERY_SYSTEM), tmp_path / "rel", "0.2.9", "", "2026-12-05T20:00:00Z")
    assert (tmp_path / "rel" / "install.ps1").read_text() == (SCRIPT.parent / "install.ps1").read_text()
    assert (tmp_path / "rel" / "install.sh").read_text() == (SCRIPT.parent / "install.sh").read_text()


def test_the_installers_find_the_beta_by_its_files_and_compare_beta_versions():
    ps1, sh = (SCRIPT.parent / "install.ps1").read_text(), (SCRIPT.parent / "install.sh").read_text()
    assert "elseif ($beta) { 'tags/beta' }" in ps1 and "$pattern = '^HPC-Hub_(.+)_windows_x64-setup\\.exe$'" in ps1
    assert "(Compare-HpcHubVersion $installed $version) -ge 0" in ps1 and "[version]$installed" not in ps1
    assert 'releases/tags/beta"' in sh and "file_end=macos_apple-silicon.app.tar.gz" in sh  # a beta has no .dmg
    assert 'tar -xzf "$tmp/$name" -C "$tmp/mnt"' in sh
