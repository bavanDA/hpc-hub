import json

from hpc_hub.core import browser


def test_profiles_and_find(tmp_path):
    (tmp_path / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Your Chrome", "user_name": "a@gmail.com"},
        "Profile 2": {"name": "Uni", "user_name": "jdoe@uni.edu"}}}}))
    found = browser.profiles(tmp_path)
    assert [(p.folder, p.name) for p in found] == [("Profile 2", "Uni"), ("Default", "Your Chrome")]
    assert browser.find("uni", found).folder == "Profile 2"
    assert browser.find("", found) is None and browser.find("nope", found) is None


def test_missing_chrome_config(tmp_path):
    assert browser.profiles(tmp_path) == []


def test_open_url_passes_only_web_links(monkeypatch):
    calls = []
    monkeypatch.setattr(browser, "chrome", lambda: "/usr/bin/chrome")
    monkeypatch.setattr(browser, "find", lambda name: browser.Profile("Profile 2", "Uni"))
    monkeypatch.setattr(browser.subprocess, "Popen", lambda argv, **kw: calls.append(argv))
    assert browser.open_url("https://example.org/a", "Uni")
    assert calls[-1][-2:] == ["--", "https://example.org/a"]
    assert not browser.open_url("--gpu-launcher=evil", "Uni") and len(calls) == 1


def test_profile_names_are_read_as_utf8_as_on_windows(tmp_path, monkeypatch):
    """Chrome writes Local State in UTF-8, but Windows' Python reads text in its code page (cp1252) unless told: a
    Persian name refused the whole file there (no profile listed, no picker, the default greyed out) and an accented
    one came out garbled (2026-12-16 owner: "it used to ask which browser ... the default doesn't work")."""
    from pathlib import Path

    real = Path.read_text

    def windows_read_text(self, encoding=None, errors=None, newline=None):  # Python's default on Windows
        return real(self, encoding=encoding or "cp1252", errors=errors, newline=newline)

    monkeypatch.setattr(Path, "read_text", windows_read_text)
    (tmp_path / "Local State").write_bytes(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Café"}, "Profile 2": {"name": "فیزیک"}}}}, ensure_ascii=False).encode())
    found = browser.profiles(tmp_path)
    assert [(p.folder, p.name) for p in found] == [("Default", "Café"), ("Profile 2", "فیزیک")]
    assert browser.find("café", found).folder == "Default"


def test_open_file_opens_only_html_pages_in_the_profile(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(browser, "chrome", lambda: "/usr/bin/chrome")
    monkeypatch.setattr(browser, "find", lambda name: browser.Profile("Profile 1", "Work"))
    monkeypatch.setattr(browser.subprocess, "Popen", lambda argv, **kw: calls.append(argv))
    page = tmp_path / "report.html"
    page.write_text("<h1>hi</h1>")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.5")
    assert browser.open_file(page, "Work") is True
    assert calls == [["/usr/bin/chrome", "--profile-directory=Profile 1", "--", page.resolve().as_uri()]]
    assert browser.open_file(pdf, "Work") is False
    assert browser.open_file(tmp_path / "missing.html", "Work") is False
    assert browser.open_file(page, "") is False
    assert len(calls) == 1


def test_external_browser_command_for_vpn(tmp_path, monkeypatch):
    from hpc_hub.connect import vpn
    from hpc_hub.core import config
    from hpc_hub.core.cluster_settings import ClusterConfig, VpnSettings

    monkeypatch.setattr(browser, "chrome", lambda: r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    monkeypatch.setattr(browser, "profiles", lambda: [browser.Profile("Profile 1", "Work")])

    win_cmd = browser.external_browser("Work", folder=tmp_path, platform="win32")
    assert "chrome.exe" in win_cmd and "--profile-directory=Profile 1" in win_cmd and win_cmd.endswith(" --")
    assert browser.external_browser("Unknown", folder=tmp_path, platform="win32") == ""

    sh_path = browser.external_browser("Work", folder=tmp_path, platform="darwin")
    assert sh_path.endswith("vpn-browser.sh")
    assert "--profile-directory=Profile 1" in (tmp_path / "vpn-browser.sh").read_text(encoding="utf-8")

    app_file = tmp_path / "app.toml"
    config.save_app(config.AppSettings(chrome_profiles=True, browser_profile="Work"), app_file)
    assert "Profile 1" in browser.vpn_external_browser(app_file=app_file, folder=tmp_path, platform="win32")
    config.save_app(config.AppSettings(chrome_profiles=False, browser_profile=""), app_file)
    assert browser.vpn_external_browser(app_file=app_file, folder=tmp_path, platform="win32") == ""

    # Vpn.authenticate passes --external-browser on Windows when configured, and falls back to NeedsWebLogin on error
    cfg = ClusterConfig(id="yale", name="Yale", host="bouchet.example.edu",
                        vpn=VpnSettings(enabled=True, gateway="access.example.edu"))
    v = vpn.Vpn(cfg, lambda _: None)
    v.external_browser = ""
    seen: list[list[str]] = []

    def fake_run(argv, *a, **k):
        seen.append(argv)
        return 1, [], ["Failed to spawn external browser for https://vpn.example.edu/login"]

    monkeypatch.setattr(vpn.sys, "platform", "win32")
    monkeypatch.setattr(browser, "vpn_external_browser", lambda: win_cmd)
    monkeypatch.setattr(vpn, "run_interactive", fake_run)
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: None)
    try:
        v.authenticate("jdoe", "pw", lambda _: None, lambda: None)
        raise AssertionError("expected NeedsWebLogin")
    except vpn.NeedsWebLogin:
        pass
    assert seen[0][seen[0].index("--external-browser") + 1] == win_cmd
