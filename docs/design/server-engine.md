# The server engine: HPC Hub's connection without a window

One person rents a small Linux server that stays on. They sign in to a cluster once from a terminal there, close
their laptop, and programs on the server (an AI agent such as Claude Code) go on using the connection. The engine is
the part of HPC Hub that holds it: the same Python code as the app (`hpc_hub/connect`, `hpc_hub/core`,
`hpc_hub/api/hub.py`), with a command line in place of the window.

## What it does

    hpc-hub-engine connect wulver          # VPN, password, Duo; asks in the terminal
    hpc-hub-engine status --json
    hpc-hub-engine run wulver 'squeue -u $USER | head'
    hpc-hub-engine run wulver -- ls -l 'my folder'
    hpc-hub-engine log wulver
    hpc-hub-engine disconnect wulver
    hpc-hub-engine stop

The name isn't `hpchub`: HPC Hub puts a command of that name on the clusters, for agents that work there.

| File | Job |
| --- | --- |
| `hpc_hub/engine/cli.py` | The commands a person or an agent types |
| `hpc_hub/engine/terminal.py` | Questions and answers in the terminal |
| `hpc_hub/engine/client.py` | Talks to the engine, and starts it when it isn't running |
| `hpc_hub/engine/place.py` | Where the socket is, and whether it outlives a logout |
| `hpc_hub/engine/serve.py` | The long-running process: the lock, the connection checks, the end |
| `hpc_hub/engine/listen.py` | The Unix socket and who may use it |
| `hpc_hub/engine/calls.py` | What the engine does for each command |
| `hpc_hub/engine/hub.py` | The app's `Hub`, with a terminal where the window was |
| `packaging/install-engine.sh` | The installer for Ubuntu and Debian |

## How it works

1. `connect` starts the engine when it isn't running: through its systemd user service when that is installed, else
   as a process of its own. The engine takes the app's lock (`core/single.py`).
2. The command sends its request over a Unix socket. The sign-in is `ClusterSession.connect`, as in the app. Its
   questions go back over the same connection to the terminal that asked, and only there.
3. The terminal can close after that. If it closes during the sign-in, the sign-in stops.
4. `run` uses the open SSH login. Each command gets a session of its own on the login node.
   A line is sent once at most, whatever comes back. The app's own commands are repeated when Slurm turns up late.
   `run` keeps the first 8 MB of each output, because it is held in memory until the command ends.
5. The app's connection check runs every 30 seconds. A connection that dropped is used again only if the login from
   before still answers (`api/reconnect.py`). The engine never starts a sign-in, so it never sends a Duo push nobody asked for.
6. When the engine ends, it closes the logins and the VPN. After a restart of the engine or of the server nothing is
   connected, and a person signs in again.

## Decisions

- **HPC Hub's own VPN, or none.** It is openconnect, run as you, with `hpc-hub-vpn-tunnel` (see vpn-helper.md). It
  needs no root, NetworkManager or polkit, and leaves the server's network alone, so it can't cut off the SSH
  session a person came in with. The app falls back to NetworkManager when the programs are missing. The engine
  refuses and names what to install.
- **The login lives in the engine's own process**, not in the SSH keeper. The keeper lets a login outlive the app's
  window, and keeps its token in the keyring, which a server seldom has. The engine has no window to outlive.
- **The app's lock is the engine's lock.** On one computer either the app or the engine runs. The other one says so.
- **The engine lets go of a password once the sign-in ends**, right or wrong. The app keeps it in memory until it
  quits, but here agents of the same user run beside it for days. No object of the engine holds it any more, and the
  open login has no way to answer a question. Python can't wipe memory, so freed copies may stay there until it is
  used again. That is why the process can't be read, traced or dumped by other programs of yours.
  `connect --remember` saves it in the system's keyring. Without a keyring that is refused, and there is no file in
  its place. The user name is kept, as the app keeps it.
- **No node is requested**, whatever the settings say. A node costs service units, so agents ask Slurm for what they
  need with `run`. The engine doesn't take up, wait for or cancel a node request either: it belongs to the app on
  another computer.
- **Exit codes say whether a command may be repeated.** ssh answers 255 both when nothing was sent and when the
  connection broke halfway. An agent that repeats the second kind may submit a job twice. So `run` has 253 (not sent,
  safe to repeat), 254 (may have run, check first) and 124 (not finished in time, may still run). A command whose
  session didn't open in time, or broke before it opened, never went out: that is 253. A command can have these codes
  of its own. Then the line on stderr that starts with `hpc-hub-engine:` is missing. 253 comes only when the engine
  said outright that nothing was sent, or never got the command. Every other error is 254.
- **Only clusters that take a password.** One that takes SSH keys only is left out, with a message.
- **One engine at a time is started or stopped.** The command that does it holds a lock file, so a second terminal
  waits for the first and then finds the engine.
- **One argument is a shell line, several are one command.** `run wulver 'a | b'` goes to the cluster's shell as it
  is. `run wulver -- a 'b c'` is quoted with `shlex`, so each argument arrives as it was typed.
