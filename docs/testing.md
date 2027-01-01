# Testing

- [Overview](#overview)
- [Cores, memory and parallel runs](#cores-memory-and-parallel-runs)
- [Run the tests in your fork](#run-the-tests-in-your-fork)
- [Test reference](#test-reference)
- [Checks on a pull request](#checks-on-a-pull-request)
- [Scheduled and release checks](#scheduled-and-release-checks)
- [Write a test](#write-a-test)
- [Fast and parallel tests](#fast-and-parallel-tests)
- [When a check fails](#when-a-check-fails)

## Overview

| Test | What it covers | Location | Tools |
| --- | --- | --- | --- |
| [Backend tests](#backend-tests) | Python code of every feature, with stand-ins for the cluster | `tests/` | pytest |
| [Screen tests](#screen-tests) | React components and TypeScript logic | `app/src/**/*.test.ts(x)` | Vitest |
| [Window tests](#window-tests) | Desktop window and VPN helper | `app/src-tauri/`, `app/vpn-helper/` | cargo test |
| [Desktop end-to-end](#desktop-end-to-end) | The real app: window, screens and backend together | `app/e2e/` | WebDriver |
| [Fake cluster](#fake-cluster) | Sign-in, nodes and jobs against a real Slurm and sshd | `tests/cluster/` | Docker, pytest |
| [VPN lab](#vpn-lab) | VPN and Duo sign-in against real VPN servers | `tests/vpnlab/` | Docker, pytest |
| [Mutation tests](#mutation-tests) | Whether the tests notice small bugs planted in the changed files | `.github/ci/mutation/` | mutmut, StrykerJS, cargo-mutants |

Choose a test's name to see what it checks, what it needs and how to run it.

These tests need no real cluster, account or password. The only exception is `tests/compute/test_real_slurm.py`, which
stays off unless you turn it on by hand on a cluster.

### Systems

| Test | Ubuntu | Fedora | Windows | macOS |
| --- | :---: | :---: | :---: | :---: |
| Backend tests | ✓ | ✓ | ✓ | ✓ |
| Screen tests | ✓ | | | |
| Window tests | ✓ | | ✓ | ✓ |
| Android app (type check only) | ✓ | | | |
| Desktop end-to-end | ✓ | | ✓ | |
| Update from the last release | | | ✓ | |
| Fake cluster | ✓ | | | |
| VPN lab | ✓ | | | |
| Mutation tests | ✓ | | | |

A test runs on every system where the system can change its result, and on one system where it can't:

- **Backend and window tests** run everywhere, because paths, programs, passwords and windows differ between systems.
  A test that can't work on a system is skipped there and gives the reason. For example, Windows skips the tests that
  need Bash or tmux.
- **Screen tests** run in a simulated browser, which is the same on every system. Running them three more times would
  find nothing new. What differs is the real window, and the desktop end-to-end test covers that.
- **Fake cluster and VPN lab** need Linux containers. The clusters run Linux as well.
- **Desktop end-to-end** has no macOS version yet, because the tool that controls the window doesn't support macOS.

## Cores, memory and parallel runs

| Test | Jobs on GitHub | Time per job | Cores in use | Memory |
| --- | --- | --- | --- | --- |
| Backend tests, Ubuntu | 4 | 3 min 30 s to 4 min | 1.4 to 2.1 of 4 | 0.9 to 1.3 GB |
| Backend tests, Fedora | 4 | 2 to 4 min | 1.6 to 3.0 of 4 | 0.9 to 1.4 GB |
| Backend tests, Windows | 3 | 2 min 30 s to 3 min 30 s | not measured | not measured |
| Backend tests, macOS | 4 | 7 min 30 s to 10 min | not measured | not measured |
| Screen tests | 1 | 42 s | 2.8 of 4 | 0.5 GB |
| Window tests | 1 per system | 2 to 3 min | not measured | up to 4.5 GB while compiling |
| Desktop end-to-end | 1 per system | 2 min 30 s to 3 min 30 s | not measured | not measured |

The backend tests run in parallel twice: GitHub divides them between several jobs, and `pytest-xdist` runs one test on
each core of a job. Many of them wait for something, such as a connection that must time out, so they don't fill every
core. The desktop end-to-end, fake cluster and VPN lab tests run one after the other, because each of them shares one
app, cluster or network.

One run of the backend, screen and window tests starts 20 jobs. GitHub gives a project only 5 macOS computers at a
time, and one run uses them all, so the macOS tests of several pull requests wait for each other.

The same tests on a Linux laptop, with a limit on the number of cores:

| Test | 1 core | 4 cores | Most memory with 4 cores |
| --- | --- | --- | --- |
| Backend: `compute`, `files`, `globus`, `pdf`, `projects` (1,118 tests) | 7 min 52 s | 1 min 51 s | 2.0 GB |
| All screen tests (9,298 tests) | 3 min 18 s | 44 s | 0.7 GB |
| VPN helper, compiled from nothing | not measured | 16 s | 1.1 GB |
| Desktop window, compiled from nothing | not measured | 1 min 47 s | 4.5 GB |

Each job has a computer of its own:

| System | Cores | Memory |
| --- | --- | --- |
| Ubuntu and Windows | 4 | 16 GB |
| macOS (Apple silicon) | 3 | 7 GB |

## Run the tests in your fork

You don't need a powerful computer. GitHub runs all tests in your own fork, free of charge for a public repository.

1. **Fork** the repository. In your fork, open the **Actions** tab and turn workflows on.
2. **Push** your branch to the fork.
3. **Open a pull request inside your fork**, from your branch to your fork's `main`. This runs every test on every
   system, and CodeQL.
4. **Fix** what is red and push again.
5. When everything is green, **open the pull request** to the `dev` branch of `bavanDA/hpc-hub`. A smaller set of
   checks runs there.

While you work, run only the tests of the part that you change:

```sh
.venv/bin/python -m pytest -q -n 4 tests/files     # backend: the feature's folder
cd app && npx vitest run src/components/files      # screens: the component's folder
```

## Test reference

To run tests on your computer, set up the project first, as described in
[CONTRIBUTING.md](../CONTRIBUTING.md#development-setup).

### Backend tests

About 5,300 test functions, which make about 10,700 tests with their variations. Each feature has its own folder:

| Folder | Test functions | What the tests check |
| --- | --- | --- |
| `agents/` | 825 | AI agents and chats: reading the chat and the screen, questions and answers, sending, permissions, agents that work alone |
| `api/` | 945 | The calls between the app and the backend for every page, including unexpected values |
| `backup/` | 129 | Backups of scratch: what is copied, filters, plans and reports |
| `code/` | 101 | Code editor: open, save, and ask an agent about a file |
| `compute/` | 300 | Slurm: nodes, jobs, queues, limits, usage, VS Code and desktops on a node |
| `connect/` | 643 | Sign-in, VPN, Duo, browser sign-in, lost connections and reconnecting |
| `core/` | 832 | Settings, passwords, SSH, quoting of commands, updates, removing private data from logs |
| `files/` | 193 | Browse, copy, upload and save. A copy is complete or the old file stays |
| `globus/` | 62 | Globus sign-in, collections and transfers |
| `latex/` | 212 | Papers: builds, errors, history, Git and SyncTeX |
| `multirun/` | 384 | Runs on several clusters: plans, watching, notices and clean-up |
| `packaging/` | 78 | Installers, locked dependencies and release files |
| `pdf/` | 48 | Read aloud and the PDF cache |
| `projects/` | 46 | Project folders, copies between clusters and templates |
| `server/` | 24 | The server that receives problem reports |
| `terminals/` | 139 | Terminals, tmux, links and history |
| `trace/` | 31 | Order of events: one click never gives two jobs or an extra Duo push, and a job is let go only when it ended |
| `test_*.py` in `tests/` | 225 | Rules for the whole project: no silent errors, no private data, safe workflows, pinned tools |

```sh
.venv/bin/python -m pytest -q tests/files                       # one feature
.venv/bin/python -m pytest -q tests/files/test_transfer.py      # one file
.venv/bin/python -m pytest -q -k "upload and not globus"        # tests by name
.venv/bin/python -m pytest -q --part 1/4                        # the first quarter of all tests
```

Add `-n 4` to run four tests at a time. Run the tests of the part you changed, and let GitHub run the rest.

### Screen tests

About 9,300 tests in 306 files. Each test file is beside the component that it checks, for example in
`app/src/components/files/`. The largest groups are:

| Folder in `app/src/components/` | Files | What the tests check |
| --- | --- | --- |
| `chat/` | 41 | Messages, questions with buttons, sending and warnings |
| `terminals/` | 36 | Tabs, panes, keys and links |
| `app/` | 34 | Navigation, updates and dialogs |
| `code/`, `latex/`, `pdf/`, `reader/` | 66 | Editors, drafts, PDF pages and read aloud |
| `clusters/`, `jobs/`, `usage/` | 41 | Sign-in, node form, job lists and usage |
| `files/`, `globus/`, `backup/`, `projects/` | 24 | File lists, copies, transfers, reminders and projects |

```sh
cd app
npx tsc -b                                  # types
npm run lint                                # code style
npm test                                    # all screen tests
npx vitest run src/components/files         # one folder
npx vitest run --maxWorkers=2               # use fewer cores
```

### Window tests

| Program | What the tests check |
| --- | --- |
| `app/src-tauri/` | Starting the backend, sign-in window, links, terminals, fonts, screen size, updates and logs |
| `app/vpn-helper/` | Installing the helper, checking its files and settings, DNS, and the tunnel |

```sh
mkdir -p app/src-tauri/vpn
(cd app && npm ci && npm run build)
(cd app/src-tauri && cargo test --locked --lib)
(cd app/vpn-helper && cargo test --locked)
```

Code for Windows or macOS is compiled and tested only on that system.

### Desktop end-to-end

| Test | What it checks |
| --- | --- |
| `smoke.mjs` | The window opens, the page loads, the backend answers, the first screens show, and the log has no errors |
| `pages.mjs` | Without a cluster: a theme, every page, every part of Settings, and what the app remembers after a reload |
| `cluster.mjs` | On Linux, with the fake cluster: sign-in with password and Duo, files, a terminal, a job, and a compute node that is asked for and released |
| `windows-upgrade.ps1` | On Windows, the new version installs over the last release while that one runs, and then starts |

`pages.mjs` and `cluster.mjs` change the app's settings, so they run only in a home folder of their own.
`app/e2e/linux.sh` sets one up, together with a hidden screen and a keyring. See
[e2e-desktop.yml](../.github/workflows/e2e-desktop.yml) for the steps.

### Fake cluster

A small cluster in containers: Slurm with its database, a login node with SSH and a stand-in for Duo, and compute nodes.

| File | Tests | What it checks |
| --- | --- | --- |
| `test_signin.py` | 13 | Password and Duo, SSH keys, refused sign-ins |
| `test_nodes.py` | 27 | Asking for a node: size, queue, group, priority, GPUs and refusals |
| `test_jobs.py` | 18 | Job lists, details, arrays, names and cancel |
| `test_waiting.py` | 12 | Why a job waits, and planned maintenance |
| `test_limits.py` | 10 | Queues, time limits, largest nodes and billing |
| `test_rpc.py` | 10 | The app's own calls over a real sign-in |
| `test_handoff.py` | 5 | A job that ends: from the queue to the history |

```sh
docker compose -f tests/cluster/compose.yml build
HPCHUB_FAKE_CLUSTER=1 .venv/bin/python -m pytest tests/cluster -v
```

> [!WARNING]
> The fake cluster uses privileged containers. Run it only with code that you trust.

[tests/cluster/README.md](../tests/cluster/README.md) describes its users, queues and options.

### VPN lab

A made-up university in containers: two VPN servers, a sign-in page, Duo, DNS and a login node.

| File | Tests | What it checks |
| --- | --- | --- |
| `test_password_duo.py` | 14 | VPN with password and Duo, then sign-in on the login node |
| `test_browser_sign_in.py` | 9 | VPN sign-in through a browser page |
| `test_faults.py` | 11 | A tunnel that carries nothing, lost Wi-Fi, an ended session, DNS that is down |
| `test_lab.py` | 4 | The lab itself works as described |

It needs Linux, Docker, openconnect and a few host names in `/etc/hosts`.
[tests/vpnlab/README.md](../tests/vpnlab/README.md) lists the steps.

### Mutation tests

These tests check the other tests. A tool changes one small thing in the code, for example `<` to `<=`, and runs the
tests that cover it. If no test fails, a test is missing. The result is a report in the job's summary. A surviving
change doesn't make the check red. An incomplete run does.

GitHub runs them for the files that a pull request changes. They are slow, so running them locally is rarely useful.

## Checks on a pull request

### To `dev`

| Check | What runs | Required |
| --- | --- | :---: |
| `dev-tests` | Code style, type checks, the screen tests, the window tests on Ubuntu, and the backend tests that the change needs | ✓ |
| CodeQL | Code scan | ✓ |
| Desktop end-to-end | When `app/`, `hpc_hub/`, `packaging/` or `tests/cluster/` changes | |
| Dependency review, PR notes | Always | |

[choose_tests.py](../.github/ci/choose_tests.py) chooses the backend tests by following the imports of the changed
files. It chooses all of them when it can't know which ones are needed, for example for a change in the settings of the
tests. To see its choice for your branch:

```sh
python .github/ci/choose_tests.py --list origin/dev HEAD    # no output means every test
```

A test that wasn't chosen can still fail, and some problems show only on Windows or macOS. The nightly run of every
test on `dev` finds those.

### To `main`

| Check | Runs when the pull request changes | Typical time | Required |
| --- | --- | --- | :---: |
| `python` (Ubuntu), code style | anything | 4 min | ✓ |
| `python-fedora` | the same | 4 min | ✓ |
| `python-windows` | the same | 3 min 30 s | ✓ |
| `python-macos` | the same | 8 to 10 min | |
| `app` (screen and window tests) | the same | 3 min | ✓ |
| `rust` (window tests on Windows and macOS) | the same | 4 min | Windows |
| `mobile` | the same | 1 min | ✓ |
| Desktop end-to-end | `app/`, `hpc_hub/`, `packaging/`, `tests/cluster/` | 4 to 9 min | |
| Fake cluster | `hpc_hub/compute/`, `hpc_hub/connect/`, `hpc_hub/core/ssh.py`, `tests/cluster/` | 14 min | |
| VPN lab | `hpc_hub/connect/`, `app/vpn-helper/`, `mobile/vpn/`, `tests/vpnlab/` | 15 min | |
| Mutation tests | Python, TypeScript or Rust code | 1 to 2 h | |
| openconnect | the scripts and patches that build openconnect | varies | |
| CodeQL | anything | 8 min | ✓ |
| Dependency review | anything | 1 min | |
| PR notes | anything. Checks the title and the description | 1 min | |

*Required* checks must pass before GitHub allows a merge. Maintainers also wait for the others that ran.

The times are those of the longest job, without the wait for a free computer. The checks run at the same time.

## Scheduled and release checks

| When | What runs |
| --- | --- |
| Push to `main` | Backend, screen and window tests on every system, CodeQL |
| Every night, on `dev` | Backend, screen and window tests on every system, desktop end-to-end, fake cluster, VPN lab |
| Every night, on `main` | Fake cluster, VPN lab |
| Every week | Mutation tests of a part of the backend, CodeQL, OpenSSF Scorecard, the openconnect build, a check for outdated tools |
| Beta or release | Backend, screen and window tests on every system. The release is published only when all of them pass |

## Write a test

- **Location.** Put a backend test in the folder of the feature: code in `hpc_hub/files/` has its tests in
  `tests/files/`. Put a screen test beside its component, as `Name.test.tsx`.
- **Name.** Say what must be true: `test_a_failed_upload_leaves_the_old_file`.
- **Bug fixes.** Write the test first and check that it fails without your fix.
- **No outside services.** Use the stand-ins in `tests/helpers.py` and `tests/conftest.py`. Tests never read or change
  the settings of the person who runs them.
- **Parallel runs.** Follow [Fast and parallel tests](#fast-and-parallel-tests).
- **Every system.** Compare paths with `Path` objects, open text files with `encoding="utf-8"`, and see the top of
  `tests/conftest.py` for tests that can't run on Windows or macOS.
- **Made-up data.** Use names such as `jdoe` and `example.edu`.

## Fast and parallel tests

Every test must give the same result alone, in any order, and at the same time as other tests. This keeps the suite
fast, because several tests can use the cores of one computer together.

**Keep tests independent**

| Do | Don't |
| --- | --- |
| Use `tmp_path` for every file | Write to a fixed path such as `/tmp/test.txt` |
| Let the system choose a port: bind to port `0`. For a port that refuses, use `closed_port` from `tests/helpers.py` | Use a fixed port number |
| Give a tmux session, socket or container a unique name | Share a name between tests |
| Set variables with `monkeypatch`, which puts them back | Change `os.environ` or a module's value directly |
| Stop each program that the test started | Stop programs by name, or leave them running |
| Create the data that the test needs | Rely on a test that ran before |

**Keep tests fast**

- Wait for a condition, and check it often. Don't sleep for a fixed time.
- Pass a short time limit to code that waits, so that a test of a timeout takes less than a second.
- Test logic with plain function calls. Start a real program only when the program itself is what you test.
- Prepare slow, read-only data once per file with `@pytest.fixture(scope="module")`.
- A test should take less than 1 second. A test that needs more than 5 seconds needs a reason in its docstring.

**Check your test**

```sh
.venv/bin/python -m pytest -q --durations=10 tests/files      # the 10 slowest tests
.venv/bin/python -m pytest -q -n 4 tests/files                # four tests at a time
```

Run the second command several times. A test that fails only there shares something with another test.

**Measure cores and memory**

On Linux, `usage.py` reports the time, the cores and the memory that a command used, similar to Slurm's `seff`:

```sh
python .github/ci/usage.py -- .venv/bin/python -m pytest -q -n 4 tests/files
```

It counts the whole computer, so close other programs first.

## When a check fails

1. Open the pull request, choose the red check and then **Details**. The end of the log names the failed test.
2. Run that test on your computer with `pytest <file>::<test>` or `npx vitest run <file>`.
3. If it passes on your computer, compare the system. The log shows whether it failed only on Windows or macOS.
4. Push the fix to the same branch. The checks start again on their own.

Don't skip a test or repeat a check until it is green. A test that fails only sometimes usually shows a real problem:
fix the test or the code, or open an issue with the link to the log.
