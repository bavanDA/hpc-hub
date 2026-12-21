//! Links open in the browser in front, not behind HPC Hub (2026-12-02, owner: "the tab will be open in background").
//!
//! On Wayland (GNOME, KDE) a program may only take the focus with a token from the window the person is using. The
//! opener plugin starts the browser without one, so GNOME opened the tab behind HPC Hub and only said "Chrome is
//! ready". On Linux the link goes through GTK with HPC Hub's own window, which hands the browser that token (X11 gets
//! the same through the startup notification). Windows and macOS bring the browser forward already: the opener.

/// Only web links: this is not a way to start programs or open files.
pub fn is_web(url: &str) -> bool {
    let lower = url.trim_start().to_ascii_lowercase();
    lower.starts_with("https://") || lower.starts_with("http://")
}

#[tauri::command]
pub async fn open_url(webview: tauri::Webview, app: tauri::AppHandle, url: String) -> Result<(), String> {
    crate::ipc::app_window(&webview)?;
    if !is_web(&url) {
        return Err("only web links open this way".into());
    }
    #[cfg(target_os = "linux")]
    {
        use tauri::Manager;
        if let Some(w) = app.get_webview_window("main") {
            let (tx, rx) = std::sync::mpsc::channel();
            let link = url.clone();
            // GTK only on its own thread; this command runs elsewhere (async), so waiting here is fine
            app.run_on_main_thread(move || {
                let done = w
                    .gtk_window()
                    .map_err(|e| e.to_string())
                    .and_then(|win| in_front(&win, &link));
                let _ = tx.send(done); // quiet: gone only if this command was dropped, then nobody waits
            })
            .map_err(|e| e.to_string())?;
            match rx.recv() {
                Ok(Ok(())) => return Ok(()),
                Ok(Err(e)) => crate::applog::note(&format!("a link didn't open through GTK, trying another way: {e}")),
                Err(_) => crate::applog::note("a link didn't open through GTK (no answer), trying another way"),
            }
            // GTK couldn't (no browser registered with it): xdg-open, as this computer has it
        }
        if crate::hostenv::changes(&env_vars()).is_some() {
            match xdg_open(&url) {
                Ok(()) => return Ok(()),
                Err(e) => crate::applog::note(&format!("a link didn't open with xdg-open, trying another way: {e}")),
            }
        }
    }
    let _ = &app; // quiet: not a Result; only Linux uses app
    tauri_plugin_opener::open_url(url, None::<&str>).map_err(|e| {
        crate::applog::note(&format!("a link didn't open: {e}"));
        e.to_string()
    })
}

#[cfg(target_os = "linux")]
fn env_vars() -> Vec<(String, String)> {
    std::env::vars_os()
        .filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?)))
        .collect()
}

/// xdg-open with this computer's environment, not the AppImage's (hostenv.rs).
#[cfg(target_os = "linux")]
fn xdg_open(url: &str) -> Result<(), String> {
    use std::process::{Command, Stdio};
    let mut cmd = Command::new("xdg-open");
    cmd.arg(url)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    for (key, value) in crate::hostenv::changes(&env_vars()).unwrap_or_default() {
        match value {
            Some(v) => cmd.env(key, v),
            None => cmd.env_remove(key),
        };
    }
    let mut child = cmd.spawn().map_err(|e| e.to_string())?;
    std::thread::spawn(move || child.wait()); // it may wait for the browser: reaped when it ends
    Ok(())
}

/// The browser, given GNOME's focus token. GTK 3 announces a startup id to the shell (gtk-shell), which GNOME takes as
/// a Wayland activation token; newer GLib passes it to the browser as XDG_ACTIVATION_TOKEN by itself, but the
/// AppImage's GLib (2.72, from the Ubuntu it is built on) only sets DESKTOP_STARTUP_ID, which a Wayland browser
/// doesn't read, so Chrome opened the tab behind HPC Hub (2026-12-02). The token is set here, whatever the GLib.
#[cfg(target_os = "linux")]
fn in_front(win: &gtk::ApplicationWindow, url: &str) -> Result<(), String> {
    use gtk::gio::prelude::*;
    use gtk::prelude::*;
    let scheme = url.split(':').next().unwrap_or("https").to_ascii_lowercase();
    let Some(browser) = gtk::gio::AppInfo::default_for_uri_scheme(&scheme) else {
        // no browser registered with GIO: GTK's own way, as before
        return gtk::show_uri_on_window(Some(win), url, gtk::current_event_time()).map_err(|e| e.to_string());
    };
    let Some(ctx) = WidgetExt::display(win).app_launch_context() else {
        return gtk::show_uri_on_window(Some(win), url, gtk::current_event_time()).map_err(|e| e.to_string());
    };
    ctx.set_timestamp(gtk::current_event_time());
    // the browser with this computer's libraries, not the AppImage's: with those it may not start at all
    // (2026-12-04 owner, Ubuntu 26.04: "the link when I click nothing happend")
    for (key, value) in crate::hostenv::changes(&env_vars()).unwrap_or_default() {
        match value {
            Some(v) => ctx.setenv(key, v),
            None => ctx.unsetenv(key),
        }
    }
    if let Some(token) = ctx.startup_notify_id(Some(&browser), &[gtk::gio::File::for_uri(url)]) {
        ctx.setenv("XDG_ACTIVATION_TOKEN", token.as_str());
        ctx.setenv("DESKTOP_STARTUP_ID", token.as_str());
    }
    browser.launch_uris(&[url], Some(&ctx)).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::is_web;

    #[test]
    fn only_web_links() {
        assert!(is_web("https://github.com/login/device"));
        assert!(is_web("HTTP://127.0.0.1:8080/"));
        for bad in [
            "file:///etc/passwd",
            "/home/jdoe/a.html",
            "javascript:alert(1)",
            "smb://x",
            "",
        ] {
            assert!(!is_web(bad), "{bad}");
        }
    }
}
