# Contributing to HPC Hub

Thank you for your interest in HPC Hub. This guide explains how to set up a development environment, make a change and
get it merged.

- [Ways to contribute](#ways-to-contribute)
- [Development setup](#development-setup)
- [Project structure](#project-structure)
- [Branches](#branches)
- [Pull requests](#pull-requests)
- [Review a pull request to main](#review-a-pull-request-to-main)
- [Coding guidelines](#coding-guidelines)
- [Add a cluster](#add-a-cluster)
- [Documentation](#documentation)

## Ways to contribute

| Contribution | Where to start |
| --- | --- |
| Report a bug | Open an [issue](https://github.com/bavanDA/hpc-hub/issues) with your HPC Hub version, your system and the steps to reproduce it |
| Fix a bug | Pick an [issue](https://github.com/bavanDA/hpc-hub/issues) and comment on it, so that two people don't work on the same one |
| Add a feature | Open an issue first, to agree on the idea before you write code |
| Add a cluster | See [Add a cluster](#add-a-cluster). It takes one Python file |
| Improve the user guides | Edit the Markdown files in `wiki/docs` |
| Report a vulnerability | Follow [SECURITY.md](SECURITY.md). Never open a public issue for it |

Everyone who takes part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Development setup

### Requirements

| Tool | Version | Needed for |
| --- | --- | --- |
| Python | 3.12 | Backend and its tests |
| Node.js | 22 | Desktop and phone screens |
| Rust | stable | Desktop window |
| tmux, OpenSSH, rsync | any recent version | Backend tests on Linux and macOS |

The desktop window also needs Tauri's system libraries. See
[Tauri's prerequisites](https://v2.tauri.app/start/prerequisites/) for your system. On macOS, the backend tests need
GNU tools as well:

```sh
brew install tmux coreutils findutils gnu-sed grep gnu-tar util-linux rsync
```

### Backend

```sh
git clone https://github.com/bavanDA/hpc-hub.git
cd hpc-hub
python3.12 -m venv .venv
.venv/bin/pip install -r packaging/requirements-test.txt
.venv/bin/python -m pytest -q tests/projects    # a quick check that the setup works
```

On Windows, use `.venv\Scripts\python` and `.venv\Scripts\pip`.

### Desktop app

```sh
cd app
npm ci
npm run tauri dev
```

This opens the app with the backend from your checkout.

## Project structure

| Folder | Contents |
| --- | --- |
| `app/src/` | Desktop screens: React and TypeScript |
| `app/src-tauri/` | Desktop window: Tauri and Rust |
| `app/vpn-helper/` | VPN helper for Windows and macOS: Rust |
| `mobile/` | Android app. It reuses the screens in `app/src/` |
| `hpc_hub/` | Python backend. The apps talk to it over JSON-RPC |
| `tests/` | Backend tests, in the same folders as `hpc_hub/` |
| `bin/` | Small programs that ssh and openconnect start |
| `packaging/` | Release builds and locked dependencies |
| `wiki/docs/` | User guides |

The backend has one folder per feature:

| Folder | Feature |
| --- | --- |
| `api/` | JSON-RPC server, with one module per feature in `methods/` |
| `core/` | Settings, keyring, SSH and other parts that every feature uses |
| `clusters/` | Built-in clusters |
| `connect/` | VPN, sign-in and Duo |
| `compute/` | Slurm, compute nodes, jobs and usage |
| `files/`, `globus/` | Files, copies and Globus transfers |
| `code/`, `latex/`, `pdf/` | Code editor, Papers and PDF tools |
| `agents/`, `multirun/` | AI agents, chats, permissions and runs on several clusters |
| `terminals/`, `projects/`, `backup/` | Terminals, project folders and backups |

A typical change touches three places: the feature's folder in `hpc_hub/`, its methods in `hpc_hub/api/methods/`, and
its screens in `app/src/components/`.

## Branches

| | `dev` | `main` |
| --- | --- | --- |
| Contains | New work that passed its checks | Work that people also tested by hand. Every release is built from it |
| Gets pull requests from | Your branch or fork | `dev` |
| Tests on the pull request | Code style, screen tests and the backend tests that the change needs, on Linux. The real app also runs on Windows | Every test on every system |
| Approval | Not required | One reviewer, after the manual tests |

Every test also runs on `dev` each night.

## Pull requests

1. **Create a branch** from `dev` in your fork. When you make the fork, untick **Copy the `main` branch only**, or the
   fork has no `dev`.
2. **Make one change.** Small pull requests are tested, reviewed and merged much faster than large ones. Send
   unrelated changes separately.
3. **Add tests.** A bug fix needs a test that fails without the fix. A feature needs tests for its normal use and for
   its errors.
4. **Run the checks** for the part you changed:

   ```sh
   .venv/bin/ruff check hpc_hub tests packaging
   .venv/bin/python -m pytest -q tests/files           # the folder you changed

   cd app
   npx tsc -b && npm run lint && npm test
   ```

5. **Let GitHub run every test in your fork**, and fix what is red. See
   [Run the tests in your fork](docs/testing.md#run-the-tests-in-your-fork).
6. **Open the pull request to `dev`** when the checks in your fork are green. Start the title with `New:` for a
   feature or `Fix:` for a bug fix. In the description, write one line for each change that a user would notice, and
   say how you tested it:

   ```text
   Fix: Files showed an empty folder after the connection came back

   Fix: Files reads the folder again when the connection comes back
   Tested: new test in tests/files, and by hand on Linux
   ```

7. **Follow the checks.** They run again on the pull request. When one is red, open its log, fix the cause and push
   again. [docs/testing.md](docs/testing.md) describes every check and how to run it yourself.

A maintainer reviews the pull request and merges it into `dev` when its checks are green and the code scan reports
nothing new. It reaches `main`, and then a release, with the next pull request from `dev` to `main`.

### Checklist

- [ ] The pull request goes to `dev` and contains one change
- [ ] New code has tests, and the tests of the changed part pass
- [ ] The title and each line of the description start with `New:` or `Fix:`
- [ ] Texts that users see are in `hpc_hub/locales/en.json`
- [ ] No real user names, passwords, host names of people or personal paths, also not in tests

## Review a pull request to main

A pull request from `dev` to `main` collects the changes since the last one. Its description has three parts: what
changed, the version of HPC Hub Dev to test, and a list of points to test by hand.

1. Install [HPC Hub Dev](README.md#development), or update it. It runs beside your installed HPC Hub.
2. Test each point on the list. Write a comment for anything that is wrong or confusing, with a screenshot if you can.
3. Approve the pull request when every point works.

GitHub merges it when every test has passed and a reviewer has approved it. A new commit needs a new approval. Nobody
can skip these rules, including the maintainers.

## Coding guidelines

**General**

- Keep one responsibility per file. Split a file that grows beyond about 300 lines.
- Keep lines within 120 characters.
- Write a comment only to explain why something is done.

**Backend**

- Run commands on a cluster through `SshMaster.run`, and quote every path with `shlex.quote`.
- Never swallow an error silently. An `except` that does nothing needs a `# quiet: <reason>` comment.
- Check names that go into paths or commands with a full match, not with a pattern that ends in `$`.
- Cover code that parses output or builds commands with tests. Shared stand-ins are in `tests/helpers.py`.

**Screens**

- Put each feature in its own folder in `app/src/components/`.
- Use short, plain sentences in the interface, without em or en dashes.

Several of these rules have tests of their own, so a violation shows up as a failed check that names the file and line.

## Add a cluster

Each built-in cluster is one file in `hpc_hub/clusters/`.

1. Copy the existing cluster that signs in the same way as yours: password and Duo, SSH key, or authenticator code.
2. Change `cluster()`: the name, login host, VPN and default node sizes.
3. Fill in `SITE` with what your cluster does differently. `hpc_hub/clusters/site.py` lists the options. Leave out the
   rest.
4. Add the file to `ALL` in `hpc_hub/clusters/__init__.py`.
5. Run the tests and open a pull request.

## Documentation

The user guides are Markdown files in `wiki/docs`. To see your changes at `http://127.0.0.1:8000` while you edit:

```sh
.venv/bin/pip install -r wiki/requirements.txt
.venv/bin/mkdocs serve -f wiki/mkdocs.yml
```

Before you open a pull request, check the links:

```sh
.venv/bin/mkdocs build -f wiki/mkdocs.yml --strict
```

Maintainers find the release process in [docs/releasing.md](docs/releasing.md).
