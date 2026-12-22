# HPC Hub on Android

## Goal

A phone app made for a phone, for Google Play and F-Droid, that shares the logic with the desktop app instead of
copying it. App id `io.github.bavanda.hpchub` (permanent), license MIT.

## Shape

    hpc_hub/                 Python logic, shared with the desktop
    app/src/                 desktop screens; mobile uses rpc.ts, hooks.ts, types/, components/terminals/pty.ts
    mobile/                  everything Android
      src/                   phone screens: sidebar drawer, full-screen sheets, terminal key row
      src-tauri/             Tauri shell (Rust): starts the backend, keeps the vault key
      src-tauri/gen/android/ the Gradle project (Tauri generates it)
      launcher/              a tiny C program that runs Python: `libhpchub_backend.so`
      python/                builds the Python bundle (stdlib, hpc_hub, asyncssh, cryptography)
      vpn/                   builds openconnect and ocproxy, the VPN (THIRD_PARTY.md: their licenses)
      metadata/              store text and screenshots (fastlane layout, read by Play and F-Droid)

Rule: `mobile/` uses `hpc_hub/` and the shared parts of `app/src/`, never edits them. Something new the phone needs
from the logic is added to `hpc_hub/` as a normal feature, behind a setting or an environment variable.

## How it runs

- **Backend:** the same `python -m hpc_hub.api`, JSON-RPC over stdin/stdout, as on the desktop. Python 3.14 for
  Android (python.org) has no `python` program, so `launcher/` is one: `Py_BytesMain` linked to `libpython3.14.so`.
  It ships as `libhpchub_backend.so` in the APK's native libraries, the one folder Android lets an app run
  programs from. `sys.executable` is the launcher, so code that starts Python helpers keeps working.
- **Python files:** stdlib and site-packages ship as an asset zip per processor (`python-<abi>.zip`), unpacked
  into the app's private folder on first start and after an update. Native libraries must be unpacked on
  install too (`useLegacyPackaging`), or there is no launcher file to run.
- **Environment:** `HOME`, `XDG_*` point into the app's private folder; `HPC_HUB_SSH=asyncssh` (no OpenSSH on
  Android; the same path as Windows); `HPC_HUB_VAULT_KEY` (below).
- **UI link:** `rpc_send` and the `rpc` event, as on the desktop, so `app/src/rpc.ts` works unchanged. Terminals are
  asyncssh PTY channels the backend streams (`terminals.open_channel`), which `pty.ts` already handles.
- **Logins:** scanned from the desktop. Its menu has Set up the phone app, which shows a QR code with your
  usernames and passwords (core/pairing.py); a cluster that takes SSH keys (`key_login`, e.g. SDSC) gets a new
  key for the phone instead, added there over the desktop's connection (core/ssh_keys.py). The code works for 10
  minutes and hides after a minute. Typing the login on the phone works too. The camera scan is ZXing (open
  source, for F-Droid), in `ScanPlugin.kt`.
- **Passwords:** an encrypted file (AES-GCM) in the app's private folder. Its key is random, wrapped by an Android
  Keystore key that never leaves the phone's secure hardware; the shell unwraps it at start and hands it to the
  backend. Backup is off for that file, so it never leaves the phone either.

## Screens

The desktop's sidebar, as a drawer from the top left of every page: the same items and order, the experimental
ones hidden until they are on in Settings. There is no bottom tab bar and no More page; Settings is at the bottom
of the drawer, as on the desktop. Files keeps Browse and Transfers as tabs; Agents has Backup as a tab
(`mobile/REDESIGN.md` is the guide for the redesign of each page).

- **Moving around:** `mobile/src/nav.tsx` keeps the page and any screen on top of it, and gives shared desktop code
  the same `go(page, params)` as the desktop (`app/src/nav.ts`): each desktop page maps to a page or a tab of one
  (`placeOf`). Every page that shows one cluster follows the cluster picked anywhere (`clusters/active.ts`).
- **Back:** Android's Back walks the WebView's history. Each sheet and each screen on top pushes an entry
  (`useBackLayer`), so Back closes the top one first, then goes to Clusters, and only then leaves the app.
- **Pieces** (`mobile/src/ui.tsx`): full-screen sheets, bottom sheets for actions, confirms and pickers, list rows,
  chips, search and text fields, most of them the desktop's own (`mobile/REDESIGN.md`). Long-press opens actions
  instead of a right-click menu; nothing depends on hover. The desktop's windows come up from the bottom, full
  width (`mobile/src/index.css`), and the desktop's small buttons answer a finger 6 px above and below them.
