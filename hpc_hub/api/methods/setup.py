"""Which clusters you use: asked on the first start, changed later in Settings."""

from ...core import config, settings_file
from ...core.text import t
from ..hub import hub
from ..server import method


def _choices() -> list:
    """The built-in clusters, then the servers you added."""
    return config.default_clusters() + [c for c in config.load(config.CONFIG_FILE) if c.is_server]


@method("setup.status")
def status() -> dict:
    app = config.load_app(config.APP_FILE)
    return {"first_run": config.first_run(app, config.CONFIG_FILE), "chosen": [c.id for c in hub().clusters],
            "choices": [{"id": c.id, "name": c.name, "short": c.short_name, "org": c.who, "host": c.host,
                         "vpn": c.vpn.enabled, "second_factor": c.second_factor, "kind": c.kind}
                        for c in _choices()]}


@method("setup.choose")
def choose(ids: list[str]) -> dict:
    """Use these clusters (in the order given). At least one."""
    known = [c.id for c in _choices()]
    ids = [i for i in dict.fromkeys(ids) if i in known]
    if not ids:
        raise ValueError(t("backend.connect.pickCluster"))
    hub().use_clusters(ids)
    app = config.load_app(config.APP_FILE)
    app.clusters = ",".join(ids)
    config.save_app(app, config.APP_FILE)
    return status()


@method("setup.skip")
def skip() -> dict:
    """The first start's Skip: no cluster for now, and the welcome isn't asked again. Add a server, or turn a
    cluster on in Settings, later."""
    hub().use_clusters([])
    app = config.load_app(config.APP_FILE)
    app.clusters = config.NO_CLUSTERS
    config.save_app(app, config.APP_FILE)
    return status()


@method("setup.notices")
def notices() -> list:
    """What happened to a damaged settings file (core/settings_file.py), for a note over the window: said until you
    close it, so a window that opens again still shows it."""
    return settings_file.notices()


@method("setup.notices_seen")
def notices_seen() -> None:
    settings_file.seen()
