"""No test reaches the web for Tools' newest versions (conftest's _no_version_lookups_on_the_web)."""
import urllib.request

import pytest

from hpc_hub.agents import newest


def test_a_newest_version_lookup_never_opens_a_connection(monkeypatch):
    opened = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: opened.append(a) or pytest.fail("reached the web"))
    assert newest.one("uv") == ""
    assert opened == []