- **Keyboard:** the WebView shrinks only the visual viewport when the keyboard opens, so `parts/keyboard.ts` puts
  its height in `--kb`; the page, full-screen sheets and windows end above it.
- **No terminal** (2026-12-01 owner: "the terminal is very hard to use"). The desktop's Terminals page is Chats:
  agent sessions (Claude, ChatGPT, Antigravity, Cursor) open as the desktop's Chat view in its phone layout
  (`ChatView` with `phone`), with nothing that leads into a terminal. Other sessions (a shell, VS Code, Ask all) are
  listed to rename or stop and open on the computer. New chat starts an agent; the Code page has no terminal panel.
- **What only Android can do** (pick files, save to Downloads, open or share a file, stay connected in the
  background) goes through `mobile/src/parts/native.ts`.
- **Read aloud** in the PDF viewers speaks with the phone's own text to speech (`SpeechPlugin.kt`,
  `mobile/src/parts/readaloud/`), not the desktop's edge-tts, whose Python setup can't be made on Android. pdf.js
  gives the words and their boxes; they are spoken a sentence at a time with a few queued, and Android says which
  word it is on (onRangeStart, Android 8+), which the viewer marks. There is no clock, so back and forward go by
  sentence. The voice list is Android's, offline voices first. Hear it in the dictionary plays the dictionary's
  recording, or says the word with the phone's voice. In a browser the demo uses the browser's voices, or a quiet
  one that only keeps time (`?speech=quiet`).

`npm run dev` in `mobile/` shows the screens in a browser with the desktop's demo data; `?page=jobs`, `?page=usage`
or any desktop page name opens that screen.

## VPN

