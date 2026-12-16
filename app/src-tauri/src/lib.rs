//! HPC Hub's window. The Python backend runs as a child process (backend.rs) and talks JSON-RPC with the UI;
//! terminals run in PTYs (pty.rs). See docs/design/tauri.md.

mod clipboard_files;
mod links;
mod app_menu;
mod applog;
mod hostenv;
mod backend;
pub mod fonts;
mod pty;
mod quickfix;
mod screen_fit;
mod sso;
mod window_crash;

use tauri::{Manager, RunEvent};

/// The Microsoft Store build (the cargo feature "store", docs/microsoft-store.md): the Store installs every update,
/// so HPC Hub never looks for one, never installs one and uses no quick fix (downloaded code). The backend is told
/// too (HPC_HUB_STORE, hpc_hub/core/quickfix.py).
const STORE: bool = cfg!(feature = "store");

/// Whether this is the Microsoft Store build: the window then shows no update buttons (app/src/components/app/store.ts).
#[tauri::command]
fn store_build() -> bool {
    STORE
}

/// Before an update is installed: stop the backend, so the installer can replace its program (Windows can't replace
/// a running .exe). Connections on the cluster (tmux, jobs) keep running; the new version picks them up.
#[tauri::command]
fn update_ready(app: tauri::AppHandle) {
    backend::stop(&app);
}

/// After an update: HPC Hub starts again. On Linux (the AppImage) the new copy starts once this one has quit, the
/// way the desktop starts it: Tauri's own restart starts it while this copy still runs and with the AppImage's
/// settings (2026-12-04 owner: "when the app get update, it won't open auto"). Elsewhere, Tauri's restart.
#[tauri::command]
fn restart_app(app: tauri::AppHandle) {
    #[cfg(target_os = "linux")]
    if let Some(image) = std::env::var_os("APPIMAGE") {
        match start_after_exit(&image) {
            Ok(()) => {
                app.exit(0);
                return;
            }
            Err(e) => applog::note(&format!("the updated AppImage can't be started after this one quits: {e}")),
        }
    }
    app.request_restart();
}

/// $1: this copy's process, $2: the program. Waits for $1 to end (a zombie counts as ended: it holds nothing), at
/// most 30 s, then starts $2.
#[cfg(any(target_os = "linux", test))]
const AFTER_EXIT: &str = r#"i=0
while s=$(ps -o stat= -p "$1" 2>/dev/null) && [ "${s#Z}" = "$s" ] && [ $i -lt 150 ]; do sleep 0.2; i=$((i+1)); done
exec "$2""#;

/// The updated AppImage, started on its own once this copy has quit, with this computer's environment (hostenv.rs)
/// and without the old mount's names: the AppImage sets its own.
#[cfg(target_os = "linux")]
fn start_after_exit(image: &std::ffi::OsStr) -> std::io::Result<()> {
    use std::os::unix::process::CommandExt;
    use std::process::{Command, Stdio};
    let mut cmd = Command::new("/bin/sh");
    cmd.args(["-c", AFTER_EXIT, "sh"]).arg(std::process::id().to_string()).arg(image);
    // its output to window.log, not nowhere: the copy started here had none, so when it closed by itself nothing
    // said why (2026-12-06). exec keeps these, so the new window and its backend write there
    let out = applog::open().map(Stdio::from).unwrap_or_else(Stdio::null);
    let err = applog::open().map(Stdio::from).unwrap_or_else(Stdio::null);
    applog::note("HPC Hub restarts for an update");
    cmd.stdin(Stdio::null()).stdout(out).stderr(err).process_group(0);
    let vars: Vec<(String, String)> =
        std::env::vars_os().filter_map(|(k, v)| Some((k.into_string().ok()?, v.into_string().ok()?))).collect();
    for (key, value) in hostenv::changes(&vars).unwrap_or_default() {
        match value {
            Some(v) => cmd.env(key, v),
            None => cmd.env_remove(key),
        };
    }
    for key in ["APPDIR", "APPIMAGE", "ARGV0", "OWD"] {
        cmd.env_remove(key);
    }
    cmd.spawn().map(|_| ())
}

/// The beta channel's update file: a rolling pre-release, which the normal check (releases/latest) never sees.
const BETA_UPDATES: &str = "https://github.com/bavanDA/hpc-hub/releases/download/beta/latest.json";

