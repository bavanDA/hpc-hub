//! Which webviews may call the phone app's commands (threat model L01, as app/src-tauri/src/ipc.rs).

/// Reads the app's own sources and capabilities: every command checks its caller, and the ACL says the same.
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

    fn registered() -> BTreeSet<String> {
        names(between(&read("src/lib.rs"), "generate_handler![", "]"))
    }

    /// TM-L01: every #[tauri::command] in src/ starts by checking that the app's own window called it.
    #[test]
    fn every_command_checks_its_window_first() {
        let mut checked = BTreeSet::new();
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
                assert!(body.starts_with("crate::ipc::main_window(&webview)?;"), "{path:?}: {name}");
                checked.insert(name);
            }
        }
        assert_eq!(checked, registered());
    }

    /// TM-L01: the ACL lists the app's commands (build.rs) and grants them to the main window only.
    #[test]
    fn the_acl_grants_the_commands_only_to_the_main_window() {
        let manifest = names(between(&read("build.rs"), ".commands(&[", "])"));
        assert_eq!(manifest, registered(), "build.rs's AppManifest lists every command lib.rs registers");
        let cap: serde_json::Value = serde_json::from_str(&read("capabilities/default.json")).unwrap();
        assert_eq!(cap["windows"], serde_json::json!(["main"]));
        assert!(cap.get("remote").is_none(), "a web page out there gets no capability");
        let granted: BTreeSet<String> = cap["permissions"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|p| p.as_str())
            .filter(|p| !p.contains(':'))
            .filter_map(|p| p.strip_prefix("allow-"))
            .map(|p| p.replace('-', "_"))
            .collect();
        assert_eq!(granted, registered());
    }
}
