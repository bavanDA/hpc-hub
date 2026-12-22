//! The VPN's web sign-in in a window of its own, like the GTK app's (hpc_hub/connect/ui/web_login.py): it loads
//! the sign-in page, fills the saved username and password (only on pages `may_fill` allows, once each, and
//! not after you clicked a link yourself), you approve Duo, and when the final URL is reached it reads the
//! token cookie and reports back to the main window ("sso-result"), which answers the backend's question.
//!
//! The password never passes through the UI: the backend hands the UI a one-time askpass token, and this module
//! asks the backend's askpass socket for the login with it (on Windows a port of 127.0.0.1, "tcp:127.0.0.1:<port>",
//! since there is no Unix socket). The page gets no IPC: no capability names its window, and every command checks
//! its caller (ipc.rs).

use std::io::{BufRead, BufReader, Read, Write};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, Emitter, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

const SETTLE: u64 = 2800; // ms before typing into a freshly loaded page (sign-in pages finish their scripts late)
const POLL: u64 = 800;
const SSO_USER: &str = "hpc-hub:sso-username";
const SSO_PASS: &str = "hpc-hub:sso-password";

/// One step per call: email page -> Next, password page -> Sign in. Returns what it did. A copy of STEP_JS in
/// hpc_hub/connect/sso.py (tests/api/test_sso.py checks they are the same); the four %s are filled in order.
const STEP_JS: &str = r#"
(function (u, p, doneUser, donePass) {
  // you used the page yourself while it was being filled in: HPC Hub stops and leaves the rest to you
  if (window.hpchubYours) return 'off';
  const shown = el => el && el.offsetParent !== null && !el.disabled;
  const pick = sel => [...document.querySelectorAll(sel)].find(shown);
  const set = (el, v) => {
    el.focus();
    // native setter + the events typing makes, so React/Backbone pages (Okta, Microsoft) take the value
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
    el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: v}));
    el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'End'}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    el.dispatchEvent(new Event('blur'));
  };
  // press Next / Sign in a moment later, once the page has taken the value ("cannot be left blank" otherwise)
  const submit = (el, v) => setTimeout(() => {
    if (window.hpchubYours) return;  // you clicked or typed meanwhile: it's yours to send
    // the page shows what is in the password box: it was emptied then, and nothing is typed back in or sent
    if (v === p && el.type !== 'password') return;
    if (el.value !== v) {
      if (v === p) filled.add(el);  // typed in again: still the app's, so still emptied when shown
      set(el, v);
    }
    const btn = pick('#idSIButton9, button[type=submit], input[type=submit]');
    if (btn) btn.click();
    else if (el.form) el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
    setTimeout(wipe, 3000);  // sent: the saved password doesn't stay in the box, even if the page stays
  }, 700);
  // The saved password is never shown (owner, 2026-12-02: someone at the computer could see it). A box the app
  // typed it into is emptied when it stops being a password box ("show password"), 3 s after Sign in, and when you
  // click or type in that box yourself (you type the password then). Any click or key of yours stops the filling
  // in. What you typed is yours and stays, and so does a box you send with Sign in or Enter (2026-12-04: every
  // click emptied the box, so Sign in sent it empty: "It make the password section empty!").
  const filled = window.hpchubFilled || (window.hpchubFilled = new WeakSet());
  const clear = el => {
    filled.delete(el);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, '');
    el.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const ours = el => filled.has(el) && el.value === p;
  const wipe = () => document.querySelectorAll('input').forEach(el => { if (ours(el)) clear(el); });
  const guard = () => {
    if (window.hpchubGuard) return;
    window.hpchubGuard = true;
    const yours = e => {
      if (!e.isTrusted) return;
      window.hpchubYours = true;
      const sends = e.type === 'keydown' && (e.key === 'Enter' || e.key === 'Tab');
      if (ours(e.target) && !sends) clear(e.target);
    };
    addEventListener('pointerdown', yours, true);
    addEventListener('keydown', yours, true);
    // emptied the moment the box stops being a password box, before the page draws it again (2026-12-07: a check
    // every 100 ms left it readable for a moment, longer on a slow or throttled page); the check stays as a backup
    new MutationObserver(changes => changes.forEach(c => {
      if (ours(c.target) && c.target.type !== 'password') clear(c.target);
    })).observe(document, {subtree: true, attributes: true, attributeFilter: ['type']});
    setInterval(() => document.querySelectorAll('input').forEach(el => {
      if (ours(el) && el.type !== 'password') clear(el);
    }), 100);
  };
  const user = pick('input[name=loginfmt], input[type=email], input[name=username], ' +
                    'input#username, input[name=j_username], input[name=identifier]');
  const pw = pick('input[type=password]');
  if (pw && p && !donePass) {
    if (user && u && !user.value) set(user, u);
    guard(); set(pw, p); filled.add(pw); submit(pw, p); return 'pass';
  }
  if (!pw && user && u && !doneUser) { set(user, u); submit(user, u); return 'user'; }
  // no password known (Remember password off): the username only, not sent, and you type the password
  if (pw && !p && user && u && !doneUser) { if (!user.value) set(user, u); return 'user'; }
  return '';
})(%s, %s, %s, %s);
"#;

