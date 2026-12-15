import pytest

from hpc_hub.api.hub import Hub
from hpc_hub.connect.state import State
from hpc_hub.core import config


def test_chosen_clusters_keep_the_others_settings(tmp_path):
    path = tmp_path / "clusters.toml"
    app = config.AppSettings()
    assert config.first_run(app, path)  # nothing saved: ask
    every = config.load(path)
    every[1].host = "login.example.edu"  # a change to Yale
    config.save(every, path)
    app.clusters = "wulver,sdsc"
    mine = config.chosen(config.load(path), app)
    assert [c.id for c in mine] == ["wulver", "sdsc"] and not config.first_run(app, path)
    mine[0].port = 2222
    config.save_chosen(mine, path)
    back = {c.id: c for c in config.load(path)}
    assert back["wulver"].port == 2222 and back["yale"].host == "login.example.edu"  # Yale's setting survived
    assert config.chosen(config.load(path), config.AppSettings()) == config.load(path)  # empty = all


def test_use_clusters_adds_and_drops_sessions(monkeypatch):
    saved = []
    monkeypatch.setattr(config, "save_chosen", lambda c, *_: saved.append([x.id for x in c]))
    h = Hub(lambda *a: None)
    h.clusters = config.default_clusters()
    h.askpass = None
    from hpc_hub.connect.session import ClusterSession
    h.sessions = {c.id: ClusterSession(c, None, h) for c in h.clusters}
    h.use_clusters(["sdsc"])
    assert list(h.sessions) == ["sdsc"] and [c.id for c in h.clusters] == ["sdsc"] and saved[-1] == ["sdsc"]
    h.use_clusters(["sdsc", "wulver"])
    assert set(h.sessions) == {"sdsc", "wulver"}
    h.sessions["wulver"].state = State.CONNECTED
    with pytest.raises(RuntimeError, match="Disconnect"):
        h.use_clusters(["sdsc"])


def test_the_cluster_list_has_only_the_chosen_ones(monkeypatch):
    from hpc_hub.api import hub as hub_mod
    from hpc_hub.api.methods import app
    h = Hub.__new__(Hub)
    h.clusters = [c for c in config.default_clusters() if c.id == "wulver"]  # picked NJIT only on the first start
    monkeypatch.setattr(hub_mod, "_hub", h)
    assert [c["id"] for c in app.clusters()] == ["wulver"]


@pytest.fixture
def chosen(tmp_path, monkeypatch):
    from hpc_hub.api import hub as hub_mod
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "clusters.toml")
    from hpc_hub.core import credentials
    monkeypatch.setattr(credentials, "load", lambda c, k: None)  # no keyring: nothing saved
    h = Hub.__new__(Hub)
    h.clusters = config.default_clusters()
    h.use_clusters = lambda ids: setattr(h, "clusters", [c for c in config.default_clusters() if c.id in ids])
    monkeypatch.setattr(hub_mod, "_hub", h)
    return h


def test_first_start_offers_every_cluster(chosen):
    from hpc_hub.api.methods import setup
    got = setup.status()
    assert got["first_run"] and got["chosen"] == ["wulver", "yale", "sdsc", "delta"]
    yale = next(c for c in got["choices"] if c["id"] == "yale")
    assert (yale["short"], yale["org"], yale["vpn"], yale["second_factor"]) == ("Yale", "Yale", True, "duo")
    delta = next(c for c in got["choices"] if c["id"] == "delta")
    assert (delta["short"], delta["org"], delta["vpn"], delta["second_factor"]) == ("Delta", "NCSA", False, "duo")


def test_choose_keeps_known_clusters_once(chosen):
    from hpc_hub.api.methods import setup
    got = setup.choose(["sdsc", "nope", "sdsc", "wulver"])
    assert got["chosen"] == ["wulver", "sdsc"] and not got["first_run"]
    assert config.load_app(config.APP_FILE).clusters == "sdsc,wulver"
    with pytest.raises(ValueError, match="at least one"):
        setup.choose(["nope"])


# 2026-12-15, the owner: someone from another university was stuck on the welcome, their cluster isn't listed and
# Continue stays off until you pick one. Skip ends it with no cluster, and an empty list never means all of them.
def test_skip_ends_the_first_start_with_no_cluster(chosen):
    from hpc_hub.api.methods import setup
    got = setup.skip()
    assert not got["first_run"] and got["chosen"] == [] and chosen.clusters == []
    app = config.load_app(config.APP_FILE)
    assert app.clusters == config.NO_CLUSTERS
    assert config.chosen(config.load(config.CONFIG_FILE), app) == []  # the next start shows none, not all four
    assert not setup.status()["first_run"]  # and doesn't ask again


def test_no_clusters_is_never_read_as_all_of_them():
    every = config.default_clusters()
    app = config.AppSettings()
    assert config.chosen(every, app) == every  # never chose: all of them, as before
    app.clusters = config.NO_CLUSTERS
    assert config.chosen(every, app) == []
    assert config.use_ids([]) == config.NO_CLUSTERS
    assert config.use_ids([config.NO_CLUSTERS, "srv-lab-server"]) == "srv-lab-server"
