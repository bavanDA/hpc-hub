"""A cluster's settings dialog. Every field is checked so nothing can become a command, and a change with any
error saves nothing."""

import copy
import re
import shlex
from dataclasses import fields, replace

from ...agents.catalog import AGENTS, BY_ID
from ...compute import slurm_args
from ...connect import chrome_window
from ...connect.vpn import split_errors
from ...core.config import VPN_PROTOCOLS, ComputeProfile
from ...core.text import t
from ..hub import hub
from ..server import method
from .app import cluster_json

FACTORS = ("duo", "code")
TARGETS = ("desktop", "browser")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
HOST = re.compile(r"[A-Za-z0-9.-]*")
GATEWAY = re.compile(r"(https://)?[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~/+-]*)?")
NAME = re.compile(r"[A-Za-z0-9_.-]+")
GROUP = re.compile(r"[A-Za-z0-9 _.-]*")
NAME_LIMIT = 60  # a server's name: it goes on its card
NUMBERS = {"cpus": (1, 512), "mem_gb": (1, 4096), "gpus": (0, 16)}
TOP = {"host", "port", "second_factor", "duo_answer", "request_node_on_connect", "ask_node", "reuse_running_job",
       "vpn", "profile", "vscode", *BY_ID}
# a server you added: its name too; never a VPN or a second step (it signs in with its key only)
SERVER_TOP = (TOP - {"vpn", "second_factor", "duo_answer"}) | {"name"}
VPN = {"enabled", "gateway", "protocol", "useragent", "authgroup", "same_login_as_ssh", "split_tunnel", "domains",
       "routes", "browser"}
VSCODE = {"setup", "command", "workdir", "open_links", "open_in", "ask", "compute"}


def _joined(errors: list[str]) -> str:
    """The errors as one message, "a. b. c", each keeping its key (one glued with ". " would lose them)."""
    said = errors[-1]
    for error in reversed(errors[:-1]):
        said = t("backend.settings.errors", first=error, rest=said)
    return said


def _known(changes, allowed: set[str], where: str) -> dict:
    if not isinstance(changes, dict):
        raise ValueError(t("backend.settings.mustBeSettings", label=where))
    unknown = set(changes) - allowed
    if unknown:
        names = ", ".join(sorted(unknown))
        if where:
            raise ValueError(t("backend.settings.cantChangeIn", names=names, where=where))
        raise ValueError(t("backend.settings.cantChange", names=names))
    return changes


def _text(v, label: str, limit: int = 500) -> str:
    if not isinstance(v, str):
        raise ValueError(t("backend.settings.mustBeText", label=label))
    if CONTROL.search(v):
        raise ValueError(t("backend.settings.mustBeOneLine", label=label))
    v = v.strip()
    if len(v) > limit:
        raise ValueError(t("backend.settings.tooLong", label=label))
    return v


def _bool(v, label: str) -> bool:
    if not isinstance(v, bool):
        raise ValueError(t("backend.settings.mustBeOnOff", label=label))
    return v


