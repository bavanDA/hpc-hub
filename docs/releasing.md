# Releasing a version

HPC Hub updates itself: a little after it starts, and twice a day, it reads
`https://github.com/bavanDA/hpc-hub/releases/latest/download/latest.json`. When that names a newer version, the
sidebar shows **Update to x.y.z**; one click downloads it, checks its signature, installs it and restarts the app.
Work on the clusters keeps running meanwhile. This works for the AppImage, the Windows installers and the macOS app;
`.deb` and `.rpm` installs take updates from their download page (or a package repository, later).

## Once: the update key

Updates are signed, and the app installs only what this key signed. Its public half is in
`app/src-tauri/tauri.conf.json` (`plugins.updater.pubkey`); the private half is kept on your computer in
`~/.tauri/hpc-hub-updater.key` (never in the repository). Losing it means users have to install the next version by
hand, so keep a copy somewhere safe, such as a password manager.

Give it to GitHub Actions once, as a secret of the `release` environment (below):

    gh secret set TAURI_SIGNING_PRIVATE_KEY --env release -R bavanDA/hpc-hub < ~/.tauri/hpc-hub-updater.key

The key has no password, so nothing else is needed: the workflow passes an empty password when the
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD` secret doesn't exist. (Set that secret only if you make a key with a password;
`gh secret set` asks for the value when `--body ""` is empty; give it `--env release` too.)

## Once: the Mac signing certificate

The Mac app is signed with HPC Hub's own code-signing certificate, made once with openssl ("HPC Hub Self Signed",
valid until 2046). It is not Apple's, so macOS still warns on the first open, but every build is then the same app to
macOS: the Keychain asks once ("Always Allow") instead of after every update. The certificate and key are in
`~/.tauri/hpc-hub-macos-signing.p12`, its password in `~/.tauri/hpc-hub-macos-signing.password` (never in the
repository; back them up with the update key). GitHub Actions has them as two secrets:

    base64 -w0 ~/.tauri/hpc-hub-macos-signing.p12 | gh secret set MACOS_SIGN_P12 --env release -R bavanDA/hpc-hub
    gh secret set MACOS_SIGN_P12_PASSWORD --env release -R bavanDA/hpc-hub < ~/.tauri/hpc-hub-macos-signing.password

Without them the Mac build is not signed (as before). Losing the certificate means one more Keychain question per
saved password after the next update, nothing worse. An Apple Developer ID ($99 a year) would replace it later.

## The release environment (main only)

The signing secrets are secrets of the repository's `release` environment, not repository-wide ones: anyone with
write access could read a repository secret from a workflow on their own branch, but a job enters `release` only when
it runs from `main` (its deployment branch policy; administrators can't bypass it). So releases, betas and quick
fixes are run from `main`; one from another branch is refused before anything is signed ("Branch ... is not allowed
to deploy to release"). The jobs that take the secrets:

- **Build**, `installers`: enters `release` for a release, a beta, or any build of `main`. A test build of another
  branch runs outside it, so it has no update key or Mac certificate: no update files, and the Mac app is not signed.
- **Quick fix**, `sign`: always in `release`.

HPC Hub Dev is built in the `dev` environment instead, with a key of its own ([HPC Hub Dev](#hpc-hub-dev)).

`tests/test_workflow_secrets.py` checks that no other job names these secrets. Environment secrets win over
repository secrets of the same name, so a copy left repository-wide changes nothing for these jobs, but it is still
readable from any branch: once a beta from `main` has signed with the environment's copies, delete the repository
ones (`gh secret delete <NAME> -R bavanDA/hpc-hub`). Required reviewers (an approval click before each release) can be
added to the environment in Settings, Environments, release, if wanted; there are none now.

## Each release

1. Raise the version in the files the last `chore(release)` commit changed (`app/src-tauri/tauri.conf.json`,
   `app/src-tauri/Cargo.toml`, `app/package.json`, `hpc_hub/__init__.py`, and the `mobile/` ones), commit and push.
2. Merge it into `main`, then run the **Build** workflow on `main` with **publish**, **Linux**, **Windows** and
   **macOS** ticked, and a line in **notes**:

       gh workflow run build.yml -R bavanDA/hpc-hub --ref main -f publish=true -f linux=true -f windows=true \
         -f macos=true -f notes="Fixes for VS Code"

The `release` job then makes a normal GitHub release `v<version>` with the installers, `SHA256SUMS.txt` and
`latest.json` (made by `packaging/release.py`), and an SBOM (CycloneDX JSON) of each system's frozen backend
(`HPC-Hub_<version>_backend_<system>.cdx.json`, made by `packaging/sbom.py` from `packaging/locks/`). It must not be a pre-release: `releases/latest` skips those, so the
apps would never see it. Everyone running an earlier version gets the Update button within half a day.

### Who reads what a release publishes

A release, or a change to one, reaches all of these; check each one when the files or their names change.

| Reader | What it reads |
|---|---|
| Installed desktop apps (stable) | `releases/latest/download/latest.json`, at start and twice a day |
| Installed desktop apps (beta) | `releases/download/beta/latest.json` |
| Quick fixes | `beta/quick-fix.json`, `beta/quick-fix-release.json` and `quick-fix-<n>.zip`, every minute |
| `install.sh`, `install.ps1` | the installer and `SHA256SUMS.txt` of the same release |
| People downloading by hand | the installers, checked with `gh attestation verify` |
| The site hpchub.staylazy.app | its install and phone guides link into the releases; it also takes the app's bug reports (`/report`) and the community sign-in (`/community`) |

The site runs outside this repository's checks, on its own server behind Cloudflare. Its configuration is kept
here: `server/report/nginx-hpchub.conf` (the site: HTTPS only, the report and community locations and their
limits), `server/report/cloudflare-realip.conf` (visitors' real addresses, which the inbox's lockout and the limits
count by), `server/report/nginx-community-limit.conf`, and `server/report/hpchub-report.service` with
`server/report/inbox.py` (the report inbox). A change to the site is made here first, then copied to the server.

### How users check a download

Every file the updater installs (the AppImage, `.deb`, `.rpm`, the Windows installers, the Mac `.app.tar.gz`) goes
out with its update signature next to it as `<file>.minisig`. Tauri's `.sig` is a
[minisign](https://jedisct1.github.io/minisign/) signature file in base64; `packaging/release.py` writes it out
decoded (the same signature that is in `latest.json`), so with the public half of the update key
(`plugins.updater.pubkey` in `app/src-tauri/tauri.conf.json`, decoded):

    minisign -Vm <file> -P RWQ0gfDDq3uOnL6wpIcliztnTQff3aeoqm7XoPia++GPejPqYP9eDlBw

says `Signature and comment signature verified` for a file this key signed (the trusted comment names the file's
name before the release renamed it). The `.dmg` and the install scripts have no update signature; they, and every
other release file, have a build record:

    gh attestation verify <file> --repo bavanDA/hpc-hub

(add `--bundle HPC-Hub_<version>.intoto.jsonl`, also a release file, to check without asking GitHub). These release
files are what OpenSSF Scorecard's Signed releases check looks for. A new update key means a new public key here.

A test build (no publish) ticks only the systems it needs: Linux alone is the default and takes about 4 minutes. Test
builds work on any branch (only builds of `main` and HPC Hub Dev are signed), never wait for each other, and reuse the frozen backend
when no Python changed.

A test build of a branch is an app of its own, **HPC Hub Dev**. It runs beside the installed HPC Hub, with its own
settings, logs and connections (`hpc-hub-dev` in place of `hpc-hub` in their folders), its own logo
(`app/src-tauri/icons-dev`), and it takes no betas or quick fixes. On Linux it is the AppImage only. The two apps still
share:

- the saved logins in the system keyring, the `Downloads/HPC Hub` folder and, on Windows and macOS, the VPN helper;
- everything on the cluster: its `~/.hpc-hub` folder, the sessions and the compute node, so **Release node** in one app
  releases it for both.

Sign in to one app at a time: two sign-ins at once get in each other's way at the VPN and at Duo. To try a pull
request: Actions, **Build**, Run workflow, choose its branch, then download the file under **Artifacts** of that run.
That build doesn't
update itself. It has the name and settings of HPC Hub Dev and, on Windows and macOS, takes its place: install HPC Hub
Dev again to go back.

## HPC Hub Dev

Each merge into `dev` that changes the app starts the **Dev app** workflow. It runs **Build** on `dev` with **dev**
ticked, for Linux, Windows and macOS, and puts the files in the rolling
[`dev-build`](https://github.com/bavanDA/hpc-hub/releases/tag/dev-build) pre-release. The version is the next one with
the build's number, such as `0.2.11-dev.240`. An installed HPC Hub Dev looks there every minute while its window shows
(every 15 minutes when it is hidden) and offers the update. To build one by hand:

    gh workflow run build.yml -R bavanDA/hpc-hub --ref dev -f dev=true -f linux=true -f windows=true -f macos=true

Its update files are signed with a key of their own, so a build of `dev` can never update the HPC Hub that users have.
The private half is in `~/.tauri/hpc-hub-dev-updater.key` and in the `dev` environment's `TAURI_SIGNING_PRIVATE_KEY`,
which only the branch `dev` can use. The public half is in `build.yml`. The Mac app is not signed with HPC Hub's
certificate, so macOS asks about the Keychain again after an update.

The installed app gets its updates from files with the version in their names; the files of the last three builds stay.
The installers are also there without a version, for the links in the README.

The workflow never makes the `dev-build` release, because an immutable one could not be updated (see
[Immutable releases](#immutable-releases)). Make it once, while that setting is off. Its target is a
commit, not the branch: OpenSSF Scorecard would rate `dev` as a release branch.

    gh release create dev-build -R bavanDA/hpc-hub --target "$(git rev-parse origin/dev)" --prerelease --latest=false --title "HPC Hub Dev" --notes "The app built from dev."

### Immutable releases

The repository is meant to have GitHub's **immutable releases** setting on (Settings, General, Releases). It applies
only to releases published after it is turned on: such a release's files and tag can't be changed, and its tag can
never be used again, even after the release is deleted. So a mistake in a release means the next version, never a
second try at the same one. The **Build** workflow fits this:

- **A release** is made as a draft with every file in `out/`, checked to have as many files as `out/`, and only then
  published (and made the latest). If the count is wrong it stays a draft and nothing is published; delete the draft
  (`gh release delete v<version> --yes`, which is allowed because it was never published) and run it again.
- **The rolling `beta` release** was published before the setting, so it stays mutable and each beta (and quick fix)
  updates its files in place. The workflow never makes it: if `beta` is missing, a new one would be immutable and no
  later beta or quick fix could update it, so the beta run stops with an error instead. Then an admin turns
  immutability off (Settings, General, Releases, or `gh api -X DELETE repos/bavanDA/hpc-hub/immutable-releases`),
  makes the beta release once (`gh release create beta --prerelease --title beta --notes beta --target main`), runs
  the beta again, and turns immutability back on (`gh api -X PUT repos/bavanDA/hpc-hub/immutable-releases`). Never
  delete the `beta` release.

## Betas

A fix can reach people who turned on **Beta updates** (Settings, HPC Hub) within minutes, without a release: merge it
into `main` and run **Build** there with **beta** ticked and only the systems that need it (Linux alone takes about 4
minutes):

    gh workflow run build.yml -R bavanDA/hpc-hub --ref main -f beta=true -f linux=true -f notes="Paste works on Ubuntu"

Nothing in the repository changes. The build is the next version with the build's number (0.2.5 released, so
0.2.6-beta.<run>), makes only what the updater installs (AppImage, the Windows setup, the Mac app), and replaces the
rolling `beta` pre-release. Apps with Beta updates on check it as well as the release and take whichever is newer, so
the next release reaches them too. A system the beta wasn't built for simply sees no beta.

Versions released before 0.2.1 have no updater, so their users install 0.2.1 once by hand.

### Quick fixes (about a minute)

A fix to the window (app/src) or the Python (hpc_hub) doesn't need a build: merge it into `main` and run
**Quick fix** there, and apps on the current beta with Beta updates on offer it within a minute (they look every
minute) as "<beta> fix <n>":

    gh workflow run quick-fix.yml -R bavanDA/hpc-hub --ref main -f notes="Paste works on Ubuntu"

It builds the window, zips it with the hpc_hub package, signs the zip with the update key and puts it next to the
beta's installers (`quick-fix-<n>.zip`, `quick-fix.json`). Installing downloads it, checks the signature and
restarts the app; the window then serves its files from the fix, and every backend process (the backend, each SSH
bridge, the SSH keeper) checks the kept zip again at its own start and imports the fix's hpc_hub from the bytes it
checked, never from the unpacked folder (hpc_hub/core/quickfix.py, app/src-tauri/src/quickfix.rs,
packaging/backend.py, hpc_hub/core/fixload.py). Every system takes the same fix, and the next beta or release
replaces it.

The workflow refuses a change since the beta that needs a build (Rust, packaging, the backend's libraries, the fix
loader hpc_hub/core/fixload.py): make a beta for those. "Since the release" is from the commit a release was built
from, as its build wrote it into the release (`source.json`) and recorded it (its attestation, which the workflow
checks with `gh attestation verify` against build.yml; a `source.json` without that record stops the quick fix), not
from its tag: any writer can move a tag. Since immutable releases came on, the `beta` release takes no new files, so it has no `source.json`: a quick fix
for the beta compares with the `beta` tag's commit, which stays where it was when GitHub refuses to move it, with a
warning on the run. So does a release made before `source.json`, or one whose file can't be fetched. A tag ruleset
(Settings, Rules: no update or deletion of `v*` and `beta`, for everyone but the release workflow) keeps the tags
themselves where they were made. If a fix's Python doesn't import, the backend runs its own; if the window never comes up with a fix,
the next start drops it and never offers it again.
