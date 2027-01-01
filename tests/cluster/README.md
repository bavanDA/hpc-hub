# The fake cluster

Real Slurm 26.05 and a real sshd in containers. HPC Hub's backend signs in to it over SSH, as it does to Wulver, and
the tests in this folder drive it from there. Nothing in it is mocked. Each tier of tests has its own place:
`tests/compute` and `tests/connect` cover the parsing against fixtures, and this folder covers what a real Slurm and
a real login do.

## What it models

| Piece | Here | On Wulver |
| --- | --- | --- |
| Slurm | 26.05.5: slurmctld, slurmdbd with MariaDB, 4 slurmd | 26.05.4 |
| Login node | `login1`: sshd with a password, a Duo-like keyboard-interactive prompt (PAM) and keys | password + Duo |
| PATH | Slurm only in a login shell (`/etc/profile.d`) and no Node.js | the same |
| Queues | `general` (default; c1–c4), `gpu` (g1 only, 2 A100), `debug` (30 min, QoS debug only), `course` | general, gpu, debug (8 h), course, … |
| Nodes | c3 drained ("disk replaced"), c4 down ("power supply") | some always are |
| QoS | low (free), standard, debug (2 cores, 2 GB, 1 job), course, high_biglab | low, standard, debug, course, high_<group> |
| Groups | lab, biglab, an ended course group, one still running, `noalloc` (MaxSubmitJobs=0) | the same kinds |
| Billing | CPU=1, Mem=0.25G; GPU a100=16; MAX_TRES_GRES | the same |

People (password `pw` for all, and a key in each home):

| User | Groups | Stands for |
| --- | --- | --- |
| jdoe | lab (default), biglab, an ended course group | the usual user |
| asmith | lab | someone else in the group |
| kdoe | a course group that is the default, and lab | a student |
| cdoe | only an ended course group | a student after the term |
| mdoe | noalloc | someone with no allocation |
| ndoe | none at all | a login with no Slurm account |

The fake Duo reads `/var/lib/fakeduo/mode` on the login node (`approve`, `deny`, `disabled`, `silent`) and logs each
push to `/var/lib/fakeduo/pushes.log`. `/var/lib/fakeduo/maintenance` makes it refuse after the password.

## Running it

> **Warning: the nodes run as privileged containers** (slurmd needs it), so code on a branch can reach the host
> through them. Run the cluster only for code you trust. For a branch or pull request you haven't read, leave it to
> CI, where the runner is thrown away after the job.

It needs Docker with compose v2. Linux and macOS work, and on macOS the nodes are privileged containers in the
Docker VM.

```sh
docker compose -f tests/cluster/compose.yml build
HPCHUB_FAKE_CLUSTER=1 python -m pytest tests/cluster -v      # starts it, runs, stops it
HPCHUB_FC_KEEP=1 ...                                         # leave it up afterwards
HPCHUB_FAKE_CLUSTER=up ...                                   # use the one that is up already
```

Without `HPCHUB_FAKE_CLUSTER` the tests are skipped, and they say why. Port 2222 on 127.0.0.1 is the login node, and
`HPCHUB_FC_PORT` changes it. The login's host key comes from a fixed seed (`fake.host_key`), so the known_hosts entry
is the same on every run.

`.github/workflows/fake-cluster.yml` runs it on pull requests to `main` that touch `hpc_hub/compute`, `hpc_hub/connect`,
`hpc_hub/core/ssh.py` or this folder, every night on `dev` and `main`, and by hand. It keeps the image in the Actions cache, keyed on
`image/`.

## Tests

- `test_signin.py`: password and Duo with OpenSSH and asyncssh, a wrong password, a denied push, a disabled account,
  maintenance, a key, riding the open login, and a quiet reconnect.
- `test_nodes.py`: asking for a node: flags, groups, QoS, queues, GPUs, time cuts, waiting, reuse, release, an extra
  node, and commands on the node.
- `test_jobs.py`: the Jobs page's lists, billing, arrays, names, history, details and cancel.
- `test_waiting.py`: wait reasons from a real slurmctld, and maintenance reservations.
- `test_handoff.py`: an ended job's move from squeue to sacct, with the lag measured.
- `test_limits.py`: what `limits.fetch`, queue load and busy read from Slurm.
- `test_rpc.py`: the app's calls (`api/methods`) over a real sign-in.

A test marked `xfail(strict=True)` is a real bug in HPC Hub, and its reason says what the bug is. Once the bug is
fixed the test passes, the strict xfail fails, and the mark has to go.

`tests/compute/test_real_slurm.py` is the same kind of check against a real cluster. It is opt-in, and you run it by
hand from a cluster node.
