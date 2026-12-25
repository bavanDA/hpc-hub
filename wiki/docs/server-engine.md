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

If it asks you to, turn on lingering once. Without it, the server ends your programs when you log out:

```sh
sudo loginctl enable-linger $USER
```

Run the install command again to update. Then type `hpc-hub-engine stop` and connect again.

## Connect

1. Type `hpc-hub-engine connect wulver`. The other clusters are `yale`, `sdsc` and `delta`.
2. Type your user name and password. The password isn't shown.
3. Approve Duo on your phone.
4. When it says **Connected**, you can close the terminal and your laptop.

To type a Duo code instead, add `--duo passcode`.

The password is forgotten after the sign-in. `--remember` saves it in the server's keyring. Most servers have none, and then the engine says so.

## If the VPN signs in on a web page

Some VPNs, such as NJIT's and Yale's, sign in on a web page. The server has no browser, so you use the one on your own computer:

1. Open the link that the engine shows. Check that the page is your university's, and sign in.
2. On the last page, open the browser's developer tools with F12.
3. Under **Application** or **Storage**, open **Cookies**, and copy the value of the cookie that the engine names.
4. Paste it in the terminal. It isn't shown.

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
- Commands run on the login node. For real work, submit a job with `sbatch`.

## Let an AI agent use it

An agent on the server uses the same commands. Tell it:

> Use `hpc-hub-engine run wulver 'COMMAND'` to run commands on the cluster. `hpc-hub-engine status wulver --json` tells whether it is connected. If it isn't, ask me to connect.

An agent can't sign in for you. It can run any command on the cluster as you while the connection is open, so run only agents you trust there.

## What it doesn't do yet

- Copy files, forward ports or open a terminal on the cluster.
- Send input to a command.
- Run on servers with an ARM processor.
- Run beside the HPC Hub app on the same computer. Close one to use the other.
