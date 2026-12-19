//! The list of files `install` may copy into the admin-only folder, with their SHA-256 (TM-L05, src/install.rs):
//! made from HPCHUB_VPN_BUNDLE, the openconnect folder that ships beside this helper as `<resources>/vpn/openconnect`
//! (the release build sets it to ../src-tauri/vpn/openconnect, filled before the helper is built: build.yml). A
//! relative path is taken from this crate's folder. Without it the list is empty and the helper installs nothing
//! (tests and local builds; `serve` doesn't need it).

#[path = "src/sha256.rs"]
#[allow(dead_code)]
mod sha256;

use std::env;
use std::fmt::Write as _;
use std::fs;
use std::path::{Path, PathBuf};

fn walk(root: &Path, dir: &Path, out: &mut Vec<(String, String, bool)>) {
    let mut entries: Vec<_> = fs::read_dir(dir)
        .unwrap_or_else(|e| panic!("HPCHUB_VPN_BUNDLE: can't read {}: {e}", dir.display()))
        .map(|e| e.unwrap_or_else(|e| panic!("HPCHUB_VPN_BUNDLE: {e}")).path())
        .collect();
    entries.sort();
    for path in entries {
        let meta = fs::metadata(&path).unwrap_or_else(|e| panic!("HPCHUB_VPN_BUNDLE: {}: {e}", path.display()));
        if meta.is_dir() {
            walk(root, &path, out);
        } else if meta.is_file() {
            let rel: Vec<String> = path
                .strip_prefix(root)
                .unwrap()
                .components()
                .map(|c| {
                    c.as_os_str()
                        .to_str()
                        .unwrap_or_else(|| panic!("HPCHUB_VPN_BUNDLE: {} is not UTF-8", path.display()))
                        .to_string()
                })
                .collect();
            let bytes = fs::read(&path).unwrap_or_else(|e| panic!("HPCHUB_VPN_BUNDLE: {}: {e}", path.display()));
            out.push((rel.join("/"), sha256::hex(&bytes), executable(&meta)));
        }
    }
}

#[cfg(unix)]
fn executable(meta: &fs::Metadata) -> bool {
    use std::os::unix::fs::PermissionsExt;
    meta.permissions().mode() & 0o111 != 0
}

#[cfg(not(unix))]
fn executable(_: &fs::Metadata) -> bool {
    false
}

fn main() {
    println!("cargo:rerun-if-env-changed=HPCHUB_VPN_BUNDLE");
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=src/sha256.rs");
    let mut files = Vec::new();
    if let Some(dir) = env::var_os("HPCHUB_VPN_BUNDLE").filter(|d| !d.is_empty()) {
        let mut dir = PathBuf::from(dir);
        if dir.is_relative() {
            dir = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap()).join(dir);
        }
        println!("cargo:rerun-if-changed={}", dir.display());
        walk(&dir, &dir, &mut files);
        assert!(!files.is_empty(), "HPCHUB_VPN_BUNDLE: {} has no files", dir.display());
    }
    let mut code = String::from(
        "/// Made by build.rs: (path under the openconnect folder, SHA-256, executable).\n\
         pub const FILES: &[(&str, &str, bool)] = &[\n",
    );
    for (path, sha, exec) in &files {
        writeln!(code, "    ({path:?}, {sha:?}, {exec}),").unwrap();
    }
    code.push_str("];\n");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("bundle.rs");
    fs::write(&out, code).unwrap_or_else(|e| panic!("can't write {}: {e}", out.display()));
}
