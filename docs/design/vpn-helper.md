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
  and agents all work.
- Linux uses it too (2026-12-01): NetworkManager's VPN signs out whenever the laptop sleeps, so every
  wake meant Duo. This one stays: openconnect gets back in with its sign-in (`--reconnect-timeout` 1 hour), the
  SSH login through it goes on, and closing HPC Hub leaves it up for the next one. Only the tunnel ships with the
  Linux app; openconnect is the computer's. Other programs on the computer don't use this VPN.
- tests/connect/test_vpn_local.py runs it end to end against a make-believe AnyConnect server and cluster: on
  Linux with the system's openconnect, and in the Windows and macOS builds with the shipped ones.

## Files

| | Windows | macOS |
|---|---|---|
| Helper, openconnect, scripts (admin-owned copy) | `C:\Program Files\HPC Hub VPN\` | `/Library/Application Support/HPC Hub VPN/` |
| Service | `HpcHubVpn` (LocalSystem, automatic) | `/Library/LaunchDaemons/org.hpchub.vpn.plist` (root, RunAtLoad, KeepAlive) |
| Where the app talks to it | named pipe `\\.\pipe\hpc-hub-vpn` | Unix socket `/var/run/hpc-hub-vpn.sock` |
| Config (admin-only) | `config.json` in the install folder | `config.json` in the install folder |

Inside the install folder: `hpc-hub-vpn-helper[.exe]`, `openconnect/` (the copy of `<resources>/vpn/openconnect/`:
the openconnect program, its libraries, `vpnc-script` (macOS) or `vpnc-script-win.js` + `wintun.dll` (Windows),
and our wrapper `hpchub-script.sh` / `hpchub-script.js`), and `config.json`.

The helper never runs anything from a folder the user can write: install copies everything into the admin-owned
folder, and the service runs only that copy.

The app's folder is one its user can change (a per-user install on Windows), and install runs as admin, so a
program of the user's could swap a DLL there just before the permission prompt (threat model L05). So install
copies only the files the helper was built with: the release build fills `app/src-tauri/vpn/openconnect` first and
builds the helper with `HPCHUB_VPN_BUNDLE=../src-tauri/vpn/openconnect`, and `build.rs` builds in the path, SHA-256
and executable bit of each file there. Install reads each one once, checks its SHA-256 and writes those same
bytes; any difference, a missing file or a helper built without the list (tests, local builds) and it installs
nothing, before stopping the old service. Files not on the list (the tunnel program beside the helper) are not
copied. `hpc-hub-vpn-helper verify --from <resources/vpn>` runs the same check and changes nothing; the release
build runs it on the folder it built from and, on macOS, on the signed app's copy. The helper program itself comes
from the same folder; only code-signing the Windows and macOS builds closes that part.

## config.json

```json
{"version": 1,
 "users": ["S-1-5-21-...-1001"],            // Windows SIDs, or macOS uids as strings, allowed to ask
 "gateways": ["vpn.njit.edu", "access.yale.edu"],
 "domains": ["njit.edu", "yale.edu"],       // DNS suffixes split DNS may name (each and the names under it)
 "pins": {"vpn.example.edu": ["pin-sha256:..."]}}  // certificate pins an administrator accepted, per gateway
```

Everything the helper trusts is written here at install time, as admin (threat model L04); a request can only
pick among it. The app installs with the built-in clusters' gateways and DNS suffixes plus the connecting
cluster's own. A config.json without `domains` or `pins` (an older helper's) allows no split DNS and no pins,
never everything; the app installs the helper again anyway, as protocol 3 differs from the 2 an older one answers.

## Command line

```
hpc-hub-vpn-helper install --user <uid|SID> --gateway <host> [--gateway <host>...]
                           [--domain <dns suffix>...] [--pin <host>=pin-sha256:<base64>...] --from <resources/vpn dir>
hpc-hub-vpn-helper verify --from <resources/vpn dir>                              # the files install would copy
hpc-hub-vpn-helper uninstall
hpc-hub-vpn-helper serve [--socket <path>] [--config <path>] [--dir <install dir>]   # what the service runs
hpc-hub-vpn-helper --version                                                       # prints the version, exits 0
```

`install` must run as admin (the app starts it elevated). It copies itself and `--from` into the install folder,
writes config.json, registers the service/daemon and starts it; run again, it replaces all of them (upgrade).
`serve` without options uses the platform paths above; tests run it on Linux with `--socket` and `--config`, and
`--dir` pointing at a folder with a fake `openconnect/openconnect`.

## Protocol

One request per connection: the client writes one JSON line, the helper answers one JSON line and closes.
Every answer has `"ok": true|false`, and `"error": "<text>"` when false.

| Request | Answer |
|---|---|
| `{"op": "version"}` | `{"ok": true, "version": "3"}` |
| `{"op": "status", "name": "<tunnel>"}` | `{"ok": true, "state": "down"\|"connecting"\|"up", "gateway": "<host>", "error": "<last failure>", "log": ["<last 30 lines>"]}` |
| `{"op": "up", "name": "<tunnel>", ...}` | `{"ok": true}` once openconnect is started; poll `status` until `up`, or `down` with an error |
| `{"op": "down", "name": "<tunnel>"}` | `{"ok": true}` once that tunnel's openconnect has stopped |

Version 2 runs several tunnels side by side, one per `name` (the app sends the cluster's id): 1 to 32 of
`a-z 0-9 -`, not starting with `-`. A name never started is `down`. At most 8 run at once. Version 3 takes DNS
suffixes and certificate pins only from config.json (below).

`up` fields: `name`, `url` (the gateway, `https://host[/path]`), `cookie`, `servercert` (`pin-sha256:...`), `useragent`,
`protocol` (`anyconnect`, `gp`, `nc`, `pulse`, `f5`, `fortinet`, `array`), `resolve` (`host:ip`, may be empty),
`routes` (list of CIDRs; empty: the routes the server pushes) and `domains` (list of DNS domains for split DNS).

`servercert` is the sign-in's pin, and the helper passes it to openconnect only when config.json `pins` has it
for that gateway. Otherwise openconnect checks the certificate against the certificate authorities itself (the
system's on Windows, `openconnect/cert.pem` in the install folder on macOS), so whoever asks can't send the
helper's openconnect to a server of their own with that server's pin, whatever `resolve` says. When openconnect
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
