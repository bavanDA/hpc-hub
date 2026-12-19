# The fake VPN lab

HPC Hub's real VPN, sign-in and SSH code against a fake university, in CI (`.github/workflows/vpn-lab.yml`).
Nothing here reaches a real VPN, identity provider, Duo or cluster: names are made up (`example.edu`), the user is
`jdoe`, and the password, the RADIUS secret and the certificate authority are made for each run.

## What runs

```
 laptop (the CI runner: pytest,          "outside" 172.30.0.0/24             "campus" 10.20.0.0/24 (internal,
 HPC Hub's code, openconnect,                                                 no address of the laptop's)
 hpc-hub-vpn-tunnel, OpenSSH)
        |                                vpn.example.edu   gw-a   ocserv ---- NAT ---->  login.example.edu 10.20.0.11
        |--- 443 tcp/udp --------------> (password + Duo over RADIUS)                    OpenSSH sshd, PAM:
        |                                vpn4.example.edu  gw-sso ocserv ---- NAT --->   pam_radius_auth -> Duo
        |--- 443 tcp/udp --------------> (browser sign-in: OIDC in sso-v2 form)          dns.example.edu 10.20.0.53
        |                                asa.example.edu   asa.py (ASA quirks) -> 302    dnsmasq (split DNS)
        |--------------------------------> idp.example.edu   idp.py (OIDC provider, pages, web Duo)
        |--------------------------------> duo.example.edu   duo.py (RADIUS 1812 + HTTP 8080, counts pushes)
        |--------------------------------> login.example.edu campus22.py: port 22 opens, nothing answers
```

| Box | What it is | Why |
|---|---|---|
| gw-a | ocserv 1.6 (Debian forky), `auth = "radius[...]"` against duo.py | A university's AnyConnect gateway with password and Duo; the tunnel, DPD, DTLS, cookies and `occtl` are real |
| gw-sso | ocserv 1.6, `auth = "oidc[...,mode=browser]"` against idp.py | The browser sign-in SAML gateways use (Cisco's `sso-v2`): `sso-v2-login`, `acSamlv2Token`, `acSamlv2Error` (ocserv `src/worker-auth.c`, 1.6.0 and later, GnuTLS 3.8.2) |
| asa.py | A small AnyConnect XML answerer | What a Cisco ASA does and ocserv never does on command: 302 to another gateway, the error cookie, a cut-off answer, a web page instead of XML |
| idp.py | A tiny OpenID Connect provider | Two page shapes the sign-in window's fill-in script meets (`sso.py` STEP_JS): username page then password page; one box at a time with `#idSIButton9` and "Stay signed in?"; RS256 tokens, PKCE, the nonce |
| duo.py | One Duo for everything | RADIUS as a Duo authentication proxy speaks it (automatic push, or the menu as an Access-Challenge), the web sign-in's Duo page, and a count of every push with where it came from |
| login | OpenSSH sshd on the campus network | Keyboard-interactive through PAM: password, then Duo's menu (`1. Duo Push ...`) through pam_radius_auth to duo.py, and when Duo says no, its words as text with no question (pam_exec, as pam_duo sends them; the plan's own PAM module wasn't needed); the banner file the maintenance switch fills |
| dns | dnsmasq on the campus network | The campus name of login.example.edu, reached only through the VPN |
| campus22.py | login.example.edu off campus | The firewall takes port 22 and nothing answers (campus-check-open-port) |

`browser.py` stands in for HPC Hub's sign-in window where there is no screen: as openconnect's
`--external-browser` (Linux), named `hpc-hub-sso` like the real one, asking HPC Hub for the login over the askpass
socket; and for the app's sign-in page on Windows and macOS (the session's `web_login`).

## Fault switches (`lab.py`)

