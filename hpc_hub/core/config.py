"""Load and save clusters.toml and app.toml in ~/.config/hpc-hub. Never holds secrets."""

import os
import re
import tomllib
from dataclasses import asdict
from pathlib import Path

from ..clusters import default_clusters
from .app_settings import APPEARANCES, EXPERIMENTS, FONT_SIZE_RANGE, TEXT_SIZES, AppSettings
from .cluster_settings import (
    CHROME_WINDOW,
    LATEX_ENGINES,
    SERVER,
    TUNNEL,
    VPN_PROTOCOLS,
    AgentSettings,
    ClusterConfig,
    ComputeProfile,
    GlobusSettings,
    LatexSettings,
    Machine,
    VpnSettings,
    VsCodeSettings,
    short_time,
)
from .toml_file import CONTROL, merge, table, toml_value, write_atomic

__all__ = [
    "APPEARANCES", "APP_FILE", "CHROME_WINDOW", "CONFIG_DIR", "CONFIG_FILE", "EXPERIMENTS", "FONT_SIZE_RANGE",
    "LATEX_ENGINES", "NO_CLUSTERS", "SERVER", "SERVER_ID", "TEXT_SIZES", "TUNNEL", "VPN_PROTOCOLS",
    "AgentSettings", "AppSettings", "ClusterConfig", "ComputeProfile", "GlobusSettings", "LatexSettings", "Machine",
    "VpnSettings", "VsCodeSettings", "chosen", "default_clusters", "dumps", "first_run", "load", "load_app",
    "new_server", "remove", "save", "save_app", "save_chosen", "server_id", "short_time", "use_ids",
]

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "hpc-hub"
CONFIG_FILE = CONFIG_DIR / "clusters.toml"
APP_FILE = CONFIG_DIR / "app.toml"


# a server's id: its table name in clusters.toml, and part of file names (its log, its SSH socket)
SERVER_ID = re.compile(r"srv-[a-z0-9]+(?:-[a-z0-9]+)*")


def load(path: Path = CONFIG_FILE) -> list[ClusterConfig]:
    """The built-in clusters with your settings, then the servers you added (tables with kind = "server"; any other
    table that isn't a built-in cluster is left out, as before)."""
    clusters = default_clusters()
    if not path.exists():
        return clusters
    with open(path, "rb") as fh:
        saved = tomllib.load(fh).get("clusters", {})
    for c, default in zip(clusters, default_clusters()):
        if isinstance(saved.get(c.id), dict):
            merge(c, saved[c.id])
        _tidy(c, default)
    known = {c.id for c in clusters}
    for cid, data in saved.items():
        if (isinstance(data, dict) and data.get("kind") == SERVER and SERVER_ID.fullmatch(cid)
                and cid not in known and isinstance(data.get("name"), str) and CONTROL.sub("", data["name"]).strip()):
            server = new_server(cid, CONTROL.sub("", data["name"]))  # as merge() keeps text: one line
            merge(server, data)
            _tidy_server(server)
            clusters.append(server)
            known.add(cid)
    return clusters


def new_server(cid: str, name: str) -> ClusterConfig:
    """A server you added: its key signs in, no VPN, no Duo, no node asked for when it connects."""
    # with Slurm it works like a cluster, without asking for a node by itself: Get one shows the node's size first
    c = ClusterConfig(id=cid, name=name, kind=SERVER, request_node_on_connect=False, ask_node=True)
    _tidy_server(c)
    return c


def _tidy_server(c: ClusterConfig) -> None:
    """What a server never has, whatever its table says: a VPN, a password, a second step, a key page."""
    c.kind = SERVER
    c.name = c.name.strip()
    c.host = c.host.strip().rpartition("@")[2]
    c.vpn = VpnSettings()
    c.password_only = c.password_too = False
    c.second_factor, c.duo_answer = "duo", "push"
    c.portal = c.key_page = c.key_page_note = c.key_help = c.code_setup = ""
    c.key_login = False  # the phone gets no key for it (pairing.py leaves servers out)
    c.org = ""


