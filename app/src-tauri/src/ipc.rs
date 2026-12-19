//! Which windows may call HPC Hub's commands (threat model L01).

/// Reads HPC Hub's own sources and capabilities: every command checks its caller, and the ACL says the same.
#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;
    use std::path::Path;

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
            .map(|item| item.trim().trim_matches('"').rsplit("::").next().unwrap_or("").to_string())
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

    /// TM-L01: a window that shows someone else's page (a sign-in, a key page) must not reach the backend or the
    /// terminals. Every command checks which window called it before it does anything.
    #[test]
    fn every_command_checks_its_window_first() {
        let guards = guards();
        assert!(guards.len() >= registered().len(), "{guards:?}");
        for (file, name, guard) in &guards {
            assert!(!guard.is_empty(), "{file}: {name} doesn't start with crate::ipc::app_window or main_window");
        }
        let checked: BTreeSet<String> = guards.iter().map(|(_, name, _)| name.clone()).collect();
        assert_eq!(checked, registered());
    }

    /// TM-L01: the ACL lists the app's commands (build.rs), so Tauri itself refuses a command no capability grants
    /// the window: the main window all of them, the tab windows the ones their code checks for (app_window).
    #[test]
    fn the_acl_grants_the_commands_only_to_the_apps_own_windows() {
        let manifest = names(between(&read("build.rs"), ".commands(&[", "])"));
        assert_eq!(manifest, registered(), "build.rs's AppManifest lists every command lib.rs registers");
        let main = capability("default.json");
        let tab = capability("tab.json");
        assert_eq!(main["windows"], serde_json::json!(["main"]));
        assert_eq!(tab["windows"], serde_json::json!(["tab-*"]));
        assert_eq!(granted(&main), registered());
        let for_tabs: BTreeSet<String> =
            guards().into_iter().filter(|(_, _, g)| *g == "app").map(|(_, name, _)| name).collect();
        assert_eq!(granted(&tab), for_tabs);
        for file in std::fs::read_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("capabilities")).unwrap() {
            let file = file.unwrap().file_name().to_string_lossy().into_owned();
            let cap = capability(&file);
            assert!(cap.get("remote").is_none(), "{file}: a web page out there gets no capability");
            for window in cap["windows"].as_array().unwrap() {
                assert!(["main", "tab-*"].contains(&window.as_str().unwrap()), "{file}: {window}");
            }
        }
    }
}