/// With Beta updates on, the newest beta, if newer than this version. Answers what the updater plugin's own check
/// answers (the update kept in the resources table under rid), so the window downloads and installs it the same way.
#[tauri::command]
async fn check_beta_update(webview: tauri::Webview) -> Result<Option<serde_json::Value>, String> {
    use tauri_plugin_updater::UpdaterExt;
    if STORE {
        return Ok(None); // the updater isn't there: the Store updates the app
    }
    let url = tauri::Url::parse(BETA_UPDATES).map_err(|e| e.to_string())?;
    let updater = webview.updater_builder().endpoints(vec![url]).map_err(|e| e.to_string())?
        .build().map_err(|e| e.to_string())?;
    let update = updater.check().await.map_err(|e| e.to_string())?;
    Ok(update.map(|u| offer(&webview, u)))
}

/// Install again: this very version (or a newer one) over itself, when an update didn't finish and left an older
/// backend next to this window (app/src/components/app/unfinishedUpdate.ts). The plugin's own check offers only a
/// newer version, so this one also takes the same one. With Beta updates on the beta's file first, then the
/// release's; the first that has this version or a newer one.
#[tauri::command]
async fn check_reinstall(webview: tauri::Webview, beta: bool) -> Result<Option<serde_json::Value>, String> {
    use tauri_plugin_updater::UpdaterExt;
    if STORE {
        return Ok(None); // the updater isn't there: the Store updates the app
    }
    let mut files = vec![];
    if beta {
        files.push(Some(tauri::Url::parse(BETA_UPDATES).map_err(|e| e.to_string())?));
    }
    files.push(None); // the release's file, from tauri.conf.json
    let mut last = Ok(None);
    for file in files {
        let mut builder = webview.updater_builder().version_comparator(|current, remote| remote.version >= current);
        if let Some(url) = file {
            builder = builder.endpoints(vec![url]).map_err(|e| e.to_string())?;
        }
        let updater = builder.build().map_err(|e| e.to_string())?;
        match updater.check().await {
            Ok(Some(u)) => return Ok(Some(offer(&webview, u))),
            Ok(None) => last = Ok(None),
            Err(e) => last = Err(e.to_string()),
        }
    }
    last
}

/// An update, as the window's Update class takes it: kept in the resources table, the window gets its rid.
fn offer(webview: &tauri::Webview, update: tauri_plugin_updater::Update) -> serde_json::Value {
    let mut found = serde_json::json!({
        "currentVersion": update.current_version, "version": update.version, "date": null,
        "body": update.body, "rawJson": update.raw_json,
    });
    found["rid"] = webview.resources_table().add(update).into();
    found
}

