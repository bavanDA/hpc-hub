"""The server engine (hpc_hub/engine) against the fake cluster's real sshd, password, Duo and Slurm: the way its user
has it, with the real command in a terminal. tests/engine has the rest, on a stand-in."""

import sys

import pytest

from . import fake

if sys.platform.startswith("linux"):
    from tests.engine.helpers import Server


@pytest.fixture
def server(cluster, tmp_path):
    if not sys.platform.startswith("linux"):
        pytest.skip("the engine is for Linux servers")
    made = Server(tmp_path / "h", cluster.port)
    yield made
    made.ends()


def answered(cluster) -> list[str]:
    return [line for line in cluster.pushes() if line.split()[1:2] == ["jdoe"]]


def test_connect_run_close_the_terminal_run_again_disconnect(cluster, server):
    before = len(answered(cluster))
    who = server.signs_in(fake.PASSWORD)
    who.sees("Connected to Wulver (NJIT).", 120)
    now = server.wulver()
    assert (now["host"], now["port"], now["connected"]) == ("127.0.0.1", cluster.port, True)

    assert server("run", "wulver", "id -un; hostname -s").stdout == "jdoe\nlogin1\n"
    who.closes_the_terminal()
    assert server("run", "wulver", "--", "printf", "%s|", "a b", "$HOME").stdout == "a b|$HOME|"
    got = server("run", "wulver", "echo no >&2; exit 5")
    assert (got.returncode, got.stdout, got.stderr) == (5, "", "no\n")
    pushes = answered(cluster)[before:]
    assert len(pushes) == 1 and pushes[0].split()[2:] == ["1", "approved"]  # one sign-in, one push

    assert server("disconnect", "wulver").returncode == 0
    assert server("status", "wulver").returncode == 3
    assert server("run", "wulver", "true").returncode == 255
    assert len(answered(cluster)) == before + 1


def test_a_job_is_submitted_through_the_engine(cluster, server):
    who = server.signs_in(fake.PASSWORD)
    who.sees("Connected to Wulver (NJIT).", 120)
    got = server("run", "wulver", "bash -lc \"sbatch --parsable -q standard --mem=1G --time=00:10:00 "
                 "--wrap='sleep 60'\"")
    assert got.returncode == 0, got.stderr
    assert cluster.wait_state(got.stdout.strip().split(";")[0], "PENDING", "RUNNING")
