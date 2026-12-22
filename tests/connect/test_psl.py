"""hpc_hub/connect/psl.py: a host's site (registrable domain) by the Public Suffix List, and
sso.py, which runs alone and loads it by its path. The shared cases are in psl_cases.json (test_vpn_sso.py and the
Rust copies check them too)."""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from hpc_hub.connect import psl

CASES = json.loads(Path(__file__).with_name("psl_cases.json").read_text(encoding="utf-8"))
ALL = CASES["official"] + CASES["ours"]
SSO = Path(psl.__file__).with_name("sso.py")


@pytest.mark.parametrize(("host", "want"), ALL)
def test_registrable_answers_the_shared_cases(host, want):
    assert psl.registrable(host) == want


def test_the_list_is_the_one_from_publicsuffix_org():
    head = psl.LIST.read_text(encoding="utf-8")[:2000]
    assert "Mozilla Public" in head and "publicsuffix.org/list/public_suffix_list.dat" in head
    assert "// ===BEGIN PRIVATE DOMAINS===" in psl.LIST.read_text(encoding="utf-8")  # the shared-hosting part too
    assert {"com", "co.uk", "k12.tx.us", "github.io", "*.ck", "!www.ck", "xn--55qx5d.cn"} <= psl.rules()


def test_punycode_as_the_address_bar_sends_it():
    assert psl.ascii_label("公司") == "xn--55qx5d" and psl.ascii_label("bücher") == "xn--bcher-kva"
    assert psl.ascii_label("njit") == "njit"


def test_same_site():
    assert psl.same_site("vpn3.its.yale.edu", "access.yale.edu")
    assert psl.same_site("github.io", "GitHub.io.")  # a public suffix is only ever itself
    assert not psl.same_site("other.github.io", "github.io") and not psl.same_site("co.uk", "ac.uk")
    assert not psl.same_site("other.k12.tx.us", "vpn.uni.k12.tx.us") and not psl.same_site("", "")
    assert psl.same_site("10.0.0.1", "10.0.0.1") and not psl.same_site("10.0.0.2", "10.0.0.1")


def test_without_the_list_each_host_is_only_its_own_site(monkeypatch, tmp_path):
    """A quick fix on a build without the file: nothing is shared with a neighbour, the host itself still works."""
    monkeypatch.setattr(psl, "LIST", tmp_path / "missing.dat")
    psl.rules.cache_clear()
    try:
        assert psl.registrable("vpn.uni.k12.tx.us") == "vpn.uni.k12.tx.us"
        assert not psl.same_site("other.k12.tx.us", "vpn.uni.k12.tx.us")
    finally:
        psl.rules.cache_clear()


@pytest.fixture(scope="module")
def sso():
    """sso.py as openconnect runs it: alone, by its path (gi stubbed: only its site check is tried here)."""
    class Stub:  # Gtk.ApplicationWindow, WebKit.WebView...: plain classes
        def __getattr__(self, _name):
            return object

    gi = types.ModuleType("gi")
    gi.require_version = lambda *_: None
    repo = types.ModuleType("gi.repository")
    repo.GLib, repo.Gtk, repo.WebKit = Stub(), Stub(), Stub()
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, "gi", gi)
        mp.setitem(sys.modules, "gi.repository", repo)
        # its own module name, so mutmut knows its functions; never put in sys.modules, so nothing else gets this copy
        spec = importlib.util.spec_from_file_location("hpc_hub.connect.sso", SSO)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("host", "want"), ALL)
def test_sso_py_uses_the_list(sso, host, want):
    assert sso.site(host) == want


def test_sso_py_never_fills_in_a_neighbours_page(sso):
    start = "https://vpn.uni.k12.tx.us/+CSCOE+/saml/sp/login"
    assert sso.may_fill("https://idp.uni.k12.tx.us/login", start)
    assert not sso.may_fill("https://other.k12.tx.us/login", start)
    assert sso.may_fill("https://github.io/login", "https://github.io/")  # a start page on a suffix: only itself
    assert not sso.may_fill("https://other.github.io/", "https://github.io/")
    assert not sso.may_fill("https://other.okta.com/", "https://uni.okta.com/app")
    assert sso.may_fill("https://login.microsoftonline.com/abc/saml2", start)
    assert not sso.may_fill("http://idp.uni.k12.tx.us/login", start)
    # a public suffix under the start page's own site (student pages, a cloud's hosts) is someone else's
    assert sso.may_fill("https://idp.rit.edu/", "https://vpn.rit.edu/")
    assert not sso.may_fill("https://other.git-pages.rit.edu/login", "https://vpn.rit.edu/")
    assert not sso.may_fill("https://git-pages.rit.edu/", "https://vpn.rit.edu/")
    assert not sso.may_fill("https://other.us-east-1.elb.amazonaws.com/", "https://vpn.amazonaws.com/")