/// HPC Hub's window, back in front: not minimized, shown, focused. Opening HPC Hub again while it runs does this
/// instead of starting a second copy (which could only say "already open": two would fight over the clusters).
fn bring_back(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main")
        && let Err(e) = w.unminimize().and_then(|_| w.show()).and_then(|_| w.set_focus())
    {
        applog::note(&format!("HPC Hub's window couldn't come back to the front: {e}"));
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // first: a panic anywhere from here on, choosing a quick fix or building the window too, goes in window.log
    applog::catch_panics();
    let mut context = tauri::generate_context!();
    // the Store build: no quick fix, and no updater at all
    let fix = if STORE { None } else { quickfix::apply(&mut context) };
    let mut builder = tauri::Builder::default()
        // first, so a second copy hands over to this one and quits before it starts anything of its own
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| bring_back(app)))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(tauri_plugin_notification::init());
    if !STORE {
        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());
    }
    let app = builder
        .plugin(tauri_plugin_process::init())
        // macOS: a click in the app's menu bar goes to the page, which runs the command (app_menu.rs)
        .on_menu_event(|app, event| app_menu::clicked(app, event.id().as_ref()))
        .manage(pty::Ptys::default())
        .manage(fix)
        .setup(|app| {
            if let Some(fix) = app.state::<Option<quickfix::QuickFix>>().inner() {
                fix.begin(); // this copy runs: a second one has handed over and quit before setup
            }
            screen_fit::fit_main(app.handle()); // before it shows: never taller than the room above the taskbar
            window_crash::watch(app); // the window comes back when the process drawing it dies
            let backend = backend::start(app.handle())?;
            app.manage(backend);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            clipboard_files::clipboard_files,
            backend::rpc_send,
            backend::backend_stopped,
            backend::backend_restart,
            pty::pty_open,
            pty::pty_write,
            pty::pty_resize,
            pty::pty_close,
            sso::sso_open,
            sso::sso_show,
            sso::sso_close,
            sso::open_key_page,
            app_menu::set_app_menu,
            links::open_url,
            update_ready,
            check_beta_update,
            check_reinstall,
            store_build,
            restart_app,
            quickfix::quick_fix_started,
            window_crash::window_restarted
        ])
        .build(context);
    // the window couldn't be made, or setup failed (the backend didn't start): said in window.log, then the exit
    // code says so too, where a panic used to (2026-12-06)
    let app = match app {
        Ok(app) => app,
        Err(e) => {
            applog::note(&format!("HPC Hub couldn't start: {e}"));
            eprintln!("HPC Hub couldn't start: {e}");
            std::process::exit(1);
        }
    };
    app.run(|app, event| match event {
        RunEvent::Exit => backend::stop(app),
        // macOS: clicking the Dock icon of the running app
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => bring_back(app),
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::AFTER_EXIT;
    use std::process::Command;
    use std::time::{Duration, Instant};

    /// The new copy starts only once the old one has quit (it holds the one-copy lock until then).
    #[cfg(unix)]
    #[test]
    fn after_an_update_the_new_copy_starts_once_the_old_one_has_quit() {
        let dir = std::env::temp_dir().join(format!("hpc-hub-restart-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let mark = dir.join("started");
        let program = dir.join("app.sh");
        std::fs::write(&program, format!("#!/bin/sh\ndate +%s%N > '{}'\n", mark.display())).unwrap();
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&program, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mut old = Command::new("sleep").arg("1").spawn().unwrap();
        let begun = Instant::now();
        let mut waiter = Command::new("/bin/sh")
            .args(["-c", AFTER_EXIT, "sh"]).arg(old.id().to_string()).arg(&program).spawn().unwrap();
        std::thread::sleep(Duration::from_millis(500));
        assert!(!mark.exists(), "started while the old copy still ran");
        old.wait().unwrap();  // reaped, as the desktop does
        waiter.wait().unwrap();
        assert!(mark.exists() && begun.elapsed() >= Duration::from_millis(900));
        std::fs::remove_dir_all(&dir).unwrap();
    }

    /// 2026-12-06: the copy started after an update had its output thrown away, so when it closed by itself nothing
    /// said why. It writes to window.log now, and a panic goes there too.
    #[test]
    fn after_an_update_the_new_copy_keeps_a_log() {
        let src = include_str!("lib.rs");
        let start = &src[src.find("fn start_after_exit").unwrap()..];
        let start = &start[..start.find("cmd.spawn()").unwrap()];
        assert!(start.contains(".stdout(out).stderr(err)") && start.contains("applog::open()"));
        assert!(!start.contains(".stdout(Stdio::null()).stderr(Stdio::null())"));
        assert!(src.contains("applog::catch_panics();"));
    }

    /// The Microsoft Store build never updates itself: no updater, no quick fix, no update check, and the backend
    /// knows it. The normal build keeps all of them.
    #[test]
    fn the_store_build_has_no_updater_and_no_quick_fix() {
        let src = include_str!("lib.rs").replace("\r\n", "\n");
        let run = &src[src.find("pub fn run()").unwrap()..];
        assert!(run.contains("let fix = if STORE { None } else { quickfix::apply(&mut context) };"));
        assert!(run.contains("if !STORE {\n        builder = builder.plugin(tauri_plugin_updater::Builder::new().build());"));
        let code = &src[..src.find("#[cfg(test)]\nmod tests").unwrap()];
        assert_eq!(code.matches("tauri_plugin_updater::Builder").count(), 1);
        for check in ["async fn check_beta_update", "async fn check_reinstall"] {
            let body = &src[src.find(check).unwrap()..];
            let body = &body[..body.find("\n}\n").unwrap()];
            let early = body.find("if STORE {\n        return Ok(None);").unwrap();
            assert!(early < body.find("updater_builder()").unwrap(), "{check} looks for an update in the Store build");
        }
        assert_eq!(super::store_build(), cfg!(feature = "store"));
        let backend = include_str!("backend.rs");
        assert!(backend.contains("if crate::STORE {\n        cmd.env(\"HPC_HUB_STORE\", \"1\");"));
    }

    /// 2026-12-06: panics were caught only from setup on, and a start that failed (the backend didn't start)
    /// ended in a panic. Now the hook comes first, and a failed start is a line in window.log and exit code 1.
    #[test]
    fn a_start_that_fails_says_why_in_the_log() {
        let src = include_str!("lib.rs").replace("\r\n", "\n"); // a Windows checkout has CRLF
        let run = &src[src.find("pub fn run()").unwrap()..];
        let run = &run[..run.find("\n}\n").unwrap()];
        assert!(run.find("applog::catch_panics();").unwrap() < run.find("quickfix::apply").unwrap());
        assert!(run.contains("applog::note(&format!(\"HPC Hub couldn't start: {e}\"))"));
        assert!(!run.contains(".expect(") && !run.contains(".unwrap()"));
        let backend = include_str!("backend.rs");
        assert!(backend.contains("couldn't start: {e}"));
    }
}
