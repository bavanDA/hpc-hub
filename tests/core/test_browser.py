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
