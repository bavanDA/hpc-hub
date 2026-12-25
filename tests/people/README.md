# People on a real server

HPC Hub's People window adds, locks and removes accounts on a server, as root through sudo. These tests make those
changes through the app's own calls (`hpc_hub/api/methods/people.py`) on a real server, and then look at the server
itself, as root and as the person. Nothing is mocked. `tests/core/test_people_scripts.py` and
`tests/core/test_people_safety.py` cover the scripts against fake commands, and run everywhere.

## The server

A container with the system's own sshd, sudo and account tools, on a port of 127.0.0.1 only. Every test gets a new
one. The image is built for Debian 13, Ubuntu 24.04 and Fedora.

| User | Stands for |
| --- | --- |
| jdoe | an admin whose sudo asks for no password |
| asmith | an admin whose sudo asks for a password (`pw`) |
| ndoe | an account without sudo |

## Running it

It needs Docker, or Podman through its Docker socket (`DOCKER_HOST`, with `DOCKER_BUILDKIT=0`).

```sh
HPCHUB_PEOPLE_SERVER=1 python -m pytest tests/people -v
HPCHUB_PEOPLE_SYSTEMS=debian ...                          # only that system
```

Without `HPCHUB_PEOPLE_SERVER` the tests are skipped, and they say why. They only ever connect to 127.0.0.1, with
keys and a known_hosts file of their own. The assertion that checks this must stay in front of every connection.

`.github/workflows/people-server.yml` runs them on pull requests that touch People. `app/e2e/people.mjs` goes through
the same steps in the real app's window, on the same server (`.github/workflows/e2e-desktop.yml`).
