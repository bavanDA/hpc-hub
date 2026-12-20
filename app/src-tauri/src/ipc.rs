//! Which windows may call HPC Hub's commands. The main window may call all of them; the tab
//! and file windows it opens (tab-3, tab-file-7) the backend, terminals, links and the clipboard. The sign-in and
//! key page windows (sso-*, key-page-*) show someone else's page and may call none. Two locks that say the same:
//! build.rs lists the commands (AppManifest), so Tauri refuses any that capabilities/ doesn't grant the window,
//! and no capability is for a remote page; and each command checks its caller here first, so it doesn't rest on
//! Tauri's ACL alone. The tests below read the sources and capabilities and keep the two in step.

use tauri::{Runtime, Webview};

/// The main window, the only one that may call every command.
pub const MAIN: &str = "main";

/// A tab or file window the main window opened: tab-<n> (terminals/window/tabWindow.ts), tab-file-<n>
/// (ui/fileWindow.ts). The capabilities name them "tab-*".
fn is_tab(label: &str) -> bool {
    label
        .strip_prefix("tab-")
        .is_some_and(|rest| !rest.is_empty() && rest.chars().all(|c| c.is_ascii_alphanumeric() || c == '-'))
}

/// May this window call the commands every app window uses?
pub fn is_app_window(label: &str) -> bool {
    label == MAIN || is_tab(label)
}

fn refuse(label: &str, who: &str) -> String {
    crate::applog::note(&format!(
        "a command from the window {label:?} was refused: only {who} may call it"
    ));
    format!("Only {who} may do this")
}

/// For the commands every app window uses: the backend, the terminals, links and the clipboard.
pub fn app_window<R: Runtime>(webview: &Webview<R>) -> Result<(), String> {
    if is_app_window(webview.label()) {
        Ok(())
    } else {
        Err(refuse(webview.label(), "HPC Hub's own windows"))
    }
}

/// For the commands only the main window uses: sign-in windows, updates, the menu, restarts.
pub fn main_window<R: Runtime>(webview: &Webview<R>) -> Result<(), String> {
    if webview.label() == MAIN {
        Ok(())
    } else {
        Err(refuse(webview.label(), "the main window"))
    }
}

