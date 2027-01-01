<p align="center">
  <img src="wiki/docs/assets/logo.png" alt="HPC Hub" width="112">
</p>

<h1 align="center">HPC Hub</h1>

<p align="center"><b>Focus on your research, not on the cluster.</b><br>Every HPC cluster you use, in one simple app.</p>

<p align="center">
  <a href="https://github.com/bavanDA/hpc-hub/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/bavanDA/hpc-hub"></a>
  <a href="https://hpchub.staylazy.app/install.html"><img alt="Windows, macOS, Linux and Android" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux%20%7C%20Android-blue"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/bavanDA/hpc-hub"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/bavanDA/hpc-hub"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/bavanDA/hpc-hub/badge"></a>
</p>

<p align="center">
  <a href="https://hpchub.staylazy.app/demo/"><b>Try the demo</b></a>
  ·
  <a href="#install">Install</a>
  ·
  <a href="https://hpchub.staylazy.app">Docs</a>
  ·
  <a href="FEATURES.md">Features</a>
  ·
  <a href="CONTRIBUTING.md">Contribute</a>
</p>

<p align="center">
  <img src="docs/screenshots/tour.gif" alt="A short tour of HPC Hub: sign in, get a compute node, chat with Claude, update a tool, files, jobs and usage" width="1000">
</p>

HPC Hub is a free desktop app for people who use university and research clusters. It signs you in, gets a compute node
of the size you pick, opens VS Code, a terminal or an AI agent on that node, and shows your jobs, service units and
storage.

## Try it without a cluster

