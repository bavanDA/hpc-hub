# Server engine

Keep a cluster connection open on a Linux server, so programs there can use the cluster while your laptop is closed.

You sign in once from a terminal, with your password and Duo. The connection stays until you disconnect, the cluster ends it, or the server restarts. Then you sign in again.

## Before you start

You need:

- A server with Ubuntu 24.04 or Debian 12, or newer, on x86_64.
- An account of your own there, not `root`. Anyone with administrator rights on the server can read what you type.
- For a cluster behind a VPN, openconnect: `sudo apt install openconnect`

## Install

On the server, signed in as yourself:

```sh
curl -fsSL https://github.com/bavanDA/hpc-hub/releases/latest/download/install-engine.sh | sh
```

The installer turns on lingering, so that the server doesn't end your programs when you log out. Your other user services then also go on without a login. The installer tells you when it did this. If it wasn't allowed to, it asks you to type this once:

```sh
sudo loginctl enable-linger $USER
```

Run the install command again to update. Then type `hpc-hub-engine stop` and connect again.

## Connect

1. Type `hpc-hub-engine connect wulver`. The other clusters are `sdsc` and `delta`. A cluster that takes SSH keys only, such as Yale's, doesn't work with the engine.
2. Type your user name and password. The password isn't shown.
3. Approve Duo on your phone.
4. When it says **Connected**, you can close the terminal and your laptop.

To type a Duo code instead, add `--duo passcode`.

The engine lets go of the password after the sign-in. `--remember` saves it in the server's keyring. Most servers have none, and then the engine says so.

## If the VPN signs in on a web page

Some VPNs, such as NJIT's, sign in on a web page. The server has no browser, so you use the one on your own computer. The engine shows the steps for your VPN. There are two ways.

**If the engine shows an `ssh` command**, the page can come back by itself:

1. On your own computer, open another terminal and type that command, with the name and address you use for the server. It looks like `ssh -N -o ExitOnForwardFailure=yes -L "29786:[::1]:29786" you@your-server`.
2. Open the link that the engine shows. Check that the page is your university's, and sign in within 5 minutes.
3. The sign-in goes on in the first terminal. You can stop the `ssh` command then.

If you can't forward a port, press Ctrl+C and connect again with `--paste`. If the sign-in fails, close the page and stop the `ssh` command before you try again.

**If the engine asks for a cookie**, you copy it:

1. Open the link that the engine shows. Check that the page is your university's, and sign in.
2. On the last page, open the browser's developer tools with F12.
3. Under **Application** or **Storage**, open **Cookies** and then the site that the engine names. Copy the value of the cookie that it names.
4. Paste it in the terminal. It isn't shown.

**On a server that other people use**, choose the cookie. While the page is open, others on the server can disturb the way with the `ssh` command: they can make the sign-in fail, or finish it with an account of their own. Nobody can read your token or your password that way. When the engine finds other people's accounts on the server, it takes the cookie by itself and says so. It doesn't find every account, so add `--paste` to be sure. If you trust everyone there, or the other account is your own, add `--forward`.

!!! warning

    This has been tested with a stand-in VPN only. A university's VPN may refuse it. On a network that reaches the cluster without the VPN, you don't need it.

## Use the connection

```sh
hpc-hub-engine run wulver 'squeue -u $USER | head'
hpc-hub-engine run wulver -- ls -l 'my folder'
hpc-hub-engine status
hpc-hub-engine log wulver
hpc-hub-engine disconnect wulver
```

- In quotes, the text runs as a line in the cluster's shell. After `--`, each word arrives as you typed it.
- `run` gives the command's output when it ends, and its exit code. It waits 10 minutes, or as long as `--timeout SECONDS` says.
- `run` gives at most the first 8 MB of the output. For more, write to a file on the cluster.
- Commands run on the login node. For real work, submit a job with `sbatch`.

`run` sends your command once and never repeats it. When there is no exit code from the cluster, you get one of these, and a line that starts with `hpc-hub-engine:`

| Exit code | Meaning | What to do |
| --- | --- | --- |
| 253 | The command was not sent | It is safe to run it again |
| 254 | The connection broke, so it may have run | Check on the cluster first |
| 124 | It didn't end in time, and may still run | Check on the cluster first |

## Let an AI agent use it

An agent on the server uses the same commands. Tell it:

> Use `hpc-hub-engine run wulver 'COMMAND'` to run commands on the cluster. `hpc-hub-engine status wulver --json` tells whether it is connected. If it isn't, ask me to connect. Exit code 253 means that the command was not sent, so it is safe to run it again. Exit code 254 or 124 means that it may have run: check first, for example with `squeue`, before you run it again.

An agent can't sign in for you. It can run any command on the cluster as you while the connection is open, so run only agents you trust there.

## What it doesn't do yet

- Copy files, forward ports or open a terminal on the cluster.
- Send input to a command.
- Run on servers with an ARM processor.
- Run beside the HPC Hub app on the same computer. Close one to use the other.