/// Reads HPC Hub's own sources and capabilities: every command checks its caller, and the ACL says the same.
#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;
    use std::path::Path;

    use super::is_app_window;

    #[test]
    fn only_the_apps_own_windows_are_app_windows() {
        for label in ["main", "tab-1", "tab-27", "tab-file-3"] {
            assert!(is_app_window(label), "{label}");
        }
        for label in [
            "sso-abc123",
            "key-page-1",
            "tab-",
            "tab-1/x",
            "mainx",
            "Main",
            "",
            "tab 1",
            "xtab-1",
        ] {
            assert!(!is_app_window(label), "{label}");
        }
    }

    /// The checks themselves, on windows of a mock app (tauri's test runtime): a sign-in or key page window gets
    /// neither, a tab window only app_window.
    #[test]
    fn the_checks_refuse_every_other_window() {
        use tauri::Manager;
        let app = tauri::test::mock_app();
        for (label, app_ok, main_ok) in [
            ("main", true, true),
            ("tab-3", true, false),
            ("tab-file-7", true, false),
            ("sso-abc123", false, false),
            ("key-page-1", false, false),
        ] {
            let window = tauri::WebviewWindowBuilder::new(&app, label, Default::default())
                .build()
                .unwrap();
            let webview: &tauri::Webview<_> = window.as_ref();
            assert_eq!(super::app_window(webview).is_ok(), app_ok, "{label}");
            assert_eq!(super::main_window(webview).is_ok(), main_ok, "{label}");
        }
        let sign_in = app.get_webview_window("sso-abc123").unwrap();
        let webview: &tauri::Webview<_> = sign_in.as_ref();
        assert_eq!(
            super::main_window(webview),
            Err("Only the main window may do this".to_string())
        );
        assert_eq!(
            super::app_window(webview),
            Err("Only HPC Hub's own windows may do this".to_string())
        );
        assert!(crate::applog::read().contains(r#"a command from the window "sso-abc123" was refused"#));
    }

    fn read(path: &str) -> String {
        std::fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join(path)).unwrap()
    }

    fn between<'a>(text: &'a str, start: &str, end: &str) -> &'a str {
        let from = text.find(start).map(|i| i + start.len()).unwrap_or(text.len());
        let to = text[from..].find(end).map(|i| from + i).unwrap_or(text.len());
        &text[from..to]
    }

    fn names(list: &str) -> BTreeSet<String> {
        list.split(',')
            .map(|item| {
                item.trim()
                    .trim_matches('"')
                    .rsplit("::")
                    .next()
                    .unwrap_or("")
                    .to_string()
            })
            .filter(|name| !name.is_empty())
            .collect()
    }

    /// The commands lib.rs registers (generate_handler!).
    fn registered() -> BTreeSet<String> {
        names(between(&read("src/lib.rs"), "generate_handler![", "]"))
    }

    /// Each #[tauri::command] in src/, with the check its body starts with: "app" (ipc::app_window), "main"
    /// (ipc::main_window) or "" (none).
    fn guards() -> Vec<(String, String, &'static str)> {
        let mut found = vec![];
        for entry in std::fs::read_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("src")).unwrap() {
            let path = entry.unwrap().path();
            // not this file: its tests name the attribute too
            if path.extension().is_none_or(|e| e != "rs") || path.ends_with("ipc.rs") {
                continue;
            }
            let text = std::fs::read_to_string(&path).unwrap();
            for (at, _) in text.match_indices("#[tauri::command]") {
                let rest = &text[at..];
                let name = between(rest, "fn ", "(").trim().split('<').next().unwrap().to_string();
                let body = rest[rest.find('{').unwrap() + 1..].trim_start();
                let guard = if body.starts_with("crate::ipc::app_window(&webview)?;") {
                    "app"
                } else if body.starts_with("crate::ipc::main_window(&webview)?;") {
                    "main"
                } else {
                    ""
                };
                found.push((path.file_name().unwrap().to_string_lossy().into_owned(), name, guard));
            }
        }
        found
    }

    fn capability(file: &str) -> serde_json::Value {
        serde_json::from_str(&read(&format!("capabilities/{file}"))).unwrap()
    }

    /// The app's own commands a capability grants (allow-rpc-send -> rpc_send).
    fn granted(cap: &serde_json::Value) -> BTreeSet<String> {
        cap["permissions"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|p| p.as_str())
            .filter(|p| !p.contains(':'))
            .filter_map(|p| p.strip_prefix("allow-"))
            .map(|p| p.replace('-', "_"))
            .collect()
    }

    /// A window that shows someone else's page (a sign-in, a key page) must not reach the backend or the
    /// terminals. Every command checks which window called it before it does anything.
    #[test]
    fn every_command_checks_its_window_first() {
        let guards = guards();
        assert!(guards.len() >= registered().len(), "{guards:?}");
        for (file, name, guard) in &guards {
            assert!(
                !guard.is_empty(),
                "{file}: {name} doesn't start with crate::ipc::app_window or main_window"
            );
        }
        let checked: BTreeSet<String> = guards.iter().map(|(_, name, _)| name.clone()).collect();
        assert_eq!(checked, registered());
    }

    /// The ACL lists the app's commands (build.rs), so Tauri itself refuses a command no capability grants
    /// the window: the main window all of them, the tab windows the ones their code checks for (app_window).
    #[test]
    fn the_acl_grants_the_commands_only_to_the_apps_own_windows() {
        let manifest = names(between(&read("build.rs"), ".commands(&[", "])"));
        assert_eq!(
            manifest,
            registered(),
            "build.rs's AppManifest lists every command lib.rs registers"
        );
        let main = capability("default.json");
        let tab = capability("tab.json");
        assert_eq!(main["windows"], serde_json::json!(["main"]));
        assert_eq!(tab["windows"], serde_json::json!(["tab-*"]));
        assert_eq!(granted(&main), registered());
        let for_tabs: BTreeSet<String> = guards()
            .into_iter()
            .filter(|(_, _, g)| *g == "app")
            .map(|(_, name, _)| name)
            .collect();
        assert_eq!(granted(&tab), for_tabs);
        for file in std::fs::read_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("capabilities")).unwrap() {
            let file = file.unwrap().file_name().to_string_lossy().into_owned();
            let cap = capability(&file);
            assert!(
                cap.get("remote").is_none(),
                "{file}: a web page out there gets no capability"
            );
            for window in cap["windows"].as_array().unwrap() {
                assert!(
                    ["main", "tab-*"].contains(&window.as_str().unwrap()),
                    "{file}: {window}"
                );
            }
        }
    }
}
