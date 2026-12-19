fn main() {
    // Threat model L01: the app's own commands, listed, so Tauri's ACL decides who may call each one. No window gets
    // a command unless capabilities/ grants it: main gets them all, tab-* the backend, terminals, links and the
    // clipboard, and the sign-in and key page windows (someone else's page) none. src/ipc.rs checks the same in
    // each command, and its tests keep this list, lib.rs's generate_handler! and capabilities/ in step.
    let commands = tauri_build::AppManifest::new().commands(&[
        "clipboard_files",
        "rpc_send",
        "backend_stopped",
        "backend_restart",
        "pty_open",
        "pty_write",
        "pty_resize",
        "pty_close",
        "sso_open",
        "sso_show",
        "sso_close",
        "open_key_page",
        "set_app_menu",
        "open_url",
        "update_ready",
        "check_beta_update",
        "check_reinstall",
        "restart_app",
        "quick_fix_started",
        "window_restarted",
    ]);
    // as tauri_build::build() does, with the list
    if let Err(error) = tauri_build::try_build(tauri_build::Attributes::new().app_manifest(commands)) {
        println!("{error:#}");
        std::process::exit(1);
    }
}