/// Runs first on every page: notes a link you clicked yourself (GTK: LINK_CLICKED with a user gesture), so the
/// app stops filling in from then on ("forgot password"...). Kept for the tab's life in sessionStorage too.
const CLICKS_JS: &str = r#"
(function () {
  if (window.top !== window) return;
  let clicked = false;
  try { clicked = sessionStorage.getItem('hpc-hub-link') === '1'; } catch (e) {}
  document.addEventListener('click', function (e) {
    if (!e.isTrusted || !(e.target instanceof Element)) return;
    const a = e.target.closest('a[href]');
    const href = a ? a.getAttribute('href').trim() : '';
    if (!href || href[0] === '#' || /^javascript:/i.test(href)) return;
    clicked = true;
    try { sessionStorage.setItem('hpc-hub-link', '1'); } catch (e) {}
  }, true);
  Object.defineProperty(window, '__hpcHubLinkClicked', { value: function () { return clicked; } });
})();
"#;

const CLICKED: &str = "!!(window.__hpcHubLinkClicked && window.__hpcHubLinkClicked())";

/// Sign-in hosts outside the university's own site that may get the password (hpc_hub/connect/sso.py).
const SIGN_IN_HOSTS: [&str; 3] = [
    "login.microsoftonline.com",
    "login.microsoft.com",
    "accounts.google.com",
];

/// The part of a host name one owner holds, by the Public Suffix List (psl.rs): vpn.njit.edu -> njit.edu,
/// vpn.ox.ac.uk -> ox.ac.uk, jdoe.github.io -> jdoe.github.io; "" for a public suffix itself (github.io).
pub fn site(host: &str) -> String {
    crate::psl::registrable(host)
}

/// Type the password only over https, on the sign-in start page's own host or site or a known sign-in host, so a
/// link or redirect to another site never gets it (nor a neighbour on a shared suffix). A host
/// under the site counts only when its own site is that site: a public suffix under it (student pages) is someone
/// else's. Okta only as the university's own tenant.
pub fn may_fill(uri: &str, start: &str) -> bool {
    let Ok(page) = Url::parse(uri) else { return false };
    let host = page.host_str().unwrap_or("").to_lowercase();
    let start_host = Url::parse(start)
        .ok()
        .and_then(|u| u.host_str().map(str::to_lowercase))
        .unwrap_or_default();
    let home = site(&start_host);
    if page.scheme() != "https" || host.is_empty() {
        return false;
    }
    let okta = home
        .split('.')
        .next()
        .filter(|s| !s.is_empty())
        .map(|s| format!("{s}.okta.com"));
    SIGN_IN_HOSTS.contains(&host.as_str())
        || okta.as_deref() == Some(host.as_str())
        || (!start_host.is_empty() && host == start_host)
        || (!home.is_empty() && site(&host) == home)
}

