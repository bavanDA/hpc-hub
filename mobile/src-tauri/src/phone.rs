//! What only the phone does: pick files and copy them in, save into Downloads, open or share with other apps
//! (FilesPlugin.kt), stay connected in the background (KeepAliveService.kt), and speak with the phone's own voice
//! (SpeechPlugin.kt). The screens call these through mobile/src/parts/native.ts and parts/readaloud/speech.ts.
//! Desktop builds of this crate (cargo check) have none.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::ipc::{Channel, InvokeResponseBody};
use tauri::plugin::{Builder, TauriPlugin};
use tauri::{AppHandle, Manager, Runtime};

struct Files<R: Runtime>(tauri::plugin::PluginHandle<R>);
struct KeepAlive<R: Runtime>(tauri::plugin::PluginHandle<R>);

// One Tauri plugin per Kotlin plugin: Android keeps one Kotlin plugin per name, so a second one under the same
// name would take the first one's place.
pub fn init<R: Runtime>() -> TauriPlugin<R> {
    Builder::new("phone")
        .setup(|_app, _api| {
            #[cfg(target_os = "android")]
            _app.manage(Files(
                _api.register_android_plugin("io.github.bavanda.hpchub", "FilesPlugin")?,
            ));
            Ok(())
        })
        .build()
}

pub fn keep_alive_init<R: Runtime>() -> TauriPlugin<R> {
    Builder::new("keepalive")
        .setup(|_app, _api| {
            #[cfg(target_os = "android")]
            _app.manage(KeepAlive(
                _api.register_android_plugin("io.github.bavanda.hpchub", "KeepAlivePlugin")?,
            ));
            Ok(())
        })
        .build()
}

const NOT_HERE: &str = "This only works in the Android app";

/// Runs a Kotlin command on a worker thread (pickers wait for you) and hands back its answer as JSON.
async fn call<R: Runtime, A: Serialize + Send + 'static>(
    handle: tauri::plugin::PluginHandle<R>,
    command: &'static str,
    args: A,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || run(handle, command, args))
        .await
        .map_err(|e| e.to_string())?
}

#[cfg(mobile)]
fn run<R: Runtime, A: Serialize>(
    handle: tauri::plugin::PluginHandle<R>,
    command: &str,
    args: A,
) -> Result<Value, String> {
    handle
        .run_mobile_plugin::<Value>(command, args)
        .map_err(|e| e.to_string())
}

#[cfg(not(mobile))]
fn run<R: Runtime, A: Serialize>(
    _handle: tauri::plugin::PluginHandle<R>,
    _command: &str,
    _args: A,
) -> Result<Value, String> {
    Err(NOT_HERE.into())
}

fn files<R: Runtime>(app: &AppHandle<R>) -> Result<tauri::plugin::PluginHandle<R>, String> {
    Ok(app.try_state::<Files<R>>().ok_or(NOT_HERE)?.0.clone())
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PickArgs {
    multiple: bool,
    mime: Vec<String>,
}

/// Android's file picker; the chosen files come back copied into the app's cache: {files: [{name, path, size, mime}]}.
#[tauri::command]
pub async fn pick_files<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    multiple: Option<bool>,
    mime: Option<Vec<String>>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    let args = PickArgs {
        multiple: multiple.unwrap_or(false),
        mime: mime.unwrap_or_default(),
    };
    call(files(&app)?, "pick", args).await
}

#[derive(Serialize)]
struct SaveArgs {
    path: String,
    name: String,
}

/// Moves a cached file into Downloads/HPC Hub: {uri, place}.
#[tauri::command]
pub async fn save_to_downloads<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    path: String,
    name: String,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    call(files(&app)?, "save", SaveArgs { path, name }).await
}

#[derive(Serialize)]
struct OpenArgs {
    path: String,
    mime: Option<String>,
}

#[tauri::command]
pub async fn open_with<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    path: String,
    mime: Option<String>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    call(files(&app)?, "open", OpenArgs { path, mime }).await
}

#[derive(Serialize)]
struct ShareArgs {
    path: Option<String>,
    text: Option<String>,
    title: Option<String>,
}

#[tauri::command]
pub async fn share_file<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    path: Option<String>,
    text: Option<String>,
    title: Option<String>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    call(files(&app)?, "share", ShareArgs { path, text, title }).await
}

#[derive(Serialize)]
struct KeepAliveArgs {
    on: bool,
    text: Option<String>,
}

#[tauri::command]
pub async fn keep_alive<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    on: bool,
    text: Option<String>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    let handle = app.try_state::<KeepAlive<R>>().ok_or(NOT_HERE)?.0.clone();
    call(handle, "set", KeepAliveArgs { on, text }).await
}

#[derive(Serialize)]
struct NoArgs {}

