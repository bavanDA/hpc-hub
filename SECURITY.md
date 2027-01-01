# Security policy

## Supported versions

We fix vulnerabilities in the latest release and the latest beta of HPC Hub. Older versions get no fixes. If you use
an older version, update first: the app offers updates itself, and every release is on the
[releases page](https://github.com/bavanDA/hpc-hub/releases).

| Version                   | Gets security fixes |
| ------------------------- | ------------------- |
| Latest release            | Yes                 |
| Latest beta               | Yes                 |
| Any older release or beta | No                  |

## Report a vulnerability

Report it privately on GitHub:
[open a private vulnerability report](https://github.com/bavanDA/hpc-hub/security/advisories/new). You can also go to
the **Security** tab of this repository and click **Report a vulnerability**. Only the maintainers see the report.
GitHub explains how this works in
[Privately reporting a security vulnerability](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability).

Do not open a public issue, pull request or discussion about a vulnerability.

Include the following in your report:

- HPC Hub version and platform (Windows, macOS, Linux or Android)
- What an attacker can do, and what they need first (for example access to the same computer or network)
- Steps to reproduce the vulnerability
- Any proof of concept

Never include real passwords, tokens, SSH keys, VPN cookies or other people's data. Use made-up values.

## What happens next

- We reply within 7 days to say we received the report.
- Within 14 days we tell you whether we can reproduce it and how serious we think it is.
- We aim to release a fix within 90 days of the report, sooner for serious vulnerabilities. We keep you updated
  in the report while we work on it.
- When the fix is out, we publish a GitHub security advisory for it and credit you, unless you ask us not to.

Please do not disclose the vulnerability to others until the fix is released or 90 days have passed, whichever comes
first. If we need more time, we will ask you in the report.

## Scope

The HPC Hub apps and the code in this repository are in scope.

Clusters, their login systems, Duo and university VPNs are out of scope. Report vulnerabilities in those systems to
the cluster's or university's support team.

## How changes are checked

- Every change goes through a pull request. Nobody can push to `main` directly, and a pull request to `main` needs its
  tests to pass and the approval of a second person.
- CodeQL scans each pull request, and a new alert blocks the merge. Dependency review reports new packages with known
  vulnerabilities, and GitHub's secret scanning blocks a push that contains a known kind of key.
- Every third-party package and workflow action is pinned to an exact version, and most to a hash.
- The app installs an update only when its signature is valid. Release files carry a build record that you can check
  yourself: see [Verify your download](README.md#install).

## Your cluster login on your computer

After you sign in (password and Duo), HPC Hub keeps the login open so it doesn't ask again. On every system that login
is HPC Hub's own (the "closed login"): other programs on your computer can't simply reuse it to run commands on the
cluster. Until 2026-12-19, Linux and macOS kept it in an OpenSSH ControlMaster, whose socket any program running as you
could use without a password or Duo. If you find a way for another program, or another person on the computer, to use
HPC Hub's login, please report it. Details:
[docs/design/tauri.md](docs/design/tauri.md#the-closed-login-linux-macos-and-windows).
