# HPC Hub on macOS, Windows and Linux (Tauri)

## Goal

One app that looks good on all three systems. The screens are rebuilt as a web UI in Tauri; the Python logic stays.

## Shape

    app/src/         React + TypeScript screens (Vite, Tailwind, lucide icons)
    app/src-tauri/   Tauri shell (Rust): the window, the Python backend as a child process, terminals (PTY)
    hpc_hub/         Python logic, unchanged where possible
    hpc_hub/api/     JSON-RPC over stdin/stdout: the UI calls methods, the backend sends events

- **Calls:** the UI sends `{"method": "jobs.list", "params": {...}}`; Python answers. Long work runs on threads.
- **Events:** session state, logs, transfer progress and Duo prompts are pushed as notifications.
- **Terminals:** xterm.js in the UI, a real PTY in Rust running `ssh` (ConPTY on Windows).
- **PDFs:** PDF.js (already web). **Editor:** CodeMirror 6. **Sign-in pages:** a Tauri webview window.
- **Packaging:** the Python backend is frozen with PyInstaller per system. GitHub Actions builds `.dmg`,
  `.msi`, `.AppImage`, `.deb` and `.rpm`, and runs the tests on all three systems.

## What changes per system

| Piece | Linux | macOS | Windows |
|---|---|---|---|
| Secrets | `keyring` (Secret Service) | `keyring` (Keychain) | `keyring` (Credential Manager) |
| SSH | asyncssh, the closed login, in the SSH keeper | the same | the same |
| VPN | NetworkManager | openconnect with an admin helper | openconnect + wintun, admin |

## How a feature is built

Each feature touches only its own files, so several can be built at once:

- **Backend:** `hpc_hub/api/methods/<feature>.py` with `@method("<feature>.<verb>")` functions (keyword params,
  plain JSON back). Every module in that folder loads by itself. Live connections: `hub().connected(cluster)`
  gives a connected `ClusterSession` (its `.ssh` runs commands), or raises "Connect to X first". Push events with
  `hub().emit(name, data)`. Reuse the logic modules (`hpc_hub/compute/jobs.py`...); don't copy them.
- **Tests:** `tests/api/test_<feature>.py`, with fakes, never real clusters.
- **Screen:** `app/src/pages/<Page>.tsx`, parts in `app/src/components/<feature>/`, types in
  `app/src/types/<feature>.ts`. Use the shared pieces in `components/ui/` (List, Row, Button, Pill,
  EmptyState, Dialog), `useToast()`, and `useCall` / `useEvent` from `hooks.ts`.
- **Demo data:** `app/src/demo/<feature>.ts` exporting `answers` (method -> result, or a function of params).
  `npm run dev` then shows the page in a plain browser with that data; screenshot it with headless Chrome.
- **Copy:** plain and short, no em or en dashes, made-up names only (jdoe, mygroup, abc123).
- **Don't** connect, disconnect, submit or cancel jobs on the real clusters while building.

## Run it (development)

    cd app && npm install && npm run tauri dev

Linux needs WebKitGTK 4.1 headers: `sudo dnf install webkit2gtk4.1-devel openssl-devel libxdo-devel librsvg2-devel`.

## Build and release

Debug builds run `python3 -m hpc_hub.api` from the repository (`HPC_HUB_PYTHON` picks another Python). Release
builds run `hpc-hub-backend`, the backend frozen with PyInstaller (`packaging/backend.spec`), which Tauri ships
next to the app as a sidecar. It needs no GTK: logins go to the keyring through `secretstorage` on Linux (the same
entries as the GTK app) and `keyring` on macOS and Windows.

Freeze the backend and try it (in a venv of its own; close the Tauri app first, they share the askpass socket):

    pip install -r packaging/requirements-backend.txt
    python packaging/build_backend.py     # writes app/src-tauri/binaries/hpc-hub-backend-<target>
    echo '{"jsonrpc":"2.0","id":1,"method":"app.version"}' | app/src-tauri/binaries/hpc-hub-backend-*
    HPC_HUB_BACKEND=$PWD/app/src-tauri/binaries/hpc-hub-backend-x86_64-unknown-linux-gnu npm run tauri dev  # in app/