NJIT (vpn.njit.edu) and Yale (access.yale.edu) are both Cisco AnyConnect, so one openconnect does both. There is
no `VpnService` and no system-wide VPN: openconnect runs as one of the app's programs with `--script-tun`, and
hands the tunnel to ocproxy, a TCP/IP stack in userspace, which forwards a local port to the cluster's SSH port
(openconnect's "running as a non-root user", https://www.infradead.org/openconnect/nonroot.html). Only HPC Hub's
SSH goes through it, so Wulver and Yale can be up at the same time, each with its own port.

- **Programs:** `mobile/vpn/build.sh` builds openconnect (with OpenSSL, libxml2, zlib) and ocproxy (with libevent)
  with the NDK's clang from pinned source tarballs. They ship as `libhpchub_openconnect.so` and
  `libhpchub_ocproxy.so` (from `vpnLibs/`, which the Python build leaves alone), next to the launcher.
- **Connect** (`hpc_hub/connect/vpn_android.py`, the laptop's flow from `session.py`): the cluster isn't reachable
  directly, so the VPN signs in. openconnect `--authenticate` first; a SAML gateway (NJIT's Okta, Yale's Microsoft)
  answers "No SSO handler", so the app asks the gateway for its sign-in page (`vpn_sso.py`) and shows it in a page
  of its own (`websignin.rs`, `WebSignInPlugin.kt`). That page fills in the saved login from the backend's askpass
  socket, as the desktop's `sso.rs` does (the password never reaches the UI); you approve Duo; at the final URL it
  reads the token cookie, which the backend trades for the VPN cookie and the server's certificate pin. Then
  openconnect starts with the cookie on stdin and the pin, and ocproxy forwards `127.0.0.1:<free port>` to
  `<cluster>:22`, looking the name up with the VPN's DNS. It is up when the cluster's SSH server greets through
  that port. SSH dials the port (`core/tunnels.py`) but checks the host key under the cluster's own name.
  Disconnect stops openconnect (it logs out); ocproxy stops by itself.
- **Logins:** the same saved logins as the laptop. A VPN with a login of its own (Yale's) has it under Server and
  VPN in the cluster's settings, and the desktop's QR code brings it along.
- **In the background:** see Staying connected below. openconnect runs with `--reconnect-timeout 3600`, so after a
  network drop it gets back in with its sign-in for an hour, and the SSH login through it goes on.

## Staying connected

Owner, 2026-12-01: the desktop keeps SSH and the VPN up through sleeps and network changes; the phone should too,
without costing much battery. The Python side is the desktop's (`api/reconnect.py`, `session._login_still_open`, the
VPN's resume); what only the phone needs is `api/away.py`, `mobile/src/parts/away.ts` and `KeepAliveService.kt`.

**What happens**

- **While a cluster is connected** (or connecting, or waiting for the network to connect again by itself) a foreground
  service runs, with a quiet notification: "Connected to Wulver", tap to open, Disconnect. It stops when nothing is
  connected. Settings > On the phone > "Stay connected in the background" turns it off (on by default; someone who
  said no to the old first-time question keeps their no). Off: Android may freeze or end HPC Hub in the
  background, and it connects again when you open it.
- **Out of sight** (another app in front, or the screen off; the page's visibility): the backend is told (`app.away`).
  The SSH login keeps alive every 3 minutes, 3 times, instead of every 15 s, 12 times (`ssh_async.AWAY`); the VPN's
  forwarder stays out of their way (ocproxy `-k 300` on the phone). The health check stops its checks every 30 s.
  Jobs and node time are looked at every 5 minutes instead of every minute (`app/watch.ts`). After a minute out of
  sight the terminals stop showing their tmux sessions ("Paused while HPC Hub is in the background"), as the desktop
  does before a sleep: a cluster pushing output wakes the phone with every packet, and output nobody receives makes
  the cluster give up on the login sooner. The sessions run on in tmux.
- **Coming back** checks every cluster at once; the ones that answer get their terminals back.
- **Another network** (Wi-Fi to cellular, airplane mode off): Android's network callback (`registerDefaultNetworkCallback`
  in `KeepAlivePlugin`, no polling) tells the backend (`app.network`). Each tunnel gets SIGUSR2, openconnect's
  "disconnect and reconnect at once, to recover from an IP address change": it gets back in with the cookie it has,
  and the same tunnel address, so the SSH login inside it goes on. The reconnect waits look at once, and the logins
  are checked 20 s later, even out of sight.
- **A login that dropped** is picked up as on the desktop: once the network is back, the old login is waited for
  (no Duo if it answers), then a new sign-in, once. Out of sight that try is quiet: it only waits for the old login.
  A new sign-in, which would push Duo to the phone in your pocket, waits until you open HPC Hub (`session._hold`,
  `hub.come_back`), and then signs in once while you are there to approve it. A Duo push you didn't start is also
  what push-fatigue phishing looks like, so the app never sends one by itself.
- **A VPN that runs but carries nothing** while its server answers is told once, after 30 s, to reconnect (SIGUSR2, as
  above). After another 30 s of silence the try ends, in sight too: the card says the VPN is the problem, and starting
  it again (which ends the login inside it, so Duo follows) waits for Try again. The same on a computer, but a VPN that
  can't be told (Windows has no such signal; the computer's own VPN is never touched) is named on the card and waited
  for as long as the login is (4 minutes): it may get back in by itself, and then no Duo is needed.
  Its server answers means a TLS handshake with its own certificate (a Wi-Fi's sign-in page takes any connection), and
  nothing means silence: a login node that refuses or hangs up did answer, so the VPN isn't blamed or told anything.
- **Quitting** (Android ends the app, or you swipe it away) still stops the tunnels, signed out (`vpn_android._stop_all`):
  unlike on a computer nothing could pick them up, since Android ends an app's leftover processes with it and the SSH
  login lived in the backend.

**Battery, in plain words.** Nothing holds the phone awake: no wake lock, no alarm, no loop. With the screen off the
phone sleeps between packets as usual. It wakes when the VPN server checks on the tunnel (its own interval, the same
as for Cisco's app), when the cluster sends something (rare, with the terminals paused), and when the phone is
awake anyway. The app's own timers use the clock that stops while the phone sleeps, so a 3-minute keepalive means
3 minutes of awake time: in deep sleep it sends nothing. When something else keeps the phone awake (music, a
download), HPC Hub sends a keepalive every 3 minutes per cluster and looks at jobs every 5 minutes. On screen the
desktop's pace is back: keepalives every 15 s and a check every 30 s.

**Decisions, with reasons**

- *Foreground service, type `specialUse`.* The service keeps HPC Hub's processes (backend, openconnect, ocproxy) out
  of the cached apps freezer and on the network in Doze: "App process is running a foreground service: Network: No
  restrictions" ([power details](https://developer.android.com/topic/performance/power/power-details)); AOSP allows
  the network to any process at foreground service level or above
  ([NetworkPolicyManager](https://android.googlesource.com/platform/frameworks/base/+/refs/heads/main/core/java/android/net/NetworkPolicyManager.java)).
  `dataSync` would stop after 6 hours a day on Android 15+ (`onTimeout`)
  ([timeout](https://developer.android.com/develop/background-work/services/fgs/timeout)); `connectedDevice` is for
  external devices, `remoteMessaging` for text messages, and `systemExempted` for VPN apps set up in Settings (a
  `VpnService`, which this isn't) ([types](https://developer.android.com/develop/background-work/services/fgs/service-types)).
  `specialUse` has no time limit; Play reviews its subtype text and wants a video of the user starting it
  ([Play](https://support.google.com/googleplay/android-developer/answer/13392821)). ConnectBot uses
  `remoteMessaging`, a stretch we don't need.
- *Started only from the app on screen; updated, not restarted.* Android 12+ refuses to start a foreground service
  from the background ([restrictions](https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start)),
  so new words ("Connected to Wulver and Yale") go to the notification that is up (`KeepAliveService.update`), and a
  cluster waiting to connect again keeps the service up rather than starting it later.
- *No wake lock, no alarm.* A foreground service doesn't keep the CPU awake, and Google's advice is to use no wake
  lock unless the work must happen with the screen off ([keep awake](https://developer.android.com/develop/background-work/background-tasks/awake)).
  Android vitals flags 2 hours of wake locks a day, foreground services included, and since March 2026 Play warns
  about it ([wake locks](https://developer.android.com/topic/performance/vitals/wakelock)). Incoming packets wake
  the phone ([packet filter](https://source.android.com/docs/core/connect/android-packet-filter)), so the VPN
  server's checks and the cluster's keepalives are answered. Messaging apps without push (Conversations, ntfy) add an
  alarm every 5 minutes with a short wake lock; that is the next step if phones turn out to drop the login with the
  screen off, not the first one (an idle alarm fires at most about 7 times an hour without the battery exemption).
- *Slower keepalives out of sight.* Every transfer keeps the radio up for many seconds after it
  ([network access](https://developer.android.com/develop/connectivity/network-ops/network-access-optimization)),
  so a 15 s keepalive alone would keep it up. Android's `SocketKeepalive` offload only takes IPsec NAT-T sockets, not
  asyncssh's ([SocketKeepalive](https://developer.android.com/reference/android/net/SocketKeepalive)).
- *Network callback, not polling.* `registerDefaultNetworkCallback` says when the default network changes; on a switch
  "all remaining connections on the previous default network are forcefully terminated"
  ([network state](https://developer.android.com/develop/connectivity/network-ops/reading-network-state)), which
  is why the VPN is told to reconnect at once (SIGUSR2,
  [openconnect manual](https://www.infradead.org/openconnect/manual.html); its `--reconnect-timeout` default is 300 s,
  raised to an hour). The callback lives in the plugin, with the page that acts on it.
- *Out of sight from the page's visibility.* `WebView.onPause()` doesn't pause JavaScript, and Tauri's activity never
  calls `pauseTimers()` ([WryActivity](https://github.com/tauri-apps/wry/blob/dev/src/android/kotlin/WryActivity.kt)),
  so the page can say so and pause the terminals. The screen going off stops the activity too, so one signal covers
  both. Keepalives themselves stay in the backend, never in page timers.
- *No battery exemption asked for by itself.* The foreground service already has the network in Doze; Play allows
  `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` only where the core function needs it and doesn't list SSH clients
  ([Doze](https://developer.android.com/training/monitoring-device-state/doze-standby)). Settings still offers
  "Run without battery limits" for phones whose makers close apps anyway; a Play build may have to open the list
  (`ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS`) instead.
- *Child processes.* Android 12+ kills child processes beyond 32 in all, and ones using much CPU in the background
  ([Termux](https://github.com/termux/termux-app/blob/master/README.md)); the CPU check skips apps at foreground
  service level (AOSP `checkExcessivePowerUsage`), and HPC Hub runs three or four per cluster.

**Not yet checked on a phone:** how long a login lasts with the screen off over cellular, and whether a phone maker's
own battery saver ends the service anyway (dontkillmyapp.com lists the usual ones).

## Builds

- **Local:** Python from the python.org Android release (checksum pinned), `cryptography` built with cibuildwheel,
  APK installed over USB with adb. No GitHub minutes.
- **F-Droid:** builds from source: Python with CPython's `Android/android.py`, `cryptography` from source,
  openconnect and ocproxy with `mobile/vpn/build.sh`, the Tauri app as other Tauri apps on F-Droid do. Nothing
  prebuilt in git.
- **Flavors:** `play` and `fdroid` differ only in signing.
- **Releases:** tags `vX.Y.Z`; versionCode from the tag.

## Build it

    mobile/python/build.sh arm64-v8a          # Python bundle and launcher into the Android project
    mobile/vpn/build.sh arm64-v8a             # openconnect and ocproxy (mobile/vpn/build.sh host: for tests)
    cd mobile && npx tauri android build --debug --apk --target aarch64
    adb install -r src-tauri/gen/android/app/build/outputs/apk/universal/debug/app-universal-debug.apk

Needs `ANDROID_HOME`, `NDK_HOME` (NDK 27.3), a JDK with javac (`JAVA_HOME`, e.g. Android Studio's `jbr`), and
python3 3.14 on PATH for the wheels.