fn decode(s: &str) -> String {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        let hex = |c: u8| (c as char).to_digit(16);
        if b[i] == b'%'
            && i + 2 < b.len()
            && let (Some(h), Some(l)) = (hex(b[i + 1]), hex(b[i + 2]))
        {
            out.push((h * 16 + l) as u8);
            i += 3;
            continue;
        }
        out.push(b[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

#[derive(Deserialize)]
pub struct Fill {
    socket: String,
    token: String,
}

/// What the backend's "web-login" question says (hpc_hub/api/hub.py web_login).
#[derive(Deserialize)]
pub struct SignIn {
    id: String,
    title: String,
    login_url: String,
    final_url: String,
    token_cookie: String,
    error_cookie: String,
    fill: Option<Fill>,
}

#[derive(Clone, Serialize)]
struct Done {
    id: String,
    token: String,
    error: String,
}

#[derive(Clone, Serialize)]
struct Status {
    id: String,
    text: String,
}

#[derive(Default)]
struct Run {
    id: String,
    start: String,
    final_url: String,
    token_cookie: String,
    error_cookie: String,
    username: String,
    password: String,
    done_user: bool,
    done_pass: bool,
    off: bool, // you clicked a link yourself: from then on you type
    timer: bool,
    reading: bool,
    finished: bool,
}

type Shared = Arc<Mutex<Run>>;

fn label(id: &str) -> String {
    format!("sso-{id}")
}

/// The saved login from the backend's askpass server: one JSON line each way, with the one-time token.
/// None when there is none; why goes in window.log (never the token or the answer): before 2026-12-06 a sign-in
/// that filled in nothing left no trace of why.
fn ask(fill: &Fill, prompt: &str) -> Option<String> {
    asked(fill, prompt)
        .inspect_err(|why| crate::applog::note(&format!("sign-in: no {prompt} to fill in: {why}")))
        .ok()
}

fn asked(fill: &Fill, prompt: &str) -> Result<String, String> {
    let line = serde_json::json!({"token": fill.token, "prompt": prompt}).to_string();
    fn fail(what: &'static str) -> impl Fn(std::io::Error) -> String {
        move |e| format!("{what}: {e}")
    }
    if let Some(addr) = fill.socket.strip_prefix("tcp:") {
        let addr: std::net::SocketAddr = addr.parse().map_err(|_| "the helper's address can't be read")?;
        if !addr.ip().is_loopback() {
            return Err("the helper isn't on this computer".into()); // the token only ever goes to this computer
        }
        let sock = std::net::TcpStream::connect_timeout(&addr, Duration::from_secs(5)).map_err(fail("connecting"))?;
        sock.set_read_timeout(Some(Duration::from_secs(10)))
            .map_err(fail("setting a time limit"))?;
        return talk(sock, &line);
    }
    #[cfg(unix)]
    {
        let sock = std::os::unix::net::UnixStream::connect(&fill.socket).map_err(fail("connecting"))?;
        sock.set_read_timeout(Some(Duration::from_secs(10)))
            .map_err(fail("setting a time limit"))?;
        talk(sock, &line)
    }
    #[cfg(not(unix))]
    Err("the helper's address isn't tcp: on this system".into())
}

fn talk(mut sock: impl Read + Write, line: &str) -> Result<String, String> {
    sock.write_all(format!("{line}\n").as_bytes())
        .map_err(|e| format!("asking: {e}"))?;
    let mut reply = String::new();
    BufReader::new(sock)
        .read_line(&mut reply)
        .map_err(|e| format!("reading the answer: {e}"))?;
    let v: serde_json::Value = serde_json::from_str(&reply).map_err(|_| "the answer isn't JSON")?;
    match (v["ok"].as_bool(), v["answer"].as_str()) {
        (Some(true), Some(answer)) => Ok(answer.to_string()),
        (Some(false), _) => Err("the helper said no (none saved, or the token was used up)".into()),
        _ => Err("the answer has no ok and answer".into()),
    }
}

/// The run, even after a panic in a thread that held it: the sign-in carries on rather than stopping dead.
fn lock(run: &Shared) -> std::sync::MutexGuard<'_, Run> {
    crate::applog::lock(run, "the sign-in window's state")
}

fn status(app: &AppHandle, run: &Shared, text: &str) {
    let id = lock(run).id.clone();
    if let Err(e) = app.emit_to("main", "sso-status", Status { id, text: text.into() }) {
        crate::applog::note(&format!("sign-in: its status couldn't reach the page: {e}"));
    }
}

/// Report once: the token, or why there is none. The login is forgotten here.
fn finish(app: &AppHandle, run: &Shared, token: String, error: &str) {
    let mut r = lock(run);
    if r.finished {
        return;
    }
    r.finished = true;
    r.password.clear();
    let done = Done {
        id: r.id.clone(),
        token,
        error: error.into(),
    };
    drop(r);
    let how = if done.token.is_empty() {
        format!("no token: {}", done.error)
    } else {
        "got the token".into()
    };
    crate::applog::note(&format!("sign-in {}: {how}", done.id));
    // the VPN waits for this answer: when it can't be given, the log says so
    if let Err(e) = app.emit_to("main", "sso-result", done) {
        crate::applog::note(&format!("sign-in: its result couldn't reach the page: {e}"));
    }
}

/// Something is left to fill in: the password, or with none known (Remember password off) the username only.
fn fills(r: &Run) -> bool {
    !r.done_pass && (!r.password.is_empty() || (!r.username.is_empty() && !r.done_user))
}

fn later(w: &WebviewWindow, run: &Shared, ms: u64) {
    lock(run).timer = true;
    let (w, run) = (w.clone(), run.clone());
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(ms));
        step(&w, &run);
    });
}

