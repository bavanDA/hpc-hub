# Security policy

## Supported versions

We support the latest release and the latest beta of HPC Hub. Older versions get no fixes. If you use an older version, update first.

## Report a vulnerability

Go to the **Security** tab of this repository and click **Report a vulnerability** to send a private report.

Do not open a public issue, pull request or discussion.

Include the following in your report:

- HPC Hub version and platform (Windows, macOS, Linux or Android)
- What an attacker can do
- Steps to reproduce the vulnerability
- Any proof of concept

Never include real passwords, tokens, SSH keys, VPN cookies or other people's data. Use made-up values.

Please give us time to release a fix before telling others about the vulnerability.

## Scope

The HPC Hub apps and the code in this repository are in scope.

Clusters, their login systems, Duo and university VPNs are out of scope. Report vulnerabilities in those systems to the cluster's or university's support team.

## Your cluster login on your computer

After you sign in (password and Duo), HPC Hub keeps the login open so it doesn't ask again. On every system that login is HPC Hub's own (the "closed login"): other programs on your computer can't simply reuse it to run commands on the cluster. Until 2026-12-19, Linux and macOS kept it in an OpenSSH ControlMaster, whose socket any program running as you could use without a password or Duo. If you find a way for another program, or another person on the computer, to use HPC Hub's login, please report it. Details: [docs/design/tauri.md](docs/design/tauri.md#the-closed-login-linux-macos-and-windows).
