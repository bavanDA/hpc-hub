# HPC Hub in the Microsoft Store

The Store installs every update of a Store app, so the Store build of HPC Hub never updates itself:

- no updater (the cargo feature `store` leaves tauri-plugin-updater out, app/src-tauri/src/lib.rs)
- no quick fixes (they download code; the backend gets `HPC_HUB_STORE=1` and never looks for one,
  hpc_hub/core/quickfix.py)
- no update checks, no Beta updates row and no Check for updates in the menu; Settings and About say
  "Updates for HPC Hub come from the Microsoft Store." (app/src/components/app/storeBuild.ts)

Every other build is the same as before.

## Build the Store installer

1. Actions > Build > Run workflow, on the branch to ship.
2. Tick only **Windows** and **store**. Untick Linux, macOS, publish and beta (the run stops otherwise).
3. The installer is the run's artifact **hpc-hub-store-Windows**: `HPC Hub_<version>_x64-setup.exe`. It holds
   WebView2 itself (the Store wants an installer that downloads nothing), so it is bigger than the normal one.

On your own Windows computer: `cd app && npm run tauri:release -- --features store --config src-tauri/tauri.microsoftstore.conf.json`
(after `npm run build` and the backend program, as in docs/releasing.md).

## Partner Center

- Product type: **EXE or MSI app**.
- Package URL: a link to the installer whose name has the version in it, for example a file on a GitHub release
  named `HPC Hub_0.2.10_x64-setup.exe`. The file behind that link must never change after you submit it.
- Installer parameters: `/S` (capital S): a silent install. The Store requires one. Windows may still ask
  User Account Control, which is allowed.
- Publisher: `tauri.microsoftstore.conf.json` sets `bundle.publisher` to "HPC Hub Project" because the Store
  refuses a publisher name equal to the product name. Change it to the name on your Partner Center account.

## Updates

Each new version is a new submission with a **new** versioned URL. Never replace the file behind an old URL.

## Signing (needed before the first submission)

The Store takes an EXE only when it and every program inside it are signed with a code signing certificate from a
certificate authority in the Microsoft Trusted Root Program. Inside HPC Hub's installer that means at least the
window's own program, `hpc-hub-backend.exe`, the VPN's `openconnect.exe` and `hpc-hub-vpn-helper.exe`, and the
installer and uninstaller themselves. build.yml signs nothing on Windows today: a certificate (for example Azure Trusted
Signing, or one bought from a certificate authority) and a signing step (Tauri's `bundle.windows.signCommand`) come
first. The update key in docs/releasing.md is not a code signing certificate and does not count.

Store policy text: https://learn.microsoft.com/en-us/windows/apps/publish/store-policies (10.2.2 and 10.2.9) and
https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msi/app-package-requirements