fn step(w: &WebviewWindow, run: &Shared) {
    // asked before taking the lock: it waits for the main thread, which may be waiting for the lock
    let uri = w.url().map(|u| u.to_string()).unwrap_or_default();
    let script = {
        let mut r = lock(run);
        r.timer = false;
        if !fills(&r) || r.off || r.finished {
            return;
        }
        if !may_fill(&uri, &r.start) {
            drop(r);
            later(w, run, POLL); // not a page we trust with the password; it may redirect to one
            return;
        }
        let host = Url::parse(&uri)
            .ok()
            .and_then(|u| u.host_str().map(String::from))
            .unwrap_or_default();
        let json = |s: &str| serde_json::to_string(s).unwrap_or_default();
        let mut fill = STEP_JS.trim().to_string();
        for value in [
            json(&r.username),
            json(&r.password),
            r.done_user.to_string(),
            r.done_pass.to_string(),
        ] {
            fill = fill.replacen("%s", &value, 1);
        }
        // the page may have moved on since the check: fill in only if it is still on the host that was checked
        format!(
            "(function () {{ if ({CLICKED}) return 'off'; \
             if (location.protocol !== 'https:' || location.hostname !== {}) return ''; return {fill} }})()",
            json(&host)
        )
    };
    let (w2, run2) = (w.clone(), run.clone());
    let sent = w.eval_with_callback(script, move |out| stepped(&w2, &run2, &out));
    if sent.is_err() {
        later(w, run, POLL);
    }
}

fn stepped(w: &WebviewWindow, run: &Shared, out: &str) {
    let did: String = serde_json::from_str(out).unwrap_or_default(); // not a word it knows: look again (below)
    let mut r = lock(run);
    match did.as_str() {
        "off" => r.off = true,
        "pass" => {
            r.done_pass = true;
            drop(r);
            status(w.app_handle(), run, "Password sent. Approve Duo on your phone.");
        }
        "user" => {
            r.done_user = true;
            drop(r);
            later(w, run, SETTLE); // after the username, let the password page settle before typing
        }
        _ => {
            let waiting = r.timer;
            drop(r);
            if !waiting {
                later(w, run, POLL); // no field yet: look again soon
            }
        }
    }
}

fn loaded(w: &WebviewWindow, run: &Shared, url: &Url) {
    let mut r = lock(run);
    if r.finished {
        return;
    }
    if !r.final_url.is_empty() && url.as_str().starts_with(&r.final_url) {
        if r.reading {
            return;
        }
        r.reading = true;
        let (final_url, token_name, error_name) = (r.final_url.clone(), r.token_cookie.clone(), r.error_cookie.clone());
        drop(r);
        status(w.app_handle(), run, "Signed in. Connecting…");
        let (w, run) = (w.clone(), run.clone());
        // off the main thread: reading cookies waits for the webview (and deadlocks there on Windows)
        std::thread::spawn(move || {
            let jar = Url::parse(&final_url)
                .map_err(|e| e.to_string())
                .and_then(|u| w.cookies_for_url(u).map_err(|e| e.to_string()));
            let (token, error) = match jar {
                Ok(jar) => {
                    let get = |name: &str| {
                        jar.iter()
                            .find(|c| c.name() == name)
                            .map(|c| c.value().to_string())
                            .unwrap_or_default()
                    };
                    let token = get(&token_name);
                    let error = decode(&get(&error_name));
                    let error = if token.is_empty() && error.is_empty() {
                        "No sign-in token from the site".to_string()
                    } else {
                        error
                    };
                    (token, error)
                }
                Err(e) => (String::new(), e),
            };
            let error = if token.is_empty() { error } else { String::new() };
            finish(w.app_handle(), &run, token, &error);
            if let Err(e) = w.destroy() {
                crate::applog::note(&format!("sign-in: its window couldn't be closed: {e}"));
            }
        });
        return;
    }
    let start = fills(&r) && !r.timer;
    drop(r);
    if start {
        later(w, run, SETTLE);
    }
}

/// A navigation is about to leave the page: if you clicked a link there, stop filling in. Only web pages.
fn navigating(app: &AppHandle, run: &Shared, url: &Url) -> bool {
    if !matches!(url.scheme(), "https" | "http" | "about" | "blob" | "data") {
        return false;
    }
    let (id, active) = {
        let r = lock(run);
        (
            r.id.clone(),
            !r.password.is_empty() && !r.done_pass && !r.off && !r.finished,
        )
    };
    if active && let Some(w) = app.get_webview_window(&label(&id)) {
        let run = run.clone();
        let asked = w.eval_with_callback(CLICKED, move |out| {
            if out.trim() == "true" {
                lock(&run).off = true;
            }
        });
        if let Err(e) = asked {
            crate::applog::note(&format!("sign-in: can't tell whether you clicked a link: {e}"));
        }
    }
    true
}

fn good_id(id: &str) -> Result<(), String> {
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric()) {
        return Err("Bad sign-in id".into());
    }
    Ok(())
}

