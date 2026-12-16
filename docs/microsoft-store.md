# HPC Hub in the Microsoft Store

The Store installs every update of a Store app, so the Store build of HPC Hub never updates itself:

- no updater (the cargo feature `store` leaves tauri-plugin-updater out, app/src-tauri/src/lib.rs)
- no quick fixes (they download code; the backend gets `HPC_HUB_STORE=1` and never looks for one,
  hpc_hub/core/quickfix.py)
- no update checks, no Beta updates row and no Check for updates in the menu; Settings and About say
  "Updates for HPC Hub come from the Microsoft Store." (app/src/components/app/storeBuild.ts)

Every other build is the same as before.

## Build the Store package

1. Actions > Build > Run workflow, on the branch to ship.
2. Tick only **Windows** and **store**. Untick Linux, macOS, publish and beta (the run stops otherwise).
3. The run's artifacts:
   - **hpc-hub-store-msix**: `HPC-Hub_<version>.0_x64.msix`, unsigned. This is what you upload to the Store
     (Microsoft signs it and hosts it, so no certificate of your own is needed).
   - **hpc-hub-store-msix-test**: `HPC-Hub_<version>.0_x64-test.msix` signed with a certificate made for that run
     only, and its public half `hpc-hub-test.cer`. For a test computer, never for the Store.
   - **hpc-hub-store-Windows**: `HPC Hub_<version>_x64-setup.exe`, the EXE route below.

The package's identity comes from three repository variables (Settings > Secrets and variables > Actions >
Variables), copied from Partner Center > your app > Product identity:

| Variable | Partner Center | Without it |
|---|---|---|
| `MSIX_NAME` | Package/Identity/Name | `HpcHub` |
| `MSIX_PUBLISHER` | Package/Identity/Publisher (`CN=...`) | `CN=HPC Hub Test` |
| `MSIX_PUBLISHER_DISPLAY_NAME` | Package/Properties/PublisherDisplayName | `HPC Hub Project` |

The Store refuses a package whose identity doesn't match, so set them before the first upload. packaging/msix.py
makes the package's folder (what the installer would install, plus packaging/msix/AppxManifest.xml and the logos)
and the workflow packs it with the Windows SDK's makeappx.exe.

### Install the test package on a test computer

1. Double-click `hpc-hub-test.cer` > Install Certificate > Local Machine > Place all certificates in:
   **Trusted People**.
2. Double-click `HPC-Hub_<version>.0_x64-test.msix` > Install. (PowerShell: `Add-AppxPackage .\HPC-Hub_..._x64-test.msix`.)
3. Remove it again: Settings > Apps, or `Get-AppxPackage *HpcHub* | Remove-AppxPackage`.

## What the Windows installer does today, and what changes in MSIX

The NSIS installer copies the window (`HPC Hub.exe`), the backend (`hpc-hub-backend.exe`, bundle.externalBin) and
the resources (`vpn/`: openconnect with its DLLs, `wintun.dll` and scripts, `hpc-hub-vpn-tunnel.exe`,
`hpc-hub-vpn-helper.exe`) into one folder. Its hooks (app/src-tauri/windows/hooks.nsh) stop HPC Hub's programs
still running from that folder before copying, refresh Windows' icon cache after, and on uninstall remove the VPN
helper service (asking for administrator once). Nothing else runs at install time.

At run time HPC Hub writes only under `%LOCALAPPDATA%\HPC Hub` (runtime files, and the copy of the VPN programs
that HPC Hub's own VPN runs from, hpc_hub/connect/vpn_local.py) and `%APPDATA%\HPC Hub` (settings, logs, web
data), plus `~\.ssh` for keys and SSH settings. Nothing is written next to the program (quick fixes did, and the
Store build has none).

An MSIX app is installed by Windows into a read-only folder, has no install or uninstall hooks, and its writes to
AppData go to a private copy for that package. What that means for HPC Hub, and what the VM test checks:

| Risk | Why | Test in the VM |
|---|---|---|
| WebView2 missing | MSIX can't run WebView2's installer | The window opens (Windows 11 has WebView2) |
| AppData is the package's own | Settings of a normal install aren't seen, and other programs don't see HPC Hub's | Sign in, close, open: still signed in; problem report includes the logs |
| HPC Hub's own VPN | Copies programs to `%LOCALAPPDATA%` and runs them from there | Connect a cluster through its VPN, then terminal, files and jobs |
| VPN only (the helper) | Installs a Windows service from the app's folder as administrator | VPN only asks once and connects; the service starts |
| Helper left after uninstall | No uninstall hook removes the service | Remove the app; `HpcHubVpn` service is still there (then: remove it from Settings or document it) |
| Reset (uninstall step) | Looks for the NSIS `uninstall.exe`, which MSIX has none of | Cluster list Reset works; app Reset says what it can't do |
| Store update while the VPN runs | Windows closes the package's programs to update | Update the package with a newer test msix while connected |
| `ssh` and `~\.ssh` | Windows' own OpenSSH, outside the package | Terminal and file copy to a cluster |

## Partner Center

**MSIX (recommended):** product type **MSIX or PWA app**, upload the `.msix` from **hpc-hub-store-msix**.
No certificate and no download link of your own: the Store signs and hosts it, and installs every update.
Each new version is a new upload with a higher version (tauri.conf.json's version, plus `.0`).

**EXE (only with a certificate of your own):**

- Product type: **EXE or MSI app**.
- Package URL: a link to the installer whose name has the version in it, for example a file on a GitHub release
  named `HPC Hub_0.2.10_x64-setup.exe`. The file behind that link must never change after you submit it.
- Installer parameters: `/S` (capital S): a silent install. The Store requires one. Windows may still ask
  User Account Control, which is allowed.
- Publisher: `tauri.microsoftstore.conf.json` sets `bundle.publisher` to "HPC Hub Project" because the Store
  refuses a publisher name equal to the product name. Change it to the name on your Partner Center account.

## Updates

EXE: each new version is a new submission with a **new** versioned URL. Never replace the file behind an old URL.

## Signing (EXE route only)

An MSIX needs no signing of your own. The Store takes an EXE only when it and every program inside it are signed with a code signing certificate from a
certificate authority in the Microsoft Trusted Root Program. Inside HPC Hub's installer that means at least the
window's own program, `hpc-hub-backend.exe`, the VPN's `openconnect.exe` and `hpc-hub-vpn-helper.exe`, and the
installer and uninstaller themselves. build.yml signs nothing on Windows today: a certificate (for example Azure Trusted
Signing, or one bought from a certificate authority) and a signing step (Tauri's `bundle.windows.signCommand`) come
first. The update key in docs/releasing.md is not a code signing certificate and does not count.

Store policy text: https://learn.microsoft.com/en-us/windows/apps/publish/store-policies (10.2.2 and 10.2.9) and
https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msi/app-package-requirements