def server_id(name: str, taken: set[str]) -> str:
    """"srv-lab-server" for "Lab server"; "srv-lab-server-2", -3, ... when that one is taken."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "server"
    base = f"srv-{slug}"
    cid, n = base, 2
    while cid in taken:
        cid, n = f"{base}-{n}", n + 1
    return cid


def _tidy(c: ClusterConfig, default: ClusterConfig) -> None:
    c.kind, c.slurm = "cluster", True  # a built-in cluster is never a server, whatever was saved
    c.machine = Machine()
    c.host = c.host.strip().rpartition("@")[2]  # user@ belongs in the login
    # how the cluster counts SUs is its own fact, never a choice of yours: an older save kept the old default
    # (2026-12-01: Delta's saved 1 hid its 1000, and a node still cost 8192 SU an hour after the fix)
    c.billing_per_su = default.billing_per_su
    if c.key_page_note == default.key_page_note:  # saved as plain English: the built-in words, for the app's language
        c.key_page_note = default.key_page_note
    c.vscode.command = c.vscode.command or default.vscode.command  # old configs saved an empty alias
    if c.claude.mode == "auto":  # saved before Auto was the first choice (""), so the list shows it
        c.claude.mode = ""
    if c.vpn.browser not in ("", CHROME_WINDOW):  # a Chrome profile's name, from before: the app's window
        c.vpn.browser = ""


def one_line(v):
    """v with no control character in any of its text: what HPC Hub saves in clusters.toml and app.toml comes partly
    from elsewhere (a Globus collection's name, what a server says it runs), and the settings dialog and an import
    refuse those characters (a newline in a Slurm option is a line of its own in a batch script), so a backup of
    what the app saved always imports again."""
    if isinstance(v, str):
        return CONTROL.sub("", v)
    if isinstance(v, list):
        return [one_line(x) for x in v]
    if isinstance(v, dict):
        return {k: one_line(x) for k, x in v.items()}
    return v


def dumps(clusters: list[ClusterConfig]) -> str:
    out = ["# HPC Hub settings. Passwords live in GNOME Keyring, not here.", ""]
    for c in clusters:
        data = one_line(asdict(c))
        data.pop("id")
        table(out, f"clusters.{c.id}", data)
        out.append("")
    return "\n".join(out)


def save(clusters: list[ClusterConfig], path: Path = CONFIG_FILE) -> None:
    write_atomic(path, dumps(clusters))


# app.clusters when you use none of them: Skip on the first start (2026-12-15, the owner: a cluster that isn't listed
# left you stuck there), or the last server you used removed. Never a cluster's id (a server's starts with srv-)
NO_CLUSTERS = "none"


def chosen(clusters: list[ClusterConfig], app: AppSettings) -> list[ClusterConfig]:
    """Only the clusters you said you use (all of them if you never chose, none after NO_CLUSTERS)."""
    ids = [i for i in app.clusters.split(",") if i]
    return [c for c in clusters if c.id in ids] if ids else clusters


def use_ids(ids: list[str]) -> str:
    """app.clusters for these ids: NO_CLUSTERS when there are none, so an empty list never means all of them."""
    return ",".join(i for i in ids if i and i != NO_CLUSTERS) or NO_CLUSTERS


def save_chosen(clusters: list[ClusterConfig], path: Path = CONFIG_FILE) -> None:
    """Save the clusters you use without losing the settings of those you turned off. A server not in the file yet
    (just added) goes at its end."""
    mine = {c.id: c for c in clusters}
    on_file = load(path)
    there = {c.id for c in on_file}
    save([mine.get(c.id, c) for c in on_file] + [c for c in clusters if c.id not in there and c.is_server], path)


def remove(cid: str, path: Path = CONFIG_FILE) -> None:
    """A server you removed leaves the file. The built-in clusters stay (their defaults would come back anyway)."""
    save([c for c in load(path) if not (c.id == cid and c.is_server)], path)


def first_run(app: AppSettings, path: Path = CONFIG_FILE) -> bool:
    """Nothing saved yet: time to ask which clusters you use."""
    return not path.exists() and not app.clusters


def load_app(path: Path = APP_FILE) -> AppSettings:
    app = AppSettings()
    if path.exists():
        with open(path, "rb") as fh:
            data = tomllib.load(fh).get("app", {})
        if "experimental" in data:  # one switch for all three before; saving drops it
            data = {**{k: data["experimental"] for k in EXPERIMENTS}, **data}
        merge(app, data)
    if app.appearance not in APPEARANCES:
        app.appearance = "system"
    if app.text_size not in TEXT_SIZES:
        app.text_size = "normal"
    low, high = FONT_SIZE_RANGE
    for key, usual in (("terminal_font_size", 14), ("code_font_size", 13)):  # an app.toml edited by hand
        if not low <= getattr(app, key) <= high:
            setattr(app, key, usual)
    return app


def save_app(app: AppSettings, path: Path = APP_FILE) -> None:
    lines = ["[app]"] + [f"{k} = {toml_value(v)}" for k, v in one_line(asdict(app)).items()]
    write_atomic(path, "\n".join(lines) + "\n")