/// Open the sign-in window for one "web-login" question (a second call for the same one just shows it).
#[tauri::command]
pub async fn sso_open(app: AppHandle, webview: tauri::Webview, req: SignIn) -> Result<(), String> {
    crate::ipc::main_window(&webview)?;
    good_id(&req.id)?;
    if let Some(w) = app.get_webview_window(&label(&req.id)) {
        if let Err(e) = w.set_focus() {
            crate::applog::note(&format!("sign-in: its window couldn't come to the front: {e}"));
        }
        return Ok(());
    }
    let url = Url::parse(&req.login_url).map_err(|e| e.to_string())?;
    if url.scheme() != "https" {
        return Err("The sign-in page is not https".into());
    }
    let (username, password) = match &req.fill {
        Some(fill) => (
            ask(fill, SSO_USER).unwrap_or_default(),
            ask(fill, SSO_PASS).unwrap_or_default(),
        ),
        None => (String::new(), String::new()),
    };
    let run: Shared = Arc::new(Mutex::new(Run {
        id: req.id.clone(),
        start: req.login_url.clone(),
        final_url: req.final_url,
        token_cookie: req.token_cookie,
        error_cookie: req.error_cookie,
        username,
        password,
        ..Run::default()
    }));
    let (nav_app, nav_run, load_run) = (app.clone(), run.clone(), run.clone());
    #[allow(unused_mut)]
    let mut builder = WebviewWindowBuilder::new(&app, label(&req.id), WebviewUrl::External(url))
        .title(&req.title)
        .inner_size(560.0, 780.0)
        .focused(true)
        .initialization_script(CLICKS_JS)
        .on_navigation(move |url| navigating(&nav_app, &nav_run, url))
        .on_page_load(move |w, p| {
            if p.event() == PageLoadEvent::Finished {
                loaded(&w, &load_run, p.url());
            }
        });
    #[cfg(not(target_os = "macos"))]
    match app.path().app_local_data_dir() {
        // its own cookies, kept between runs, so Okta or Microsoft can remember you like a browser does
        Ok(dir) => builder = builder.data_directory(dir.join("sign-in")),
        Err(e) => crate::applog::note(&format!("sign-in: no folder to keep its cookies in: {e}")),
    }
    let w = builder.build().map_err(|e| {
        crate::applog::note(&format!("sign-in: its window couldn't open: {e}"));
        e.to_string()
    })?;
    let (close_app, close_run) = (app.clone(), run.clone());
    w.on_window_event(move |e| {
        if matches!(e, WindowEvent::Destroyed) {
            finish(&close_app, &close_run, String::new(), "Sign-in cancelled");
        }
    });
    Ok(())
}

#[tauri::command]
pub fn sso_show(app: AppHandle, webview: tauri::Webview, id: String) -> Result<(), String> {
    crate::ipc::main_window(&webview)?;
    good_id(&id)?;
    if let Some(w) = app.get_webview_window(&label(&id))
        && let Err(e) = w.unminimize().and_then(|_| w.set_focus())
    {
        crate::applog::note(&format!("sign-in: its window couldn't come to the front: {e}"));
    }
    Ok(())
}