- **Installed from the release's .deb, without installing it.** The .deb holds the backend and the VPN's tunnel, and
  also asks for GTK and WebKit. The installer checks its SHA-256 and takes only those two programs, into your home
  folder. It turns lingering on where the server allows that, and says so. The program unpacks itself for each
  command, there and not in `/tmp`, which servers clean.

## A VPN that signs in on a web page

NJIT's and Yale's VPNs sign in on a web page (SAML), which needs a browser, and a server has none. Typing the password
into that page by program is not an option: it would break with each change of the page and get around the
university's own checks. What is left is the browser of the computer you sit at. There are two ways:

**The page comes back by itself.** AnyConnect can sign in with a browser outside the client. The last page then sends
the browser to port 29786 on `localhost`, where openconnect 9 waits for it. You forward that port from your laptop:

1. openconnect starts the "browser" it was given, which here is HPC Hub's askpass helper. The link goes over the
   engine's own socket to the terminal that is signing in, with the line to type on the laptop:
   `ssh -N -o ExitOnForwardFailure=yes -L "29786:[::1]:29786" YOU@THIS-SERVER`. The address is `[::1]` because
   openconnect listens there only, and `localhost` can mean 127.0.0.1 on a server.
2. You open the link on your laptop and sign in, within 5 minutes.
3. The last page reaches openconnect through your SSH login. Nothing is copied.

The VPN server decides whether this works: it must offer the external browser for your group. A Cisco ASA needs a
version and a setting for it. Many offer the embedded browser only.

**You copy the token.** This is what happens when the VPN server offers only the embedded browser, when the port can't
be had (someone else signs in just then, or IPv6 is off), or with `connect --paste`. It is also the usual way when
other people have accounts on the server, unless you say `--forward`. The engine counts an account when `/etc/passwd`
gives it a number from 1000 and a shell to sign in with. Accounts that come over the network aren't all in that file.
When yours isn't, the engine takes it that there are others. Each time the engine picks this way, it says why:

1. The engine asks the VPN server for the sign-in page, as the app does (`connect/vpn_sso.py`), and prints its link.
2. You open it on your laptop, check the address, and sign in with Duo.
3. The last page sets a cookie, a one-time token. You copy its value from the browser's developer tools and paste it
   in the terminal, where it isn't shown. The engine names the site and the cookie.

openconnect older than 9 doesn't know the option for a browser of one's own, so Ubuntu 24.04 or Debian 12 is the
oldest that works here.

This has been tested with stand-ins for the VPN server only (`tests/vpnlab`). A real one may tie the token to the
address that opened the page. On a network that reaches the cluster without the VPN, none of this is needed.

## Threat model

- **Other people on the same server.** The socket is in a folder only you can enter (mode 700, checked at each
  start), and each side checks the other's user id (`SO_PEERCRED`) before it says anything. The engine opens no
  network port. The VPN's tunnel program listens on 127.0.0.1 and refuses connections of other users, as in the app.
- **openconnect's port during a web sign-in.** While you sign in on the page, openconnect listens on port 29786 of
  the server itself, and anyone on the server can reach it. The sign-in's link is an argument of the program that
  openconnect starts as its browser, so for a moment they can see it in the list of processes. The token that comes to
  the port is encrypted for that openconnect, so they can't read it. But they can:
  - make the sign-in fail or wait, because openconnect ends at a bad request and serves one connection at a time;
  - use the link to finish the sign-in with an account of their own, if the VPN server allows that. The VPN is then
    open under their account. The SSH login that follows still checks the cluster's host key and your password;
  - take the port after a sign-in that failed, and answer your browser through your `ssh` command.

  openconnect has no option that changes this. So when other people have accounts on the server, the engine takes the
  way of `--paste`, which shows no link in the list of processes and waits on no port. When a sign-in fails, the engine
  tells you to close the page and stop the `ssh` command.
- **Root on the server** can read anything there, also a password as it is typed. Use a server you trust.
- **Programs running as you** can use the connection: that is what the engine is for. Any of them can run commands on
  the cluster as you while it is connected. Run on the server only what you would run on the cluster. They can't get
  the password from the engine: it lets go of it, and neither the engine nor the terminal's process can be traced or
  dumped by programs of yours. A program that runs as you can still change what your shell starts, so this only
  protects against one that looks around, not against one that attacks you.
- **What the cluster or the VPN server sends** to the terminal as messages or questions is shown without control
  characters. The output of `run` is given as it is, like that of `ssh`.
- **Logs** hold what the app's hold, and never an answer you typed. Commands given to `run` are not logged, because
  they may hold secrets.

## What this version doesn't do

- `run` gives its output when the command ends, as text. It reads no input and has no terminal, and a command that is
  given up may go on on the cluster.
- No web page, no port forwarding, no file copy, no compute node held open.
- No resending of a Duo push: stop with Ctrl+C and connect again.
- Linux on x86_64 only, as the release is built for that.
