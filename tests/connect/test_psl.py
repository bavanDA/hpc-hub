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


def test_host_names_are_read_as_the_address_bar_reads_them():
    """UTS-46, as the url crate (the apps' psl.rs) and the browsers do: full-width and ideographic dots, case,
    compatibility forms, the code points it ignores; ß and ς kept; a name it refuses is no host name"""
    assert psl.ascii_host("\uff56\uff50\uff4e\uff0e\uff4e\uff4a\uff49\uff54\uff0e\uff45\uff44\uff55") == "vpn.njit.edu"
    assert psl.ascii_host("vpn\u3002njit\uff61edu\u3002") == "vpn.njit.edu."
    assert psl.ascii_host("vpn.git-pages.r\u00adit.edu") == "vpn.git-pages.rit.edu"
    assert psl.ascii_host("Stra\u00dfe.de") == "xn--strae-oqa.de" and psl.ascii_host("STRASSE.de") == "strasse.de"
    assert psl.ascii_host("\u03a3\u0391\u03a3.gr") == "xn--mxa9ab.gr"  # σασ: no final sigma by position
    assert psl.ascii_host("\u13e3.com") == psl.ascii_host("\uabb3.com") == "xn--2be.com"  # Cherokee folds upward
    assert psl.ascii_host("a.\u05d0\u05d1") == "a.xn--4dbc"
    for refused in ("vpn.njit.edu/x", "a\u200db.com", "\u05d0a.com", "\u0301a.com", "xn--zz.com", "a b.com",
                    "a\u3000b.com", "a\ufffdb.com", "a\ufe12b.com", "a\u2488b.com"):
        assert psl.ascii_host(refused) == "", refused


def test_same_site_reads_host_names_as_the_address_bar_does():
    assert psl.same_site("vpn\u3002njit\u3002edu", "access.njit.edu")
    assert psl.same_site("\uff56\uff50\uff4e\uff0e\uff4e\uff4a\uff49\uff54\uff0e\uff45\uff44\uff55", "vpn.njit.edu")
    assert psl.same_site("vpn.B\u00dcCHER.de", "sso.xn--bcher-kva.de")
    assert psl.same_site("\uff27\uff29\uff34\uff28\uff35\uff22.\uff29\uff2f", "github.io")  # a suffix: itself
    assert not psl.same_site("jdoe.\uff27\uff29\uff34\uff28\uff35\uff22.\uff29\uff2f", "other.github.io")
    assert not psl.same_site("vpn.njit.edu/x", "vpn.njit.edu/x") and not psl.same_site("a b.edu", "a b.edu")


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
        spec = importlib.util.spec_from_file_location("sso_alone", SSO)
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