/// Close the window (the question was cancelled or answered elsewhere).
#[tauri::command]
pub fn sso_close(app: AppHandle, webview: tauri::Webview, id: String) -> Result<(), String> {
    crate::ipc::main_window(&webview)?;
    good_id(&id)?;
    if let Some(w) = app.get_webview_window(&label(&id))
        && let Err(e) = w.destroy()
    {
        crate::applog::note(&format!("sign-in: its window couldn't be closed: {e}"));
    }
    Ok(())
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct KeyPageWindow {
    label: String,
    url: String,
    proxy: String,
}

#[derive(Debug, PartialEq, Eq)]
enum KeyPageAction {
    Reuse(String),
    Replace(String),
    Create,
}

static KEY_PAGE: Mutex<Option<KeyPageWindow>> = Mutex::new(None);
static KEY_PAGE_SEQ: AtomicU64 = AtomicU64::new(0);
static KEY_PAGE_GATE: OnceLock<tauri::async_runtime::Mutex<()>> = OnceLock::new();

/// Decide whether an open key-page window can be brought to the front, must be replaced (proxy or URL changed),
/// or a fresh one should be opened.
fn plan_key_page(current: Option<&KeyPageWindow>, url: &str, proxy_url: &str) -> KeyPageAction {
    match current {
        Some(prev) if prev.url == url && prev.proxy == proxy_url => KeyPageAction::Reuse(prev.label.clone()),
        Some(prev) => KeyPageAction::Replace(prev.label.clone()),
        None => KeyPageAction::Create,
    }
}

fn next_key_page_label() -> String {
    format!("key-page-{}", KEY_PAGE_SEQ.fetch_add(1, Ordering::Relaxed) + 1)
}

/// Open a cluster's SSH key upload page (e.g. Yale's sshkeys.ycrc.yale.edu) in an in-app window routed through
/// HPC Hub's loopback HTTP CONNECT proxy so it works over the no-admin VPN without touching system proxy settings.
#[tauri::command]
pub async fn open_key_page(
    app: AppHandle,
    webview: tauri::Webview,
    url: String,
    proxy_url: String,
    title: String,
) -> Result<(), String> {
    crate::ipc::main_window(&webview)?;
    let page = Url::parse(&url).map_err(|e| e.to_string())?;
    if page.scheme() != "https" {
        return Err("The key page is not https".into());
    }
    let proxy = Url::parse(&proxy_url).map_err(|e| e.to_string())?;
    if proxy.scheme() != "http" || proxy.host_str() != Some("127.0.0.1") || proxy.port().is_none() {
        return Err("The proxy must be on 127.0.0.1".into());
    }
    // Serialize opens (e.g. auto-open when VPN comes up + clicking Open key page) so WebView2 never races.
    let _gate = KEY_PAGE_GATE
        .get_or_init(|| tauri::async_runtime::Mutex::new(()))
        .lock()
        .await;
    let current = crate::applog::lock(&KEY_PAGE, "the key page window").clone();
    match plan_key_page(current.as_ref(), &url, &proxy_url) {
        KeyPageAction::Reuse(existing) => {
            if let Some(w) = app.get_webview_window(&existing) {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
                return Ok(());
            }
        }
        KeyPageAction::Replace(existing) => {
            if let Some(old) = app.get_webview_window(&existing) {
                let _ = old.destroy();
                // destroy() is asynchronous on Windows WebView2: wait briefly so it releases the shared data_directory
                let wait_app = app.clone();
                let wait_label = existing.clone();
                let _ = tauri::async_runtime::spawn_blocking(move || {
                    for _ in 0..40 {
                        if wait_app.get_webview_window(&wait_label).is_none() {
                            break;
                        }
                        std::thread::sleep(Duration::from_millis(25));
                    }
                })
                .await;
            }
        }
        KeyPageAction::Create => {}
    }
    // Unique label per window so an async destroy on Windows can never collide with "label already exists".
    let label = next_key_page_label();
    #[allow(unused_mut)]
    let mut builder = WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(page))
        .title(&title)
        .inner_size(960.0, 760.0)
        .focused(true)
        // macOS: Tauri takes the proxy there only with its macos-proxy feature (macOS 14+), which HPC Hub leaves off
        // (macOS is low priority), so the page goes direct there
        .proxy_url(proxy);
    // a folder of its own, not the sign-in window's: WebView2 refuses a second environment with other browser
    // args (this proxy) on a folder while the first one lives (review of PR #17)
    #[cfg(not(target_os = "macos"))]
    match app.path().app_local_data_dir() {
        Ok(dir) => builder = builder.data_directory(dir.join("key-page")),
        Err(e) => crate::applog::note(&format!("key-page: no folder to keep its cookies in: {e}")),
    }
    let w = builder.build().map_err(|e| {
        crate::applog::note(&format!("key-page: window couldn't open: {e}"));
        e.to_string()
    })?;
    *crate::applog::lock(&KEY_PAGE, "the key page window") = Some(KeyPageWindow {
        label: label.clone(),
        url,
        proxy: proxy_url,
    });
    let clear_label = label;
    w.on_window_event(move |e| {
        if matches!(e, WindowEvent::Destroyed) {
            let mut cur = crate::applog::lock(&KEY_PAGE, "the key page window");
            if cur.as_ref().is_some_and(|k| k.label == clear_label) {
                *cur = None;
            }
        }
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A stand-in for the backend's askpass server on 127.0.0.1 (Windows): answers one line, if the token fits.
    fn askpass_on_loopback(token: &'static str, answer: &'static str) -> String {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            for conn in listener.incoming().take(3) {
                let mut conn = conn.unwrap();
                let mut line = String::new();
                BufReader::new(conn.try_clone().unwrap()).read_line(&mut line).unwrap();
                let req: serde_json::Value = serde_json::from_str(&line).unwrap();
                let ok = req["token"] == token;
                let reply = serde_json::json!({"ok": ok, "answer": if ok { answer } else { "" }});
                conn.write_all(format!("{reply}\n").as_bytes()).unwrap();
            }
        });
        format!("tcp:127.0.0.1:{port}")
    }

    #[test]
    fn asks_over_loopback() {
        let socket = askpass_on_loopback("t0", "s3cret");
        let fill = |token: &str| Fill {
            socket: socket.clone(),
            token: token.into(),
        };
        assert_eq!(ask(&fill("t0"), SSO_PASS).as_deref(), Some("s3cret"));
        assert_eq!(ask(&fill("guess"), SSO_PASS), None);
        let away = Fill {
            socket: "tcp:192.0.2.1:9".into(),
            token: "t0".into(),
        };
        assert_eq!(ask(&away, SSO_PASS), None, "never sends the token off this computer");
        let junk = Fill {
            socket: "tcp:not-an-address".into(),
            token: "t0".into(),
        };
        assert_eq!(ask(&junk, SSO_PASS), None);
    }

    /// 2026-12-06: a sign-in that filled in nothing left no trace of why. The reason is logged, never the token.
    #[test]
    fn why_nothing_was_filled_in_goes_in_the_log() {
        let socket = askpass_on_loopback("t1", "s3cret");
        assert_eq!(
            ask(
                &Fill {
                    socket,
                    token: "wrong-t1".into()
                },
                SSO_USER
            ),
            None
        );
        let away = Fill {
            socket: "tcp:192.0.2.1:9".into(),
            token: "t1-away".into(),
        };
        assert_eq!(ask(&away, SSO_USER), None);
        let log = crate::applog::read();
        assert!(
            log.contains("sign-in: no hpc-hub:sso-username to fill in: the helper said no"),
            "{log}"
        );
        assert!(log.contains("sign-in: no hpc-hub:sso-username to fill in: the helper isn't on this computer"));
        assert!(!log.contains("wrong-t1") && !log.contains("t1-away") && !log.contains("s3cret"));
    }

    #[test]
    fn password_only_goes_to_the_sign_in_site() {
        // the same cases as tests/connect/test_vpn_sso.py
        let start = "https://vpn.uni.edu/+CSCOE+/saml/sp/login?tgname=x";
        assert_eq!(site("vpn.uni.edu"), "uni.edu");
        assert_eq!(site("vpn.ox.ac.uk"), "ox.ac.uk");
        assert!(may_fill("https://idp.uni.edu/login", start));
        assert!(may_fill("https://login.microsoftonline.com/abc/saml2", start));
        assert!(!may_fill("http://idp.uni.edu/login", start));
        assert!(!may_fill("https://uni.edu.evil.example/login", start));
        assert!(!may_fill("https://evil.example/?next=uni.edu", start));
        assert!(may_fill("https://uni.okta.com/app/saml", start));
        assert!(!may_fill("https://other.okta.com/app/saml", start));
        assert!(!may_fill("not a url", start));
        assert!(!may_fill("https://idp.uni.edu/login", "about:blank"));
    }

    /// The site is the registrable domain by the Public Suffix List, not the last two or three
    /// labels. tests/connect/psl_cases.json: the list's own tests and HPC Hub's cases (psl.py answers them too).
    #[test]
    fn site_is_the_registrable_domain() {
        let doc: serde_json::Value =
            serde_json::from_str(include_str!("../../../tests/connect/psl_cases.json")).unwrap();
        for case in doc["official"]
            .as_array()
            .unwrap()
            .iter()
            .chain(doc["ours"].as_array().unwrap())
        {
            let (host, want) = (case[0].as_str().unwrap(), case[1].as_str().unwrap());
            assert_eq!(site(host), want, "{host}");
        }
    }

    /// Hosts on a shared suffix belong to different owners (any school under k12.tx.us, any page on github.io,
    /// any Okta tenant): a neighbour never gets the password (the same cases as tests/connect/test_vpn_sso.py).
    #[test]
    fn the_password_never_goes_to_a_neighbour_on_a_shared_suffix() {
        for (start, neighbour, own) in [
            (
                "https://vpn.uni.k12.tx.us/",
                "https://other.k12.tx.us/login",
                "https://idp.uni.k12.tx.us/",
            ),
            (
                "https://vpn.uni.gob.mx/",
                "https://other.gob.mx/",
                "https://sso.uni.gob.mx/",
            ),
            (
                "https://jdoe.github.io/vpn",
                "https://other.github.io/",
                "https://jdoe.github.io/idp",
            ),
            (
                "https://sso.uni.herokuapp.com/",
                "https://other.herokuapp.com/",
                "https://idp.uni.herokuapp.com/",
            ),
            (
                "https://uni.okta.com/app/vpn",
                "https://other.okta.com/",
                "https://uni.okta.com/login",
            ),
            (
                "https://github.io/",
                "https://other.github.io/",
                "https://github.io/login",
            ),
            // a public suffix under the university's own domain (student pages): someone else's site
            (
                "https://vpn.rit.edu/",
                "https://other.git-pages.rit.edu/login",
                "https://idp.rit.edu/",
            ),
            ("https://vpn.rit.edu/", "https://git-pages.rit.edu/", "https://rit.edu/"),
            (
                "https://vpn.amazonaws.com/",
                "https://other.us-east-1.elb.amazonaws.com/",
                "https://sso.amazonaws.com/",
            ),
        ] {
            assert!(!may_fill(neighbour, start), "{neighbour} from {start}");
            assert!(may_fill(own, start), "{own} from {start}");
        }
    }

    #[test]
    fn error_cookie_is_unescaped() {
        assert_eq!(decode("Account%20locked%21"), "Account locked!");
        assert_eq!(decode("50%"), "50%");
        assert_eq!(decode("%zz"), "%zz");
    }

    #[test]
    fn key_page_reuses_same_window_and_uses_unique_labels() {
        let open = KeyPageWindow {
            label: "key-page-1".into(),
            url: "https://sshkeys.ycrc.yale.edu/".into(),
            proxy: "http://127.0.0.1:41000".into(),
        };
        assert_eq!(plan_key_page(None, &open.url, &open.proxy), KeyPageAction::Create);
        assert_eq!(
            plan_key_page(Some(&open), &open.url, &open.proxy),
            KeyPageAction::Reuse("key-page-1".into())
        );
        // Reconnected VPN gave a new loopback proxy port -> must replace the old window
        assert_eq!(
            plan_key_page(Some(&open), &open.url, "http://127.0.0.1:41001"),
            KeyPageAction::Replace("key-page-1".into())
        );
        // Different key page URL -> must replace
        assert_eq!(
            plan_key_page(Some(&open), "https://other.example/keys", &open.proxy),
            KeyPageAction::Replace("key-page-1".into())
        );
        // Each newly built window gets a distinct label so async destroy never collides
        let a = next_key_page_label();
        let b = next_key_page_label();
        assert_ne!(a, b);
        assert!(a.starts_with("key-page-") && b.starts_with("key-page-"));
    }
}

