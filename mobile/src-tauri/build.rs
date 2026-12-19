fn main() {
    // 16 KB pages (Android 15+ phones, required by Google Play): the NDK we build with still defaults to 4 KB
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("android") {
        println!("cargo:rustc-link-arg=-Wl,-z,max-page-size=16384");
    }
    // Threat model L01: the app's own commands, listed, so Tauri's ACL decides who may call each one:
    // capabilities/default.json grants them to the main window only. src/ipc.rs checks the same in each command, and
    // its tests keep this list, lib.rs's generate_handler! and the capability in step.
    let commands = tauri_build::AppManifest::new().commands(&[
        "rpc_send",
        "scan_qr",
        "open_duo",
        "web_sign_in",
        "vpn_sign_in",
        "close_sign_in",
        "pick_files",
        "save_to_downloads",
        "open_with",
        "share_file",
        "keep_alive",
        "keep_alive_listen",
        "battery_status",
        "battery_ask",
        "speech_listen",
        "speech_voices",
        "speech_speak",
        "speech_stop",
    ]);
    // as tauri_build::build() does, with the list
    if let Err(error) = tauri_build::try_build(tauri_build::Attributes::new().app_manifest(commands)) {
        println!("{error:#}");
        std::process::exit(1);
    }
}