def _int(v, label: str, low: int, high: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise ValueError(t("backend.settings.mustBeNumber", label=label, low=low, high=high))
    return v


def _match(v, label: str, pattern: re.Pattern, limit: int = 200) -> str:
    v = _text(v, label, limit)
    if v and not pattern.fullmatch(v):
        raise ValueError(t("backend.settings.badCharacters", label=label))
    return v


def _profile(p: ComputeProfile, changes, label: str) -> ComputeProfile:
    _known(changes, {f.name for f in fields(ComputeProfile)}, label)
    clean = {}
    for k, v in changes.items():
        part = t("backend.settings.fieldOf", label=label, field=k)
        clean[k] = _int(v, part, *NUMBERS[k]) if k in NUMBERS else _text(v, part)
    p = replace(p, **clean)
    errors = slurm_args.validate(p)
    if not errors and any(not a.startswith("-") for a in shlex.split(p.extra_args)):
        # salloc would run a word that is not an option as a command
        errors.append(t("backend.settings.extraArgsOptions"))
    if errors:
        raise ValueError(t("backend.settings.fieldErrors", label=label, errors=_joined(errors)))
    return p


def _vpn(v, changes, windows: list[str]) -> None:
    _known(changes, VPN, "VPN")
    for k, x in changes.items():
        if k in ("enabled", "same_login_as_ssh", "split_tunnel"):
            setattr(v, k, _bool(x, t("backend.settings.vpnField", field=k)))
        elif k == "gateway":
            v.gateway = _match(x, t("backend.settings.labels.vpnGateway"), GATEWAY)
        elif k == "protocol":
            v.protocol = _choice(x, VPN_PROTOCOLS, t("backend.settings.noProtocol", protocol=str(x)))
        elif k == "useragent":
            v.useragent = _text(x, t("backend.settings.labels.userAgent"), 200)
        elif k == "authgroup":
            v.authgroup = _match(x, t("backend.settings.labels.vpnGroup"), GROUP, 100)
        elif k in ("domains", "routes"):
            setattr(v, k, " ".join(_text(x, t("backend.settings.vpnField", field=k), 1000).split()))
        elif k == "browser":
            name = _text(x, t("backend.settings.labels.signInWith"), 100)
            if name and name != v.browser and name not in windows:
                raise ValueError(t("backend.settings.cantSignInWith", name=name))
            v.browser = name


def _agent(a, agent_id: str, changes) -> None:
    agent = BY_ID[agent_id]
    options = {o.key: o for o in agent.options}
    _known(changes, {"new_node", "remote", "workdir", *options}, agent.name)
    for k, x in changes.items():
        if k in ("new_node", "remote"):
            setattr(a, k, _bool(x, t("backend.settings.agentField", agent=agent.name, field=k)))
        elif k == "workdir":
            a.workdir = _text(x, t("backend.settings.agentFolder", agent=agent.name)) or "~"
        elif x and x == options[k].blank:  # "auto": the first choice, kept as ""
            setattr(a, k, "")
        elif not isinstance(x, str) or not options[k].accepts(x):
            raise ValueError(t("backend.settings.agentCantBe", agent=agent.name, option=options[k].label, value=str(x)))
        else:
            setattr(a, k, x)


def _vscode(v, changes) -> None:
    _known(changes, VSCODE, "VS Code")
    for k, x in changes.items():
        if k == "compute":
            v.compute = _profile(v.compute, x, t("backend.settings.labels.vscodeJob"))
        elif k == "open_links":
            v.open_links = _bool(x, t("backend.settings.labels.openAutomatically"))
        elif k == "ask":
            v.ask = _bool(x, t("backend.settings.labels.askEveryTime"))
        elif k == "open_in":
            if x not in TARGETS:
                raise ValueError(t("backend.settings.vscodeCantOpenIn", target=str(x)))
            v.open_in = x
        else:
            setattr(v, k, _text(x, t("backend.settings.vscodeField", field=k), 1000))
    v.workdir = v.workdir or "~"


def _choice(x, choices, error: str):
    if x not in choices:
        raise ValueError(error)
    return x


def _field(c, k: str, x, windows: list[str]) -> None:
    """Check one top-level change and set it on c."""
    if k == "name":  # a server's (SERVER_TOP)
        c.name = _text(x, t("backend.servers.labels.name"), NAME_LIMIT)
        if not c.name:
            raise ValueError(t("backend.servers.nameEmpty"))
    elif k == "host":
        label = t("backend.settings.labels.loginHost")
        host = _text(x, label).rpartition("@")[2]  # user@ is the login's
        if c.is_server:
            if not host:
                raise ValueError(t("backend.servers.addressEmpty"))
            from .servers import check_host  # as strict as when it was added
            c.host = check_host(host)
        else:
            c.host = _match(host, label, HOST)
    elif k == "port":
        c.port = _int(x, t("backend.settings.labels.sshPort"), 1, 65535)
    elif k == "second_factor":
        c.second_factor = _choice(x, FACTORS, t("backend.settings.noSecondStep", step=str(x)))
    elif k == "duo_answer":
        c.duo_answer = _match(x, t("backend.settings.labels.duoAnswer"), NAME, 20) or "push"
    elif k in ("request_node_on_connect", "ask_node", "reuse_running_job"):
        setattr(c, k, _bool(x, k))
    elif k == "vpn":
        _vpn(c.vpn, x, windows)
    elif k == "profile":
        c.profile = _profile(c.profile, x, t("backend.settings.labels.computeNode"))
    elif k == "vscode":
        _vscode(c.vscode, x)
    else:
        _agent(getattr(c, k), k, x)


def apply(cfg, changes: dict, windows: list[str]):
    """A checked copy of cfg with the changes; ValueError (and cfg untouched) at the first problem. windows: the
    sign-in windows besides the app's own (our Chrome window, where there is Chrome)."""
    _known(changes, SERVER_TOP if cfg.is_server else TOP, "")
    c = copy.deepcopy(cfg)
    for k, x in changes.items():
        _field(c, k, x, windows)
    if not c.vscode.command:
        raise ValueError(t("backend.settings.vscodeCommandEmpty"))
    if c.vpn.enabled and not c.vpn.gateway:
        raise ValueError(t("backend.settings.vpnGatewayEmpty"))
    errors = split_errors(c)
    if errors:
        raise ValueError(_joined(errors))
    return c


@method("cluster_settings.get")
def get(cluster: str) -> dict:
    """The cluster's settings, whether our Chrome window is there to sign in with, and each agent's options (no
    secrets)."""
    cfg = hub().session(cluster).cfg
    return {"cluster": cluster_json(cfg), "protocols": VPN_PROTOCOLS,
            "chrome_window": {"value": chrome_window.CHOICE, "offered": chrome_window.available()},
            "agents": [{"id": a.id, "name": a.name, "remote_label": a.remote_label, "remote_hint": a.remote_hint,
                        "options": [{"key": o.key, "label": o.label, "choices": [list(c) for c in o.choices]}
                                    for o in a.options]} for a in AGENTS]}


@method("cluster_settings.save")
def save(cluster: str, changes: dict) -> dict:
    """Check every change, then save them all; answers the cluster's settings."""
    cfg = hub().session(cluster).cfg
    new = apply(cfg, changes, [chrome_window.CHOICE] if chrome_window.available() else [])
    if cfg.is_server:  # another name or address: still its own
        from .servers import unique
        unique(new.name, new.host, new.port, cfg.id)
    for f in fields(cfg):  # the session keeps this same object
        setattr(cfg, f.name, getattr(new, f.name))
    hub().save_clusters()
    return cluster_json(cfg)