/// Property tests (proptest, fixed seed) of may_fill's promise: "Type the password only over https, on the sign-in
/// start page's own site or a known sign-in host, so a link or redirect to another site never gets it."
#[cfg(test)]
mod props {
    use proptest::prelude::*;
    use proptest::test_runner::RngSeed;

    use super::{may_fill, site};

    fn settings(seed: u64) -> ProptestConfig {
        ProptestConfig {
            cases: 512,
            rng_seed: RngSeed::Fixed(seed),
            failure_persistence: None,
            ..ProptestConfig::default()
        }
    }

    fn label() -> impl Strategy<Value = String> {
        "[a-z0-9]([a-z0-9-]{0,8}[a-z0-9])?"
    }

    proptest! {
        #![proptest_config(settings(2201))]

        #[test]
        fn the_password_goes_only_to_the_universitys_own_site_over_https(
            school in label(),
            tld in prop_oneof![Just("edu"), Just("org"), Just("ac.uk"), Just("edu.au"), Just("de")],
            sub in proptest::collection::vec(label(), 0..3),
            start_sub in proptest::collection::vec(label(), 1..3),
            path in "(/[a-zA-Z0-9._~-]{0,8}){0,3}(\\?[a-z=&]{0,10})?"
        ) {
            let home = format!("{school}.{tld}");
            // a school named like a public suffix under its country (co.uk, nsw.edu.au) owns no site there
            prop_assume!(site(&home) == home);
            let start_host = format!("{}.{home}", start_sub.join("."));
            prop_assert_eq!(site(&start_host), home.clone());
            let start = format!("https://{start_host}/");
            let page = if sub.is_empty() {
                format!("https://{home}{path}")
            } else {
                format!("https://{}.{home}{path}", sub.join("."))
            };
            prop_assert!(may_fill(&page, &start), "{}", page);
            prop_assert!(may_fill(&page.to_ascii_uppercase(), &start), "{}", page);
            let microsoft = format!("https://login.microsoftonline.com{path}");
            prop_assert!(may_fill(&microsoft, &start), "{}", microsoft);
            prop_assert!(!may_fill(&page.replacen("https://", "http://", 1), &start), "{}", page);
            // another site that only looks like it
            for evil in [
                format!("https://{home}.evil.example{path}"),
                format!("https://evil{home}{path}"),
                format!("https://{home}@evil.example{path}"),
                format!("https://evil.example/{home}"),
                format!("https://evil.example{path}#.{home}"),
                format!("https://evil.example\\@{home}/"),
                format!("https://x{school}.okta.com/"),
                format!("https://{school}-{tld}.example.com/"),
                format!("javascript://{home}/%0aalert(1)"),
            ] {
                prop_assert!(!may_fill(&evil, &start), "{}", evil);
            }
        }
    }
}
