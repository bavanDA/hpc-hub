"""The fake cluster as tests see it: commands in its containers (as root or as one of its people), the Duo
stand-in's switches and its log, and a clean queue between tests. compose.yml says what runs where."""

import hashlib
import os
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).parent
COMPOSE = HERE / "compose.yml"
PROJECT = "hpchub-fake-cluster"
PASSWORD = "pw"  # every made-up person's (image/Dockerfile)
PEOPLE = ("jdoe", "asmith", "kdoe", "cdoe", "mdoe", "ndoe")
DUO_DIR = "/var/lib/fakeduo"
ACTIVE = "PENDING,RUNNING,CONFIGURING,COMPLETING,SUSPENDED,REQUEUED"


def docker() -> list[str]:
    return ["docker", "compose", "-f", str(COMPOSE), "-p", PROJECT]


def host_key() -> str:
    """The login node's host key, the same on every run: made from a fixed seed, so it is no secret, and a known_hosts
    that has it never sees it change when the image is built again. The tests keep theirs under tmp_path
    (conftest.sessions); an ssh you type yourself to 127.0.0.1:2222 keeps it in your own."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    seed = hashlib.sha256(b"hpc-hub fake cluster login host key").digest()
    key = Ed25519PrivateKey.from_private_bytes(seed)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                             serialization.NoEncryption()).decode()


@dataclass
class Cluster:
    port: int
    host: str = "127.0.0.1"
    timings: dict[str, float] = field(default_factory=dict)  # what tests measured, printed at the end

    def sh(self, command: str, service: str = "login", user: str = "root", timeout: float = 120,
           check: bool = True) -> subprocess.CompletedProcess:
        """command in a login shell (Slurm on its PATH) in that container, as user."""
        argv = [*docker(), "exec", "-T", "-u", user, service, "bash", "-lc", command]
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        if check and res.returncode != 0:
            raise AssertionError(f"{service} as {user}: {command}\nexit {res.returncode}\n{res.stdout}\n{res.stderr}")
        return res

    def as_user(self, user: str, command: str, **kwargs) -> subprocess.CompletedProcess:
        return self.sh(command, user=user, **kwargs)

    def sbatch(self, user: str, *options: str, wrap: str = "sleep 300") -> str:
        """A job someone submits by hand (not HPC Hub): its id."""
        opts = " ".join(shlex.quote(o) for o in options)
        out = self.as_user(user, f"cd ~ && sbatch --parsable {opts} --wrap={shlex.quote(wrap)}").stdout
        return out.strip().split(";")[0]

    def state(self, job: str) -> str:
        """The state Slurm still holds for the job (an ended one too, for MinJobAge); "" once it let the job go.
        -t all: squeue -j alone leaves out ended jobs on Slurm 26 (seen on the first CI run)."""
        return self.sh(f"squeue -h -t all -j {int(job)} -o %T 2>/dev/null; true").stdout.strip()

    def job(self, job: str) -> dict[str, str]:
        """scontrol show job, as fields (empty once Slurm has let it go)."""
        from hpc_hub.compute.jobs import parse_details
        return parse_details(self.sh(f"scontrol show job {int(job)} 2>/dev/null; true").stdout)

    def sacct_state(self, job: str) -> str:
        return self.sh(f"sacct -n -X -P -j {int(job)} -o State 2>/dev/null | head -n 1").stdout.strip()

    def wait_state(self, job: str, *states: str, seconds: float = 90) -> str:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            now = self.state(job)
            if now in states:
                return now
            time.sleep(0.5)
        raise AssertionError(f"job {job} is {self.state(job)!r}, not {states} after {seconds} s")

    def queue(self, user: str = "") -> list[str]:
        who = f"-u {user}" if user else ""
        return self.sh(f"squeue -h {who} -t {ACTIVE} -o %i").stdout.split()

    def clean(self) -> None:
        """No job of anyone left, the Duo stand-in back to approving, no maintenance, nodes as they started."""
        if self.queue():
            self.sh("; ".join(f"scancel --quiet -u {p}" for p in PEOPLE) + "; true")
            end = time.monotonic() + 60
            while self.queue() and time.monotonic() < end:
                time.sleep(0.5)
        self.sh(f"rm -f {DUO_DIR}/mode {DUO_DIR}/maintenance {DUO_DIR}/banner")
        self.sh("scontrol update nodename=c1,c2,g1 state=resume 2>/dev/null; "
                "scontrol show reservation -o | grep -o 'ReservationName=[^ ]*' | cut -d= -f2 | "
                "xargs -r -I{} scontrol delete reservationname={}; true")

    def duo(self, mode: str = "approve") -> None:
        self.sh(f"echo {shlex.quote(mode)} > {DUO_DIR}/mode")

    def pushes(self) -> list[str]:
        """The Duo stand-in's answers so far: "<time> <user> <answer> <result>" each."""
        return self.sh(f"cat {DUO_DIR}/pushes.log").stdout.splitlines()

    def authorize(self, user: str, public_line: str) -> None:
        self.as_user(user, f"echo {shlex.quote(public_line)} >> ~/.ssh/authorized_keys")

    def note(self, name: str, value: float) -> None:
        self.timings[name] = value


def available() -> str:
    """Why the fake cluster can't run here, or "" when it can."""
    if os.environ.get("HPCHUB_FAKE_CLUSTER", "") not in ("1", "up"):
        return "the fake cluster runs with HPCHUB_FAKE_CLUSTER=1 (Docker); see tests/cluster/README.md"
    try:
        res = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return f"no Docker here: {e}"
    return "" if res.returncode == 0 else f"no docker compose here: {res.stderr.strip()[:200]}"


def start(port: int) -> None:
    env = {**os.environ, "HPCHUB_FC_PORT": str(port), "HPCHUB_FC_HOST_KEY": host_key()}
    subprocess.run([*docker(), "up", "-d", "--wait", "--wait-timeout", "300"], check=True, env=env, timeout=1800)


def ready(cluster: Cluster, seconds: float = 300) -> None:
    """Every node registered (c3 drained, c4 down), accounting answering, sshd on the login node."""
    end = time.monotonic() + seconds
    last = ""
    while time.monotonic() < end:
        res = cluster.sh("sinfo -h -N -o '%N %t' | sort -u; sacctmgr -nP show user jdoe format=defaultaccount",
                         check=False, timeout=30)
        last = res.stdout + res.stderr
        states = dict(line.split() for line in res.stdout.splitlines() if len(line.split()) == 2)
        if (all(states.get(n) == "idle" for n in ("c1", "c2", "g1")) and states.get("c3", "").startswith("drain")
                and states.get("c4", "").startswith("down") and "lab" in res.stdout):
            return
        time.sleep(2)
    raise AssertionError(f"the fake cluster never got ready:\n{last}")


def logs() -> str:
    res = subprocess.run([*docker(), "logs", "--no-color", "--tail", "200"], capture_output=True, text=True,
                         timeout=120)
    return res.stdout + res.stderr


def stop() -> None:
    subprocess.run([*docker(), "down", "-v", "--remove-orphans"], capture_output=True, timeout=300)