**[Open the demo in your browser](https://hpchub.staylazy.app/demo/)**. It is the real interface with made-up clusters,
files and chats. There is nothing to install and no account, and it never connects to a cluster.

The demo shows the newest design from the [`dev` branch](#development), so some of it may not be in the latest release
yet.

## What you can do with it

| You want to | HPC Hub |
| --- | --- |
| Get to work in the morning | Connects the VPN, SSH and Duo with one button |
| Use a compute node | Asks Slurm for the size you pick, and shows the queue and the time left |
| Keep an AI agent working overnight | Runs Claude, Codex, Antigravity or Cursor on the node, also while your laptop is closed |
| Move to another cluster | Copies your project, with its Claude chats |

See more, with pictures, in the [use cases](docs/USE-CASES.md).

## Features

<table>
  <tr>
    <td width="50%" valign="top"><b>Connect.</b> One button handles the VPN, SSH, and Duo (or the authenticator code), depending on the cluster.<br><br><b>A node by size.</b> Pick Light CPU, Heavy CPU, or GPU, and set the queue and priority, instead of writing Slurm commands.<br><br><b>On the node.</b> Open VS Code, Claude, Codex, or a terminal. VS Code shows each step until it is ready, including the GitHub code. The session keeps running after you close the laptop, until the job's time runs out.</td>
    <td width="50%" valign="top"><img src="docs/screenshots/vscode.png" alt="VS Code shows each step until it is ready" width="100%"></td>
  </tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/screenshots/projects.png" alt="Projects in HPC Hub" width="100%"></td>
    <td width="50%" valign="top"><b>Projects.</b> One click opens a folder in VS Code, Claude, or Files. Copy a project to another cluster.<br><br><b>Files.</b> Browse, preview PDFs and images, edit, upload, download, copy between clusters, and Globus transfers.</td>
  </tr>
  <tr>
    <td width="50%" valign="top"><b>Jobs and usage.</b> Your jobs, history, service units, and storage.<br><br><b>Updates.</b> One-click updates in the app.</td>
    <td width="50%" valign="top"><img src="docs/screenshots/jobs.png" alt="Jobs, history, service units, and storage" width="100%"></td>
  </tr>
</table>

<p align="center"><a href="FEATURES.md"><b>See all features</b></a></p>

## Install

Free and open source, for Windows, macOS (Apple silicon), Linux and Android.

**Windows** (PowerShell)

```powershell
irm https://github.com/bavanDA/hpc-hub/releases/latest/download/install.ps1 | iex
```

**macOS and Linux** (Terminal)

```sh
curl -fsSL https://github.com/bavanDA/hpc-hub/releases/latest/download/install.sh | sh
```

You can also download an installer from [Releases](https://github.com/bavanDA/hpc-hub/releases). The
[install guide](https://hpchub.staylazy.app/install.html) shows each step.

**Android** (preview): the same pages, made for your phone. Sign in by scanning a QR code from the desktop app, and approve
Duo on the phone. It isn't in a store yet: see the [Android guide](https://hpchub.staylazy.app/phone.html).

<details>
<summary><b>Verify your download</b></summary>

Check the file's build record with the [GitHub CLI](https://cli.github.com):

```sh
gh attestation verify <file> --repo bavanDA/hpc-hub
```

Releases from now on also carry the build record as `HPC-Hub_<version>.intoto.jsonl`. Download it too and add
`--bundle HPC-Hub_<version>.intoto.jsonl` to check without asking GitHub for the record.

The installers and update files also carry their update signature as `<file>.minisig`; with
[minisign](https://jedisct1.github.io/minisign/):
`minisign -Vm <file> -P RWQ0gfDDq3uOnL6wpIcliztnTQff3aeoqm7XoPia++GPejPqYP9eDlBw`.

Then check its SHA-256 against `SHA256SUMS.txt` from the same release:

- Linux: `sha256sum -c --ignore-missing SHA256SUMS.txt`
- macOS: `shasum -a 256 <file>`, then compare with the file's line in `SHA256SUMS.txt`
- Windows (PowerShell): `Get-FileHash <file>`, then compare the same way

</details>

## Supported clusters

Built in: SDSC Expanse, NCSA Delta, NJIT Wulver, and Yale Bouchet.

Use **Add a server** for any other cluster or server you can sign in to with an SSH key. HPC Hub checks for Slurm on
its own. Without Slurm, Terminal, Files, Code and Agents still work.

One Python file makes a cluster built in for everyone. See [Add a cluster](CONTRIBUTING.md#add-a-cluster).

## Safety

- **Your passwords stay on your device**, in its own secure store: Credential Manager on Windows, Keychain on macOS,
  the system keyring on Linux (such as GNOME Keyring), and an encrypted file locked by the Android Keystore on Android.
- **No HPC Hub account and no tracking.** The app talks only to your clusters, GitHub (for updates) and services you
  choose, such as Globus.
- **Updates are signed**: the app checks every in-app update's signature before installing it.
- **Installers are not code-signed yet**, so Windows and macOS may warn the first time you open HPC Hub. The
  [install guide](https://hpchub.staylazy.app/install.html) shows what to click.

## Contributing

We welcome contributions of every size. You can:

- **Fix an issue**: pick one from [Issues](https://github.com/bavanDA/hpc-hub/issues) or report a bug you found.
- **Add a feature**: open an issue first so we can agree on the idea, then send a pull request.
- **Add your cluster**: one file makes it built in for everyone who uses it, at a university, a lab or a company.
- **Improve the docs**: the guides at [hpchub.staylazy.app](https://hpchub.staylazy.app) live in `wiki/docs`.

[CONTRIBUTING.md](CONTRIBUTING.md) shows how to set up, test and send your change. Found a security problem? Please
report it privately, as [SECURITY.md](SECURITY.md) describes.

### Development

| Branch | What is in it |
| --- | --- |
| `dev` | New work that passed its checks. Send your pull request here |
| `main` | Work that people also tested by hand. Every release is built from it |

**HPC Hub Dev** is the app built from `dev`. It runs beside your installed HPC Hub, with its own settings, and offers each
new build as an update. Expect rough edges.

| System | HPC Hub Dev |
| --- | --- |
| Windows | [Installer](https://github.com/bavanDA/hpc-hub/releases/download/dev-build/HPC-Hub-Dev_windows_x64-setup.exe) |
| macOS (Apple silicon) | [Disk image](https://github.com/bavanDA/hpc-hub/releases/download/dev-build/HPC-Hub-Dev_macos_apple-silicon.dmg) |
| Linux | [AppImage](https://github.com/bavanDA/hpc-hub/releases/download/dev-build/HPC-Hub-Dev_linux_x86_64.AppImage) |

Sign in to one of the two apps at a time. Both see the same sessions and the same compute node on a cluster, so releasing
the node in one releases it in the other.

Changes move from `dev` to `main` in one pull request. It lists what to test by hand, and it is merged when every test
has passed and a reviewer has tested the app and approved it.

## License

MIT. See [LICENSE](LICENSE).
