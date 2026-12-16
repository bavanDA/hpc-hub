"""HPC Hub's Microsoft Store package (packaging/msix.py, docs/microsoft-store.md): the manifest Partner Center takes,
the folder the installer would make, and a workflow that never uploads a private key."""

import importlib.util
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD = (ROOT / ".github" / "workflows" / "build.yml").read_text()
NS = {"m": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
      "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10",
      "rescap": "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"}

spec = importlib.util.spec_from_file_location("msix", ROOT / "packaging" / "msix.py")
msix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(msix)


def parsed(**kw) -> ET.Element:
    args = {**msix.DEFAULTS, **kw}
    return ET.fromstring(msix.manifest(args["name"], args["publisher"], args["publisher_display_name"], "1.2.3.0"))


def test_the_manifest_has_the_identity_partner_center_gives():
    root = parsed(name="Example.HpcHub", publisher='CN=1A2B3C4D-0000-1111-2222-333344445555, O="Lab, Inc"',
                  publisher_display_name="Example Lab & Co")
    ident = root.find("m:Identity", NS)
    assert ident.get("Name") == "Example.HpcHub"
    assert ident.get("Publisher") == 'CN=1A2B3C4D-0000-1111-2222-333344445555, O="Lab, Inc"'
    assert ident.get("Version") == "1.2.3.0"
    assert ident.get("ProcessorArchitecture") == "x64"
    assert root.find("m:Properties/m:PublisherDisplayName", NS).text == "Example Lab & Co"
    assert root.find("m:Properties/m:DisplayName", NS).text == "HPC Hub"


def test_the_app_runs_as_a_full_trust_desktop_program():
    root = parsed()
    app = root.find("m:Applications/m:Application", NS)
    assert app.get("Executable") == msix.EXE
    assert app.get("EntryPoint") == "Windows.FullTrustApplication"
    assert root.find("m:Capabilities/rescap:Capability", NS).get("Name") == "runFullTrust"
    visual = app.find("uap:VisualElements", NS)
    for logo in ("Square150x150Logo", "Square44x44Logo"):
        assert visual.get(logo) == f"Assets\\{logo}.png"
    for logo in msix.LOGOS:
        assert (ROOT / "app" / "src-tauri" / "icons" / logo).is_file()


def test_the_defaults_make_a_test_package():
    ident = parsed().find("m:Identity", NS)
    assert (ident.get("Name"), ident.get("Publisher")) == ("HpcHub", "CN=HPC Hub Test")


@pytest.mark.parametrize("bad", [{"name": "ab"}, {"name": "HPC Hub"}, {"name": "x" * 51},
                                 {"publisher": "HPC Hub"}, {"publisher_display_name": " "}])
def test_an_identity_the_store_refuses_stops_the_build(bad):
    with pytest.raises(ValueError):
        parsed(**bad)


def test_the_version_is_four_numbers(tmp_path):
    conf = tmp_path / "tauri.conf.json"
    conf.write_text('{"version": "0.2.10"}')
    assert msix.version(conf) == "0.2.10.0"
    conf.write_text('{"version": "0.2.11-beta.4"}')
    with pytest.raises(ValueError):
        msix.version(conf)
    assert re.fullmatch(r"\d+\.\d+\.\d+\.0", msix.version())


def test_the_folder_holds_what_the_installer_installs(tmp_path):
    release = tmp_path / "release"
    (release / "vpn" / "openconnect").mkdir(parents=True)
    for f in (msix.EXE, msix.BACKEND, "WebView2Loader.dll", "vpn/hpc-hub-vpn-tunnel.exe",
              "vpn/openconnect/openconnect.exe", "hpc_hub_lib.pdb", "build-script-output.txt"):
        (release / f).write_text(f)
    (release / "deps").mkdir()
    (release / "deps" / "x.rlib").write_text("x")
    got = msix.gather(release, tmp_path / "out")
    assert got == sorted([msix.EXE, msix.BACKEND, "WebView2Loader.dll", "vpn/hpc-hub-vpn-tunnel.exe",
                          "vpn/openconnect/openconnect.exe", *(f"Assets/{n}" for n in msix.LOGOS)])


def test_the_window_renamed_after_the_product_is_taken_too(tmp_path):
    release = tmp_path / "release"
    release.mkdir()
    (release / "HPC Hub.exe").write_text("window")
    (release / msix.BACKEND).write_text("backend")
    msix.gather(release, tmp_path / "out")
    assert (tmp_path / "out" / msix.EXE).read_text() == "window"


def test_no_build_no_package(tmp_path):
    (tmp_path / "release").mkdir()
    with pytest.raises(FileNotFoundError):
        msix.gather(tmp_path / "release", tmp_path / "out")


def store_steps() -> list[str]:
    job = BUILD[BUILD.index("\n  installers:\n"):BUILD.index("\n  tests:\n")]
    return [s for s in job.split("\n      - ") if "inputs.store" in s]


def test_the_msix_steps_run_only_for_the_store_and_use_no_secret():
    names = [s for s in store_steps() if "msix-" in s]
    assert len(names) == 4  # pack, test-sign, two uploads
    for s in names:
        assert "if: inputs.store" in s
        assert "secrets." not in s


def test_no_private_key_is_ever_uploaded():
    """Only the .msix files and the test certificate's public half (.cer) go up; the key stays in the runner's store
    and is deleted, never written to a file."""
    uploads = [s for s in store_steps() if "upload-artifact" in s]
    for s in uploads:
        paths = s[s.index("path:"):]
        assert not re.search(r"\.(pfx|p12|pem|key|pvk)\b", paths), paths
        for line in re.findall(r"msix-\w+/\S+", paths):
            assert line.endswith((".msix", ".cer")), line
    sign = next(s for s in store_steps() if "A test-signed copy" in s)
    assert "Export-PfxCertificate" not in sign and ".pfx" not in sign
    assert "Export-Certificate -Cert $cert -FilePath msix-test\\hpc-hub-test.cer" in sign
    assert "Remove-Item $cert.PSPath -DeleteKey" in sign