#[derive(Serialize)]
struct KeepAliveListenArgs {
    channel: Channel<Value>,
}

/// Where the phone's events go: {kind: "network", network, type} when the default network changes (Android's
/// network callback; the first one is the network there is now), {kind: "heartbeat"} from AlarmManager while the
/// screen is off, and {kind: "disconnect"} from the notification. Handled directly in Rust -> Python stdin so they
/// still work when Android pauses or throttles the WebView in the background.
#[tauri::command]
pub async fn keep_alive_listen<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    channel: Channel<Value>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    let handle = app.try_state::<KeepAlive<R>>().ok_or(NOT_HERE)?.0.clone();
    let app_for_events = app.clone();
    let native = Channel::new(move |body| {
        if let InvokeResponseBody::Json(raw) = body
            && let Ok(val) = serde_json::from_str::<Value>(&raw)
        {
            let kind = val.get("kind").and_then(Value::as_str).unwrap_or("");
            if let Some(backend) = app_for_events.try_state::<crate::backend::Backend>() {
                match kind {
                    "heartbeat" => {
                        let _ = backend.notify("app.heartbeat", serde_json::json!({}));
                        return Ok(());
                    }
                    "network" => {
                        let net = val.get("network").and_then(Value::as_str).unwrap_or("");
                        let _ = backend.notify("app.network", serde_json::json!({ "network": net }));
                        return Ok(());
                    }
                    "disconnect" => {
                        let _ = backend.notify("app.disconnect_all", serde_json::json!({}));
                        return Ok(());
                    }
                    _ => {}
                }
            }
            let _ = channel.send(val);
        }
        Ok(())
    });
    call(handle, "listen", KeepAliveListenArgs { channel: native }).await
}

#[tauri::command]
pub async fn battery_status<R: Runtime>(webview: tauri::Webview<R>, app: AppHandle<R>) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    let handle = app.try_state::<KeepAlive<R>>().ok_or(NOT_HERE)?.0.clone();
    call(handle, "batteryStatus", NoArgs {}).await
}

#[tauri::command]
pub async fn battery_ask<R: Runtime>(webview: tauri::Webview<R>, app: AppHandle<R>) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    let handle = app.try_state::<KeepAlive<R>>().ok_or(NOT_HERE)?.0.clone();
    call(handle, "batteryAsk", NoArgs {}).await
}

// -- the phone's own voice, for Read aloud (SpeechPlugin.kt) -------------------------------------------------------

struct Speech<R: Runtime>(tauri::plugin::PluginHandle<R>);

pub fn speech_init<R: Runtime>() -> TauriPlugin<R> {
    Builder::new("speech")
        .setup(|_app, _api| {
            #[cfg(target_os = "android")]
            _app.manage(Speech(
                _api.register_android_plugin("io.github.bavanda.hpchub", "SpeechPlugin")?,
            ));
            Ok(())
        })
        .build()
}

fn speech<R: Runtime>(app: &AppHandle<R>) -> Result<tauri::plugin::PluginHandle<R>, String> {
    Ok(app.try_state::<Speech<R>>().ok_or(NOT_HERE)?.0.clone())
}

#[derive(Serialize)]
struct ListenArgs {
    channel: Channel<Value>,
}

/// Where the progress events go: {kind: start | range | done | stop | error, id, start?, end?}.
#[tauri::command]
pub async fn speech_listen<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    channel: Channel<Value>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    call(speech(&app)?, "listen", ListenArgs { channel }).await
}

/// {voices: [{name, lang, offline}], default}
#[tauri::command]
pub async fn speech_voices<R: Runtime>(webview: tauri::Webview<R>, app: AppHandle<R>) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    call(speech(&app)?, "voices", ()).await
}

#[derive(Serialize)]
struct SpeakArgs {
    id: String,
    text: String,
    voice: Option<String>,
    rate: f32,
    flush: bool,
}

/// Queues a text to be spoken (flush: instead of what is queued); its events carry the id.
#[tauri::command]
pub async fn speech_speak<R: Runtime>(
    webview: tauri::Webview<R>,
    app: AppHandle<R>,
    id: String,
    text: String,
    voice: Option<String>,
    rate: Option<f32>,
    flush: Option<bool>,
) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    let args = SpeakArgs {
        id,
        text,
        voice,
        rate: rate.unwrap_or(1.0),
        flush: flush.unwrap_or(false),
    };
    call(speech(&app)?, "speak", args).await
}

#[tauri::command]
pub async fn speech_stop<R: Runtime>(webview: tauri::Webview<R>, app: AppHandle<R>) -> Result<Value, String> {
    crate::ipc::main_window(&webview)?;
    call(speech(&app)?, "stop", ()).await
}