Installers on this machine: `cd app && npm run tauri:release` (add `-- --bundles deb` for one kind). They land in
`app/src-tauri/target/release/bundle/`. The sidecar is only added by `packaging/tauri.release.json`, so plain
`cargo build` and `tauri dev` work without a frozen backend.

GitHub Actions:

- `test.yml`, on every pull request to `main` and on `main`; for a pull request to `dev`, `dev.yml` runs a part of it ([testing.md](../testing.md#checks-on-a-pull-request)) (`gh workflow run test.yml --ref BRANCH` for another branch): pytest and ruff, the web build, `cargo check`.
- `build.yml`, by hand only (Actions, Build, Run workflow, or `gh workflow run build.yml`): installers for Linux
  (`.AppImage`, `.deb`, `.rpm`, built on Ubuntu 22.04), macOS on Apple Silicon (`.dmg`) and Windows (`.msi`,
  `.exe`). The **Linux**, **Windows** and **macOS** checkboxes pick the systems (`-f linux=true -f windows=false`; Linux alone is the default). Download them
  from the run's page, under Artifacts (kept 14 days). Not signed yet, so macOS and Windows warn when you open them.
- **Minutes:** GitHub Pro gives 3000 a month; macOS counts 10x and Windows 2x. A test run is about 2 minutes, a
  full installer build about 110. Keep the account's Actions budget at $0 (Settings, Billing) so going over stops
  the jobs instead of charging.

## Order

Each step ships with the GTK app still working, until the Tauri app has every page.

1. Skeleton: Tauri window, Python backend over JSON-RPC, CI on all three systems. **Done**
2. Clusters: connect, Duo, compute node, VPN web sign-in, portal key, settings, health. **Done**
3. Jobs and usage. **Done**
4. Projects. **Done**
5. Files, copies and Globus. **Done**
6. Terminals. **Done**
7. Agents, VS Code, Ask all, permissions. **Done**
8. Experimental: LaTeX (with PDF viewer), skills, scheduled agents. **Done**
9. macOS: Keychain (done, through `keyring`), VPN (openconnect needs an admin helper), first test on a Mac.
10. Windows. **Backend and terminals done, not yet run on a real Windows machine.**
    - SSH: `core/ssh_async.py`, which `core/ssh.new_master` picks on every system since 2026-12-19 (Linux and macOS
      used OpenSSH's ControlMaster before; `HPC_HUB_SSH=openssh` still picks that one, for the tests' OpenSSH
      stand-in; see "The closed login" below). One asyncssh connection per cluster: your keys in
      `%USERPROFILE%\.ssh` (`~/.ssh`) and the agent, then keyboard-interactive or password, answered by the
      session's own questions (password, Duo push, code); only keys in known_hosts (a new server's key is shown
      first); keepalives every 15 s.
      Quick commands use shells kept open on it (the fastshell protocol), the rest channels of their own;
      `forward()` is asyncssh port forwarding. Code that starts `ssh.argv()` or `copy_argv()` itself (uploads,
      saves, transfers, salloc) gets `core/ssh_bridge.py`, which runs the command, or an SFTP copy, on that
      connection through a loopback socket guarded by a secret in the environment (`hpc-hub-backend --ssh-bridge`
      when frozen).
    - Terminals: there `argv(tty=True)` is `["hpc-hub-channel", cluster, command]`, and
      `components/terminals/pty.ts` opens it with `terminals.open_channel` (a PTY channel on the connection;
      `terminals.write`, `resize`, `close`; output as `term-data` and `term-exit` events) instead of Rust's PTY.
    - Folders: `%LOCALAPPDATA%\HPC Hub` (runtime), `%APPDATA%\HPC Hub\logs` and `\web`. No askpass socket:
      asyncssh asks the session directly. The owner, 0700 and SO_PEERCRED checks stay on Unix.
    - CI: `test.yml` runs pytest on windows-latest for pull requests and by hand. `tests/conftest.py` leaves
      out the gtk tests (no PyGObject) and skips the posix ones (their stand-in cluster is the local bash).
      The asyncssh tests log in to an SSH server inside the test process (`tests/fake_sshd.py`).
    - Still to do:
      - On a real machine: a first login (Duo push, and a code cluster), tmux terminals, uploads, downloads,
        transfers, VS Code links; that no console window flashes when the hidden backend starts the bridge; how
        slow the bridge starts from the one-file frozen backend.
      - Encrypted keys that are not in the agent are skipped (OpenSSH would ask for the passphrase).
      - Settings stay in `~\.config\hpc-hub` (`core/config.py`); `%APPDATA%` would be more usual.
      - The in-app VPN sign-in window can't fill your login there (`sso.rs` reads the askpass socket).
      - VPN: openconnect with wintun, as admin.
11. Remove the GTK screens, once the Tauri app has been used for real on Linux.

## The closed login (Linux, macOS and Windows)

Until 2026-12-19 Linux and macOS signed in with an OpenSSH ControlMaster per cluster (`core/ssh.py` `SshMaster`):
a socket, `cm-<cluster>` in the runtime folder (`$XDG_RUNTIME_DIR/hpc-hub`, or `/tmp/hpc-hub-<uid>/hpc-hub`, 0700
and yours). Other people on the computer (root aside) couldn't reach it, but any program running as you could:
`ssh -S <socket> -O check x`, then `ssh -S <socket> cluster command`, `-O forward` and `scp -o ControlPath=...`
ran on the cluster with your login, never asked for a password or Duo, and left no trace in HPC Hub.

Every system now signs in as Windows did: one asyncssh connection per cluster, in the SSH keeper
(`core/ssh_keeper.py`), a process of HPC Hub's own that outlives app restarts, updates and quick fixes as the
ControlMaster did. Nothing on disk leads to it:

- The keeper's control port (127.0.0.1) answers only its 256-bit token, which the backend hands it on a pipe and
  keeps in the system's keyring (Keychain, Secret Service, Credential Manager), never in a file, an argument or the
  environment. `ssh-keeper.json` holds only its pid and port.
- Commands HPC Hub starts as local programs (`ssh.argv()`, `copy_argv()`: saves, uploads, downloads, transfers,
  salloc, the CPU monitor) go through `core/ssh_bridge.py`. Each bridge process gets a token of its own in its
  environment (`ssh_bridge.env_for`, `one_time`): made with the bridge's token, good for one connection within two
  minutes. Every other program HPC Hub starts
  gets `clean_env()`.
- Terminals are PTY channels the backend streams (`terminals.open_channel`), not a local ssh. Port forwards
  (VS Code and desktop links) are asyncssh's, on 127.0.0.1, as OpenSSH's `-O forward` was. They, the key
  page's proxy, the Desktop's viewer bridge, the keeper and the bridge refuse other users' programs
  (`core/loopback.py` looks up the connection's owner).
- At start the backend ends the ControlMasters an older HPC Hub left running and removes their sockets
  (`ssh.close_old_masters`): you sign in once more after the update.

What it doesn't stop: a program running as you that sets out to steal the login can still read the keeper's token
from an unlocked Secret Service or Credential Manager (macOS's Keychain asks you before another program reads it),
or attach a debugger to HPC Hub. That takes an attack aimed at HPC Hub; before, one `ssh -S` did it. Forwarded ports
on 127.0.0.1 are open to your own programs only: Linux reads the connection's owner in /proc/net/tcp, macOS asks
lsof, Windows GetExtendedTcpTable and the process's token (`core/loopback.py`).

Differences from OpenSSH that remain: asyncssh reads `~/.ssh/config` but ignores the options it doesn't know
(`ControlMaster`, `ControlPath`, `UseKeychain`, ...); it checks `~/.ssh/known_hosts` and the computer's
`/etc/ssh/ssh_known_hosts` (not the `known_hosts2` files; a new server's key is added to yours once you trust it, `new_host_key.py`), then the
supported clusters' own keys HPC Hub comes with (`clusters/host_keys.py`: one of those hosts showing another key is
refused, never trusted on first use; Yale's Bouchet still is, until its keys are added); and a key with a passphrase
that isn't in your SSH agent is skipped instead of asked for. The phone's key goes into `authorized_keys` with
`restrict,pty,port-forwarding` (`core/ssh_keys.py`).
