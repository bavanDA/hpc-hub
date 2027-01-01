"""The fake cluster's fixtures. It runs only with HPCHUB_FAKE_CLUSTER set and Docker there (the Fake cluster
workflow sets it); everywhere else these tests are skipped, with that reason.

- HPCHUB_FAKE_CLUSTER=1: build the image, start the cluster before the first test, stop it (and its volumes) after.
- HPCHUB_FAKE_CLUSTER=up: use the one already running (docker compose -f tests/cluster/compose.yml up -d), and leave
  it running: quicker while you write tests.
HPCHUB_FC_PORT: the login node's port on 127.0.0.1 (2222). HPCHUB_FC_KEEP=1: leave it running after the tests (CI
reads its daemons' logs when a test failed)."""

import itertools
import os
import sys

import pytest

from hpc_hub.core import ssh, ssh_async

from . import fake
from .signin import Sessions

_ids = itertools.count(1)


def pytest_configure(config):
    config.addinivalue_line("markers", "slow_cluster: waits for Slurm's own timers (a time limit, MinJobAge)")


@pytest.fixture(scope="session")
def fake_cluster():
    why = fake.available()
    if why or sys.platform == "win32":
        pytest.skip(why or "the fake cluster runs on Linux and macOS")
    port = int(os.environ.get("HPCHUB_FC_PORT", "2222"))
    running = os.environ["HPCHUB_FAKE_CLUSTER"] == "up"
    if not running:
        fake.start(port)
    cluster = fake.Cluster(port)
    try:
        fake.ready(cluster)
    except AssertionError:
        print(fake.logs())
        raise
    yield cluster
    if cluster.timings:
        print("\nfake cluster timings:", ", ".join(f"{k}={v:.1f}s" if isinstance(v, float) else f"{k}={v}"
                                                for k, v in sorted(cluster.timings.items())))
    if not running and os.environ.get("HPCHUB_FC_KEEP") != "1":
        fake.stop()


@pytest.fixture
def cluster(fake_cluster):
    """The cluster with an empty queue and the Duo stand-in approving, before and after the test."""
    fake_cluster.clean()
    yield fake_cluster
    fake_cluster.clean()


@pytest.fixture
def sessions(cluster, monkeypatch, tmp_path):
    """HPC Hub's sessions to the cluster, each with a cluster id of its own (so no login is picked up from another
    test), all disconnected after the test. OpenSSH keeps the login's host key in a known_hosts of the test's own,
    never in yours (~/.ssh/known_hosts)."""
    monkeypatch.setattr(ssh, "COMMON", [*ssh.COMMON, "-o", f"UserKnownHostsFile={tmp_path / 'known_hosts'}"])
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "known_hosts")  # where a key you trust is saved
    made = Sessions(cluster)
    real = made.new

    def new(user="jdoe", password=fake.PASSWORD, cid="", **cfg):
        return real(user, password, cid or f"fake{next(_ids)}", **cfg)
    made.new = new
    yield made
    made.close()
