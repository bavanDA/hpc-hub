//! Files copied in the computer's file manager (Explorer, Finder, Files, Dolphin), for pasting them into the Code
//! page's tree, which uploads them to the cluster (2026-12-08 owner: "I copy a file from my laptop, when I paste it
//! should be pasted in code section"). The web view can't see copied files, so they are read here: arboard reads
//! CF_HDROP on Windows, file URLs on macOS, and text/uri-list on Linux (X11 and Wayland).

/// The copied files' full paths; empty when what's copied isn't files (text, a picture) or nothing is.
#[tauri::command]
pub async fn clipboard_files(webview: tauri::Webview) -> Result<Vec<String>, String> {
    crate::ipc::app_window(&webview)?;
    tauri::async_runtime::spawn_blocking(read)
        .await
        .map_err(|e| e.to_string())?
}

fn read() -> Result<Vec<String>, String> {
    let mut clip = arboard::Clipboard::new().map_err(|e| e.to_string())?;
    match clip.get().file_list() {
        Ok(paths) => Ok(paths
            .into_iter()
            .filter_map(|p| p.to_str().map(String::from))
            .collect()),
        Err(arboard::Error::ContentNotAvailable) => Ok(Vec::new()),
        Err(e) => Err(e.to_string()),
    }
}
