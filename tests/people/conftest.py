"""A server of each kind for the People tests, a new one for every test. They run only with HPCHUB_PEOPLE_SERVER=1 and
Docker there (the People server workflow sets it); everywhere else they are skipped, with that reason.
HPCHUB_PEOPLE_SYSTEMS: which systems, "debian ubuntu fedora" without it."""

import itertools
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core import config, ssh
from hpc_hub.core.credentials import Login
from tests.cluster.signin import SETTLED, Recorder, wait

from . import server as srv

_ids = itertools.count(1)
SYSTEMS = os.environ.get("HPCHUB_PEOPLE_SYSTEMS", " ".join(srv.SYSTEMS)).split()


def pytest_configure(config):
    config.addinivalue_line("markers", "server_args(*args): more of docker run's options for this test's server")


@pytest.fixture(scope="session", params=SYSTEMS)
def image(request):
    why = srv.available()
    if why or sys.platform == "win32":
        pytest.skip(why or "the People tests run on Linux and macOS")
    return request.param, srv.build(request.param)


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    """keys(name): a key made for that person, its private file; the public line is next to it."""
    folder = tmp_path_factory.mktemp("keys")

    def key(name: str) -> Path:
        path = folder / name
        if not path.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"{name}@laptop", "-f", str(path)],
                           check=True, timeout=30)
        return path
    return key


def public(key: Path) -> str:
    return key.with_name(key.name + ".pub").read_text().strip()


@pytest.fixture
def server(image, keys, tmp_path, request):
    system, tag = image
    more = request.node.get_closest_marker("server_args")
    # AUDIT_WRITE: sudo writes to the audit log, as on a real server. The port is on this computer only
    name = srv.docker("run", "-d", "--rm", "--init", "--memory", "512m", "--cap-add", "AUDIT_WRITE",
                      "-p", f"{srv.LOCAL}::22", *(more.args if more else ()), tag).stdout.strip()
    try:
        address, _, port = srv.docker("port", name, "22/tcp").stdout.split()[0].rpartition(":")
        assert address == srv.LOCAL
        s = srv.Server(system, name, int(port), tmp_path / "known_hosts")
        for who in ("jdoe", "asmith", "ndoe"):
            s.authorize(who, public(keys(who)))
        end = time.monotonic() + 30
        while not s.signs_in("ndoe", keys("ndoe")):
            assert time.monotonic() < end, s.as_person("ndoe", keys("ndoe")).stderr
            time.sleep(0.2)
        yield s
    finally:
        srv.docker("rm", "-f", name, check=False)


class OneHub:
    """The app's hub with this one session in it."""

    def __init__(self, s):
        self.s, self.changes = s, 0

    def session(self, _cluster):
        return self.s

    def connected(self, _cluster):
        assert self.s.state is State.CONNECTED and self.s.cfg.host == srv.LOCAL
        return self.s

    def state_changed(self, _s):
        self.changes += 1


@pytest.fixture
def connect(server, keys, tmp_path, monkeypatch):
    """connect(user): HPC Hub signed in to the server with that person's key, as a server you added."""
    monkeypatch.setattr(ssh, "COMMON", [*ssh.COMMON, "-F", "none", "-o", "IdentityAgent=none",
                                        "-o", f"UserKnownHostsFile={server.known_hosts}"])
    askpass, made = AskpassServer(), []
    askpass.start()

    def connect(user: str = "jdoe") -> ClusterSession:
        assert server.host == srv.LOCAL, "only ever this test's own container"
        cfg = config.new_server(f"srv-people{next(_ids)}", "Lab server")
        cfg.host, cfg.port, cfg.ssh_key = server.host, server.port, str(keys(user))
        rec = Recorder()
        s = ClusterSession(cfg, askpass, rec)
        made.append(s)
        s.connect(Login(user, ""), None)
        wait(s, rec, lambda x: x.state in SETTLED)
        assert s.state is State.CONNECTED, rec.text()
        monkeypatch.setattr(hub_mod, "_hub", OneHub(s))
        return s
    yield connect
    for s in made:
        done = threading.Event()
        s.disconnect(done.set)
        done.wait(30)
    askpass.stop()


@pytest.fixture
def lab(connect):
    """The id of the server, signed in to as jdoe, whose sudo asks for no password."""
    return connect("jdoe").cfg.id
