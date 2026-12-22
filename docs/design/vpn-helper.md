# VPN on Windows and macOS: openconnect and a one-time helper

On Linux, NetworkManager runs the tunnel for the user (connect/vpn.py). Windows and macOS have nothing like it:
making a tunnel needs admin rights. So:

1. **Sign-in runs as you**, as on Linux: `openconnect --authenticate` (password and Duo), or the in-app web
   sign-in for SAML gateways (vpn_sso.py). The result is a session cookie, the server's certificate pin and the
   host. openconnect ships inside the app (`<resources>/vpn/`).
2. **A small helper runs the tunnel as admin**: a Windows service or a macOS launchd daemon. It only starts and
   stops `openconnect --cookie-on-stdin` for gateways it was told about at install time.
3. **It is installed once**, the first time you choose **VPN only** (or connect without HPC Hub's own VPN, below):
   the app asks, then Windows (UAC) or macOS (password) asks for permission once. An app update with a newer
   helper asks again. **Not now** means VPN only doesn't connect this time; nothing else changes.

## HPC Hub's own VPN (Windows, macOS and Linux)

The helper needs an administrator once, and a Windows account that isn't one can't install it at all. So HPC Hub
also has a VPN of its own, as on the phone (docs/design/android.md), in connect/vpn_local.py. Connecting a cluster
**always** uses it (2026-12-02, owner: "why is it optional? make it enable always"; there is no Settings switch
any more, and a choice an older HPC Hub saved in app.toml is not read). Only when this copy of HPC Hub lacks its
programs (an old or partial install) does connecting fall back to the system's VPN, and the log says why.

**VPN only** is for the computer's other programs, which HPC Hub's own VPN doesn't carry, so it always uses the
system's VPN: the helper on Windows and macOS, NetworkManager's on Linux.

How it works:

- `openconnect --script-tun --script "hpc-hub-vpn-tunnel -L <port>:<cluster>:22 -k 30 --pid-file <file>"` runs
  as you. Nothing is installed and the computer's network is untouched.
- macOS's openconnect has `--script-tun` as it is (the tunnel is a socket, `VPNFD`). Upstream has it only on Linux
  and macOS.
  `packaging/vpn/openconnect-windows-script-tun.patch` adds it on Windows: the script gets the tunnel as a
  message-mode named pipe (its name in `VPNPIPE`), one IP packet per message. openconnect checks that the program
  it started is the one that opened the pipe. When the pipe closes, openconnect logs out and exits, so HPC Hub
  stops the tunnel by ending the forwarder.
- `hpc-hub-vpn-tunnel` (app/vpn-helper/src/tunnel_proxy) is a TCP/IP stack of its own (smoltcp). It forwards
  127.0.0.1:port to the cluster's SSH port, and looks names up with the VPN's DNS. HPC Hub's SSH dials that port
  (core/tunnels.py; OpenSSH with HostName=127.0.0.1 and the cluster's HostKeyAlias), so terminals, files, jobs
  and agents all work. Only your own programs may use those ports: each connection's owner is looked up once
  when it is accepted (Linux: /proc/net/tcp; macOS: lsof, at most 2 seconds; Windows: GetExtendedTcpTable and
  the process's user), the same check as core/loopback.py, and anyone else's, or one whose owner can't be
  found, is closed before anything is forwarded (src/tunnel_proxy/owner.rs).
- Linux uses it too (2026-12-01): NetworkManager's VPN signs out whenever the laptop sleeps, so every
  wake meant Duo. This one stays: openconnect gets back in with its sign-in (`--reconnect-timeout` 1 hour), the
  SSH login through it goes on, and closing HPC Hub leaves it up for the next one. Only the tunnel ships with the
  Linux app; openconnect is the computer's. Other programs on the computer don't use this VPN.
- tests/connect/test_vpn_local.py runs it end to end against a make-believe AnyConnect server and cluster: on
  Linux with the system's openconnect, and in the Windows and macOS builds with the shipped ones.

## Files

| | Windows | macOS |
|---|---|---|
| Helper, openconnect, scripts (admin-owned copy) | `<Program Files>\HPC Hub VPN\` (`FOLDERID_ProgramFiles`) | `/Library/Application Support/HPC Hub VPN/` |
| Service | `HpcHubVpn` (LocalSystem, automatic) | `/Library/LaunchDaemons/org.hpchub.vpn.plist` (root, RunAtLoad, KeepAlive) |
| Where the app talks to it | named pipe `\\.\pipe\hpc-hub-vpn` | Unix socket `/var/run/hpc-hub-vpn.sock` |
| Config (admin-only) | `config.json` in the install folder | `config.json` in the install folder |

Inside the install folder: `hpc-hub-vpn-helper[.exe]`, `openconnect/` (the copy of `<resources>/vpn/openconnect/`:
the openconnect program, its libraries, `vpnc-script` (macOS) or `vpnc-script-win.js` + `wintun.dll` (Windows),
and our wrapper `hpchub-script.sh` / `hpchub-script.js`), and `config.json`.

The helper never runs anything from a folder the user can write: install copies everything into the admin-owned
folder, and the service runs only that copy.

The app's folder is one its user can change (a per-user install on Windows), while install runs as admin. So
install copies only the files the helper was built with: the release build fills `app/src-tauri/vpn/openconnect` first and
builds the helper with `HPCHUB_VPN_BUNDLE=../src-tauri/vpn/openconnect`, and `build.rs` builds in the path, SHA-256
and executable bit of each file there. Install reads each one once, checks its SHA-256 and writes those same
bytes; any difference, a missing file or a helper built without the list (tests, local builds) and it installs
nothing, before stopping the old service. Files not on the list (the tunnel program beside the helper) are not
copied. `hpc-hub-vpn-helper verify --from <resources/vpn>` runs the same check and changes nothing; the release
build runs it on the folder it built from and, on macOS, on the signed app's copy.

### Running the helper as admin

The helper program itself is in the same folder, so the elevated step never runs it from there
(`hpc_hub/connect/vpn_helper.py` `run_elevated`, for `install` and for Reset's `uninstall`):

- **What is elevated is the system's own program, by absolute path.** Windows: `ShellExecuteEx "runas"` of
  `<System32>\cmd.exe /d /v:off /s /c "..."`, System32 from `GetSystemDirectoryW` (not `%SystemRoot%`). The UAC
  prompt shows "Windows Command Processor", verified publisher Microsoft Windows; the app says so before it asks,
  and tells you to say No to anything else (a prompt saying "Unknown publisher" is not HPC Hub's). macOS:
  `/usr/bin/osascript` `do shell script ... with administrator privileges`, running `/usr/bin/env -i /bin/sh -c`.
  One elevated step runs at a time, so HPC Hub never shows a second prompt while one is open. It waits up to 5
  minutes. On macOS that includes the prompt, so an osascript still there then is not killed (its prompt could
  outlive it): until it ends, by your password or Cancel, another setup says that one is still open and starts none.
  (HPC Hub knows only of the prompts it opened since it started.) On Windows the wait starts once the prompt is
  answered; a step that takes longer is left to itself, and until it ends another setup says so and starts none.
  A No, or no answer in that time, also stops an uninstall of HPC Hub: nothing else is removed or forgotten.
- **As admin, it copies the helper into an admin-only folder, checks the copy, and runs only the copy.** Windows:
  `md "<Program Files>\HPC Hub VPN setup.<16 random hex digits>"`, new for each run (it stops if the folder is
  there; Program Files from `SHGetKnownFolderPath(FOLDERID_ProgramFiles)`, not a typed `C:\`), then at once `icacls
  ... /inheritance:r /grant:r` Administrators and SYSTEM only (by SID), so no other account can even read it;
  `robocopy ... /MAX:67108864` copies the helper in, by its name, only if it is at most 64 MB; `certutil -hashfile
  ... SHA256` into a file there, `findstr /x` for the expected SHA-256, then that copy with the arguments, then the
  folder is deleted. Nothing else is copied before that check. The checked helper then brings the files it installs
  into the folder's own `files` (never beside itself, where it would look for its DLLs; `src/stage.rs` `bring`):
  `robocopy` with the names on its built-in list, never a whole folder, stopped after 60 seconds or at 256 MB in all.
  It reads and checks them there. A source on a network share or a device path
  (starting `\\`) is refused. macOS: `mktemp -d` under `/Library/Application Support` (root's, 0700), `head -c
  67108864` of the helper into it, `shasum -a 256`, compare, `chmod 0700`, run, and a trap deletes the folder on
  exit (a bigger file is cut short, so its SHA-256 differs). A helper that isn't a file is not read, and reading it
  stops after a minute; the helper refuses to install from anything that isn't a file too. The bytes checked are the
  bytes run: only an administrator can change the copy between the check and the start. A different copy exits 90
  and nothing runs; the app then says the helper isn't the one it was built with. 91: the copy couldn't be made. The
  app says which it was: you said No, the copy failed, the setup failed, or it didn't finish in 5 minutes. (osascript
  puts the exit code at the end of its message, so it is read before a long message is cut.)
- **The line arrives whole.** cmd.exe takes 8191 characters; HPC Hub sends at most 8000 and says so when a setup needs
  more. A test on GitHub's Windows runner sends the real line, once with a long user name and folder and once as long
  as HPC Hub ever sends, through the same `ShellExecuteEx "runas"`, and compares the arguments that came out.
- **A setup that is stopped part way** (a shutdown) leaves its folder, which only an administrator can remove. The next
  setup removes it, and so do `uninstall`, and `clean` when no helper is installed (`src/stage.rs` `clean`): only
  a folder with a run's exact name, in Program Files or `/Library/Application Support` (where only an administrator
  can make one), holding nothing but a setup's files (macOS: also root's alone), not changed in the last 2 minutes and
  whose helper isn't running; a link or junction is neither followed nor removed. Reset HPC Hub asks for permission
  for this only when there is such a folder and its question said so; when the question came without it, they stay.
- **The expected SHA-256 is part of the backend, outside what a quick fix replaces.** The release build writes the
  helper's SHA-256 into `packaging/backend_pins.py` (`packaging/pin_vpn_helper.py`) after building the helper and
  before freezing the backend, and checks the helper in the finished app (`--check`). It is a top-level module
  frozen into the backend's own archive (a hidden import, not a data file under `_MEIPASS`), imported by
  `packaging/backend.py` before a quick fix goes on the path (`hpc_hub/core/fixload.py`);
  `vpn_helper.built_in_sha256` reads it only from `sys.modules`. A quick fix's zip is never packed with a
  `backend_pins` (`packaging/quick_fix.py`), is not unpacked with anything in `py/` but `hpc_hub/`
  (`hpc_hub/core/quickfix.py` `unpack`), and is not loaded with one (`fixload.read_checked`): the backend then runs
  its built-in version. It is empty in the source, and the app then sets up nothing (a helper built from source has no
  file list either). The app checks the shipped copy first too, so a changed one fails before any prompt.
- **Nothing the user's environment names is used.** cmd.exe runs with `/d` (no AutoRun), `/v:off`, no `%` (a path
  with `%` or `"` is refused) and no pipe (a pipe starts `%COMSPEC%`); every program is a cmd built-in or a full
  System32 path. On macOS, osascript is started with a fixed environment (`PATH` only), so the root shell it starts
  reads nothing of the user's, and `env -i` empties the rest before the script runs. The helper itself takes
  `icacls.exe` and PowerShell (for the DNS rules) from `GetSystemDirectoryW` too, and its own folder from
  `FOLDERID_ProgramFiles`. It is built with `+crt-static`, so the admin copy loads no `VCRUNTIME140.dll` from a
  folder on the PATH; the build checks its imports against a list of Windows' own (`packaging/pe_imports.py
  --system-only`).
- **Uninstalling HPC Hub** (the NSIS hook) runs only Windows' programs as admin: `cmd.exe /d` with `sc.exe stop`,
  `sc.exe delete HpcHubVpn` and `rd /s /q "$PROGRAMFILES64\HPC Hub VPN"`, and a leftover
  `HPC Hub VPN setup.<run>` folder too, also when the helper isn't installed (then only if there is one).
- Once set up, the service and the daemon run only the copy in the admin-only install folder; nothing from the
  app's folder runs as admin again until the next setup, which goes through the same check.

What this does not cover:

- **The trust root is the app's own files.** The expected SHA-256 is in the frozen backend, which is in the app's
  folder. Installed per user (the Windows `-setup.exe`, the default; the Mac app in /Applications, which your own
  account can change), any program running as you can replace the backend, or the whole app, before it starts,
  and with it the SHA-256 it checks against; it can also show a permission prompt of its own. What the check
  closes is a swap of the helper file alone, at any moment, including while the prompt is open. A per-user install
  can't be fully protected from programs that run as the same user.
- **Installed for everyone** (the Windows `.msi`, in Program Files), the backend and the helper are, at rest, files
  only an administrator can change, so a program running as you can't replace them, or the SHA-256 the backend
  checks against, before the app starts. That is the safer install for anyone who has an administrator, and the
  wiki says so. It does not protect what runs as you once it runs: a program running as you can still change the
  running app (inject code into its process, or drive its window), the onefile backend unpacks itself into your
  `%TEMP%\_MEI...` folder at each start (a program running as you can change those files while it runs), and a
  quick fix's `py/` lives in your profile (checked against its signed zip at each start, but changeable after).
  Those can show a prompt of their own; the check above still means the helper that runs as admin is the one this
  build pinned, whatever asked for it. The Windows setup stays per user:
  Tauri's "both" mode would make every administrator approve a prompt for each install and update, even of a
  per-user copy, and would run each downloaded update elevated. Accounts without an administrator keep working.
- Updating an install for everyone runs the downloaded update (checked against the update key first) as admin from
  your temporary folder, as any per-machine updater does.
- No paid code-signing certificate: the setup and the `.msi` still show "Unknown publisher"; the helper's own
  setup prompt names Microsoft's cmd.exe instead.

## config.json

```json
{"version": 1,
 "users": ["S-1-5-21-...-1001"],            // Windows SIDs, or macOS uids as strings, allowed to ask
 "gateways": ["vpn.njit.edu", "access.yale.edu"],
 "domains": ["njit.edu", "yale.edu"],       // DNS suffixes split DNS may name (each and the names under it)
 "pins": {"vpn.example.edu": ["pin-sha256:..."]}}  // certificate pins an administrator accepted, per gateway
```

Everything the helper trusts is written here at install time, as admin; a request can only
pick among it. The app installs with the built-in clusters' gateways and DNS suffixes plus the connecting
cluster's own. A config.json without `domains` or `pins` (an older helper's) allows no split DNS and no pins,
never everything; the app installs the helper again anyway, as an older one answers another protocol version.

## Command line

```
hpc-hub-vpn-helper install --user <uid|SID> --gateway <host> [--gateway <host>...]
                           [--domain <dns suffix>...] [--pin <host>=pin-sha256:<base64>...] --from <resources/vpn dir>
hpc-hub-vpn-helper verify --from <resources/vpn dir>                              # the files install would copy
hpc-hub-vpn-helper uninstall
hpc-hub-vpn-helper clean                                                          # folders of setups that were stopped
hpc-hub-vpn-helper serve [--socket <path>] [--config <path>] [--dir <install dir>]   # what the service runs
hpc-hub-vpn-helper --version                                                       # prints the version, exits 0
```

`install` must run as admin (the app starts a checked copy elevated, above). It copies itself and `--from` into
the install folder, writes config.json, registers the service/daemon and starts it; run again, it replaces all of
them (upgrade).
`serve` without options uses the platform paths above; tests run it on Linux with `--socket` and `--config`, and
`--dir` pointing at a folder with a fake `openconnect/openconnect`.

## Protocol

One request per connection: the client writes one JSON line, the helper answers one JSON line and closes.
Every answer has `"ok": true|false`, and `"error": "<text>"` when false.

| Request | Answer |
|---|---|
| `{"op": "version"}` | `{"ok": true, "version": "4"}` |
| `{"op": "status", "name": "<tunnel>"}` | `{"ok": true, "state": "down"\|"connecting"\|"up", "gateway": "<host>", "error": "<last failure>", "log": ["<last 30 lines>"]}` |
| `{"op": "up", "name": "<tunnel>", ...}` | `{"ok": true}` once openconnect is started; poll `status` until `up`, or `down` with an error |
| `{"op": "down", "name": "<tunnel>"}` | `{"ok": true}` once that tunnel's openconnect has stopped |

Version 2 runs several tunnels side by side, one per `name` (the app sends the cluster's id): 1 to 32 of
`a-z 0-9 -`, not starting with `-`. A name never started is `down`. At most 8 run at once. Version 3 takes DNS
suffixes and certificate pins only from config.json (below). Version 4 refuses an `up` without the server's whole
certificate pin, whether or not config.json has it.

`up` fields: `name`, `url` (the gateway, `https://host[/path]`), `cookie`, `servercert` (`pin-sha256:...`, never
empty: the sign-in's pin, used as described below), `useragent`,
`protocol` (`anyconnect`, `gp`, `nc`, `pulse`, `f5`, `fortinet`, `array`), `resolve` (`host:ip`, may be empty),
`routes` (list of CIDRs; empty: the routes the server pushes) and `domains` (list of DNS domains for split DNS).

`servercert` is the sign-in's pin, and the helper passes it to openconnect only when config.json `pins` has it
for that gateway. Otherwise openconnect checks the certificate against the certificate authorities itself (the
system's on Windows, `openconnect/cert.pem` in the install folder on macOS), whatever `resolve` says. When openconnect
can't check a gateway's certificate by itself (Windows' store lacks a root it fills in only when first needed,
as at sign-in), the tunnel goes down with openconnect's `--servercert pin-sha256:...` line; when that pin is the
sign-in's, the app asks and installs the helper again with `--pin <host>=<pin>`. A refused DNS domain of the
connecting cluster also makes the app ask and install again, as an unknown built-in server does.

The helper refuses (`ok: false`) when: the caller is not in `users` (macOS: the socket's peer uid; Windows: the
pipe's client SID); the url's host is not in `gateways` (case-insensitive) or the scheme is not https; any string
has a newline or NUL, or is over 8 KB; a route is not a CIDR, or is all of IPv4 or IPv6 (`/0`: send no routes for
a full tunnel); a domain is not two or more labels of `[A-Za-z0-9-]` (none empty, so no `.`, `..` or bare `edu`),
or is not one of config.json `domains` or a name under one; `resolve`'s address is loopback, unspecified,
link-local, broadcast or multicast; the name is not a tunnel name; 8 other tunnels are running. `up` for a name that is running stops that one first; other names
keep running.

It runs, from the install folder, with the cookie on stdin:

```
openconnect --protocol <p> --useragent <ua> [--servercert <recorded pin>] [--cafile <dir>/openconnect/cert.pem]
            --cookie-on-stdin --non-inter --script <wrapper> [--resolve <host:ip>] <url>
```

with environment `HPCHUB_ROUTES="<cidr> <cidr>..."` and `HPCHUB_DOMAINS="<d> <d>..."` (both may be empty), and
`HPCHUB_TAG=<name>`, which openconnect passes on to the script. The wrapper sets `CISCO_SPLIT_INC` / `CISCO_SPLIT_INC_<n>_ADDR` /
`_MASK` / `_MASKLEN` from `HPCHUB_ROUTES` (only when it isn't empty) and `CISCO_SPLIT_DNS` from `HPCHUB_DOMAINS`,
then runs the real vpnc-script. State becomes `up` when openconnect prints a line starting `Configured as` (or the
script runs with `reason=connect`), and `down` with the last error line when openconnect exits.

`down` stops openconnect politely first (SIGINT on macOS, so vpnc-script removes routes and DNS; on Windows the
best that works), then kills it after 5 seconds.

## Several tunnels

Each tunnel is its own openconnect with its own interface: macOS picks the next free `utunN`, and openconnect on
Windows names its Wintun adapter after the VPN server. Routes stay apart because the app sends each cluster's
own split routes (`HPCHUB_ROUTES`), so no tunnel takes the default route.

DNS is the part the stock scripts get wrong for two tunnels: vpnc-script on macOS rewrites `/etc/resolv.conf` and
the main network's DNS servers (and sets them back to "Empty" when it ends), and vpnc-script-win.js puts the VPN's
DNS servers on its adapter, where Windows sends every lookup. So when `HPCHUB_DOMAINS` has domains, the wrapper
sends only those names to the VPN's DNS servers and keeps the stock script away from DNS:

| | On `connect` | Then vpnc-script sees |
|---|---|---|
| macOS | `/etc/resolver/<domain>` per domain: `# hpc-hub <name>` then `nameserver <ip>` lines (a file there that isn't ours is left alone) | no `INTERNAL_IP4_DNS`, `INTERNAL_IP6_DNS` or `CISCO_DEF_DOMAIN`: system DNS untouched |
| Windows | `Add-DnsClientNrptRule -Namespace '.<domain>','<domain>' -NameServers <ips> -Comment 'hpc-hub <name>'` | empty `INTERNAL_IP4_DNS`: the adapter gets no DNS servers |

The helper removes them, not the scripts, so a killed openconnect leaves nothing behind: a tunnel's when its
openconnect exits (before its state turns `down`, so a new `up` never loses fresh rules), and every marked one
when the helper starts (src/dns.rs). Without domains the stock behaviour stays (all DNS through the VPN), and the
app then asks before starting a second VPN (`vpn_helper.side_by_side`).
