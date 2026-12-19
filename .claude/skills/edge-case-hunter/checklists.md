# Edge cases per feature area

Seeds for the hunter, from the project's bug history (215 board reports, 2026-12-18). Past bug names are the board's
names: read the matching fix commit and its test before writing a new one. Example values are made up.

## Every area

- Each outside call (ssh, files, sockets, subprocesses): fails at once, hangs past its limit, returns junk (empty,
  `null`, non-UTF-8, 10 MB, text that looks like the caller's own section marks or framing).
- Each state file (JSON, TOML): missing, empty, `null`, a list, truncated, from a newer version, not writable. Never
  read as empty and then written over.
- Two at once: the same RPC from two windows, or the phone and the desktop, in both orders.
- Sign-in: every test that can reach one asserts the fake Duo's push count (no surprise Duo).
- Raw errors: no Python or Rust exception text reaches the UI; assert on the RPC error shape.

## A1 VPN (`hpc_hub/connect/vpn*`, `app/vpn-helper`, `sso.rs`)
Tunnel up but no data; Wi-Fi blip of 3 s, 30 s, 5 min; port 22 opens but never greets; gateway RST vs silent drop;
gateway hands the tunnel to another name; certificate changed, expired, unknown CA; web sign-in page variants; a
waiting sign-in holding openconnect's browser port; VPN note empty, half written, PID reused; app replaced while the
VPN runs. Past: vpn-up-but-no-data, campus-check-open-port, vpn-note-reused-pid, vpn-note-unreadable,
yale-vpn-helper-vpn4, pkill-missing-or-hung.

## A2 Sign-in, Duo, keys (`connect/{session,askpass*,prompts,duo_*,login_check,key_added}`)
Duo menu with 1 to 3 options; push approved after 5, 29, 31, 61 s, denied, locked out; wrong password: one try only;
maintenance text then Permission denied is not "wrong password"; banners with non-UTF-8 and ANSI; key added a minute
ago; stale control socket; keyring locked or missing; askpass with no window. Past: duo-every-connect,
maintenance-said-wrong-password, duo-disabled-said-wrong-password, ssh-non-utf8-banner, ssh-control-no-timeout.

## A3 Sleep and reconnect (`connect/vpn_sleeps.py`, `core/ssh_keeper.py`, `api/sleep_*`)
Auto-reconnect never sends a Duo push or opens a sign-in page; two reconnects at once; the sleep watch survives a
lost D-Bus; an old timer fires in the next sleep; clock jumps; the health loop survives one exception; the first
squeue after wake with no answer means "can't tell", not "gone". Past: auto-reconnect-surprise-duo, health-loop-ends,
node-lost-after-sleep, sleep-old-timer-next-sleep.

## A4 Compute nodes and Slurm (`compute/*`, `connect/nodes.py`, `clusters/*`)
Slurm only on the login-shell PATH; squeue header with no rows, nothing with exit 0, a timeout, controller down;
mixed queues; node states with flags (`MIXED+DRAIN`, `DOWN*`, `alloc#`) and ranges; course group or `noalloc` as the
default account; SUs in thousandths; reservations; time strings `1-12:00:00`, `UNLIMITED`, `30`. Past:
slurm-not-on-path, course-group-billed, delta-cost-1000x, mixed-queue-read-as-smallest-node, salloc-hang-on-scancel.

## A5 Jobs (`compute/jobs.py`, `job_size.py`, `sizing/`)
0, 1 and 5,000 jobs; names with `|`, spaces, emoji; array and heterogeneous jobs; GPUs in every TRES form; sacct
without accounting storage (sizing says it can't tell); OOM, TIMEOUT, `CANCELLED by 0`; cancel that fails is shown.
Past: jobs-list-no-gpus, stop-job-failure-silent.

## A6 Usage and limits (`compute/usage/`, `compute/limits.py`)
Quota units T/G/M/K and none, "none" limits, over quota, a filesystem that hangs; SUs used past the allocation;
draining queue with jobs is up. Past: usage-storage-wrong-people, queue-draining-shown-down, full-disk-fails-results.

## A7 Terminals and tmux (`terminals/*`, `pty.rs`)
tmux missing or old; session ended vs not yet created; links and paths wrapped at every column, in bold or
backticks, with `:12:5` and trailing punctuation; 50 MB bursts; marks and history files damaged; monitor without
`/proc/net/dev`, with 0 disks, after 10,000 samples. Past: page-path-wrapped, terminal-wrapped-link-not-clickable,
session-ended-while-running, json-not-object-pages, monitor-bar-frozen.

## A8 Agent chats (`agents/chat_*`, `chats.py`, `newest.py`)
A new CLI version changes the working line, box border or first-start menu; queued messages; long pastes wrapped
in tags; transcript shrinks, is cleared, rotated, half written, 200 MB; paths in bold, code, wrapped. Past:
chat-reader-loop-on-shorter-file, chat-older-read-after-clear, chat-path-in-bold, chat-box-not-found, chat-answer-lost.

## A9 Agent tools, permissions, skills (`agents/{skills,permissions,research,catalog,agent_usage}`)
Node.js missing on the cluster; checksum mismatch; uninstall never removes chats (PROTECTED), also through symlinks;
`settings.json` not an object or with comments; skill target `/` or `~`, names with `..`; usage records from three
agent versions. Past: skills-root-target, codex-no-node, lock-thread-blocked.

## A10 Many-cluster runs, schedules, mailbox (`multirun/*`, `agents/schedules.py`, `ask_all.py`)
scrontab disabled; mailbox answer half written; two requests with one id; a cluster drops out mid-run; schedule at
02:00 across DST; schedule file valid JSON but not an object. Past: mailbox-answer-half-written, turbo-small-queue.

## A11 VS Code, Desktop, OnDemand (`compute/{vscode_job,desktop_job,vnc_bridge}.py`, `connect/ood.py`)
VS Code CLI missing or for another architecture; the job never starts; VNC password file readable by others; bridge
token reused; local port in use. Past: vscode-cli-missing.

## A12 Files and transfers (`files/*`, `core/{stall,downloads}.py`)
Names with newline, tab, leading dash, quotes, backslash, non-UTF-8, 255 bytes, `CON`/`aux.txt` on Windows, case-only
twins on macOS; symlink loops; 0-byte and stalled uploads (stall vs slow); disk full both sides; Stop really stops
the remote side; zip with `../` entries; `XDG_DOWNLOAD_DIR` odd. Past: transfer-stop-noop, upload-hangs-forever,
open-without-xdg-open.

## A13 Globus (`globus/*`)
Token expired, refresh refused, ConsentRequired; endpoint paused or offline; task states with faults; error bodies
that are HTML, empty or JSON without `message`; Connect Personal already running or missing. Past: globus-raw-errors.

## A14 Projects and chat copy (`projects/*`, `agents/chat_copy.py`)
`projects.json` damaged in every way (never read as empty and written over); two laptops change a project within a
second; clock skew; a file changing while copied; ssh sharing the backend's stdin. Past: damaged-list-overwritten,
backend-quit-chat-copy-ssh-stdin, chat-copy-file-changed-while-read.

## A15 Code editor (`code/*`)
Save when the file changed on the cluster (sha differs), was deleted, is not writable; non-UTF-8 opens read-only;
CRLF stays CRLF; BOM kept; quota full while saving leaves nothing half written.

## A16 Papers (`latex/*`)
latexmk missing, looping, waiting on input; detached HEAD, merge conflict, push rejected, gh missing; notes and
history files damaged; PDF names Windows refuses. Past: papers-miss-worktrees.

## A17 PDF and read aloud (`pdf/*`)
No internet for text to speech; worker dies mid-sentence; cache damaged or not writable; PDF without text. Past:
readaloud-worker, readaloud-damaged-cache.

## A18 Backup scratch (`backup/*`)
Never deletes, never follows links, never overwrites a newer file (properties of the plan and its commands); newline
names; files deleted during the scan; result file not an object. Past: backup-result-not-object.

## A19 Install, update, quick fix (`core/{quickfix,reset,settings_backup}.py`, `packaging/*`, `quickfix.rs`)
Stale feed, feed for another version, bad signature, a second copy of one fix, a fix that never starts; settings
backup with a wrong password, damaged, from a newer version. Past: quickfix-stale-feed, quickfix-second-copy,
update-error-hides-newer, reset-no-dialog.

## A20 App shell and RPC (`api/{server,hub}.py`, `core/{applog,text,single,app_settings}.py`, `app/src/rpc*.ts`)
An answer before `invoke` resolved; an error at once; an answer that can't be sent; the backend dies mid-call; stale
single-instance lock; log folder missing or full; non-UTF-8 in log reads; `en.json` text that refers to itself, a
missing key or placeholder. Past: rpc-fast-error-uncaught, rpc-answer-unsendable, text-self-reference-hang,
window-reader-non-utf8, backend-died-page-waits.

## A21 Reports and community (`core/{scrub,community}.py`, `server/report/*`)
Secrets in a 10 MB log never survive the scrubber; inbox answers 413, 429, 500 or an HTML page; three failed code
emails don't use up the day's codes. Past: waitlist-codes-spent-by-failed-mail, report-screenshot.

## A22 Phone app (`mobile/*`, `connect/vpn_android.py`, `core/pairing.py`)
Pairing QR with a wrong code, an old version, past its lifetime; `qrencode` missing or hanging; app killed and
restarted picks up logins with no Duo push. Past: qrencode-no-timeout.

## A23 Servers you add (`api/methods/servers.py`, `core/people.py`)
No sudo, sudo asking for a password, `requiretty`; names with capitals or a dot; removing yourself; the last admin;
banner text around the `@tag value` lines; 10,000 users from `getent`.