| Switch | How | Board bug |
|---|---|---|
| `no-data`, `no-data-one-way` | iptables on the gateway drops the tunnel's forwarded packets (both ways, or campus to laptop); TLS and DPD still answered; a tunnel started again carries data again | vpn-up-but-no-data, vpn-up-but-dead |
| `wifi-blip:N` | The gateway hears nothing from the laptop for N s | connection-drop-no-auto-reconnect |
| `gateway-unreachable:rst/drop` | 443 refused at once, or never answered | |
| `dtls-blocked` | UDP 443 dropped | |
| `kick` | `occtl terminate user jdoe` (the session and its cookie end) | auto-reconnect-surprise-duo |
| `dns:off` | The campus DNS stops | silent-connection-failures |
| `duo:<mode>` | approve, deny, after:N, timeout:N, disabled, locked, passcode:CODE; for every origin or one (vpn, ssh, web) | windows-duo-30s, duo-disabled-said-wrong-password |
| `duo-style vpn challenge` | The VPN's Duo as a menu (Access-Challenge) instead of an automatic push | |
| `campus22:<mode>` | silent, close, junk, late-greet:N, campus (on campus: forwarded to the real sshd) | campus-check-open-port |
| `asa:<mode>` | redirect, error-cookie, malformed-xml, portal-html, slow:N | yale-vpn-helper-vpn4 |
| `idp family/fault` | two-step, one-box; locked, error500, remember | |
| `maintenance` | The login node's banner says it is out of service, and every password is refused | maintenance-said-wrong-password |

## Bugs the lab found (strict xfail tests, product code untouched)

| Test | Bug | What happens |
|---|---|---|
| `test_a_wrong_vpn_password_says_the_vpn_refused_it` | vpn-wrong-password-said-cancelled (new) | The gateway asks the password again; `run_interactive` stops with "VPN login cancelled" (vpn.py:130) before `authenticate`'s rejectedPassword branch (vpn.py:361) is reached |
| `test_the_vpns_duo_menu_is_answered_as_duo_not_as_a_second_password` | vpn-duo-menu-as-password2 (new) | ocserv asks a RADIUS challenge (Duo's menu) as a field labelled "Password2:"; `prompts.classify` sees only the label, so the sign-in stops as a second password |
| `test_a_sign_in_window_that_cant_start_ends_the_sign_in_within_a_minute` | vpn-browser-spawn-fail-waits (new) | openconnect 9.12 says "Failed to spawn external browser" and waits on (hpke.c); HPC Hub reads that line only once openconnect ends, so the sign-in waits out 300 s |
| `test_the_apps_own_sign_in_page_signs_in_where_openconnect_cant`, `test_a_gateway_that_answers_302_hands_the_sign_in_to_another_host` | vpn-sso-ignores-webvpn-cookie (new) | ocserv gives the session only as `Set-Cookie: webvpn=` (an ASA also sends `<session-token>`); `vpn_sso.parse_session` reads only `<session-token>`, so the app's own sign-in page can't finish on ocserv though ocserv took it |
| `test_duo_saying_the_account_is_disabled_is_not_a_wrong_password` | duo-disabled-said-wrong-password (open on Ubuntu 24.04) | Duo's "account is disabled" comes as keyboard-interactive text with no question; Ubuntu 24.04's OpenSSH (9.6p1-3ubuntu13) shows that only with -v, so the session's check of ssh's messages never sees it and the card says wrong password |
| `test_a_denied_push_is_not_called_a_wrong_password` | duo-denied-said-wrong-password (new; the other side of duo-blamed-before-asked) | You deny the push, sshd asks the password again, and the session says the cluster didn't accept the password (and forgets it), though Duo's menu came after the right password |

## Run it

CI does it all (`vpn-lab.yml`): openconnect from apt, `cargo build --bin hpc-hub-vpn-tunnel` in `app/vpn-helper`, the
image (`docker build -t hpchub-vpnlab:latest tests/vpnlab/image`), the lab's names in `/etc/hosts`
(`python -m tests.vpnlab.lab hosts | sudo tee -a /etc/hosts`, the only step with root), then
`HPC_HUB_VPNLAB=1 python -m pytest tests/vpnlab`. Without `HPC_HUB_VPNLAB=1`, Docker or Linux every test here is
skipped and says why; with it, anything missing is a failure. `HPC_HUB_VPNLAB_LOGS=<folder>` keeps every
container's log.

What needs root, and where: the gateways' tun devices and iptables live inside their own containers (Docker gives
them `/dev/net/tun` and `NET_ADMIN`); HPC Hub's own VPN needs none (openconnect `--script-tun` into the userspace
`hpc-hub-vpn-tunnel`); only the names in `/etc/hosts` need sudo on the runner.

## Later phases (`fake-vpn-plan.md`)

Slurm behind the VPN (the fake Slurm cluster's images), certificate faults (new key, expired, wrong name, unknown
CA, no intermediate), MTU and ICMP, netem delay and loss, sleep (`docker pause` of a laptop container), the key page
with a delay, two windows racing Connect with `max-same-clients 1`, the GTK sign-in window under a virtual screen,
the Windows lab-lite (no Linux containers there), and the Android emulator.
