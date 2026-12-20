//! Quick fixes (hpc_hub/core/quickfix.py downloads them): the window's files and the backend's Python for exactly
//! this version, kept in the app's data folder. The window's files come from the fix first, then from the build;
//! the backend gets the fix's Python through HPC_HUB_QUICKFIX_PY (packaging/backend.py).
//!
//! Nothing installed is trusted as it lies on disk: the data folder is yours to write, so anything there could have
//! been changed since it was installed. Every start checks the kept zip (fix.zip) against the update key again,
//! and that it is for this very version and number (its signed fix.json); the window's files are then served
//! from that checked zip, and py/ is put back the way the zip has it (changed files rewritten, others removed)
//! before the backend starts. A fix that doesn't check out is removed, and the build's own files are used.
//!
//! A fix that breaks the start never traps you: before using one, "starting" names it, and the window clears that
//! once it is up (quick_fix_started). Found still there at the next start, the fix is put on the "failed" list,
//! which the backend never offers again, and the build's own files are used. Only the copy that really starts
//! writes these (begin, from setup): opening HPC Hub while it runs starts a second copy that hands over and quits,
//! and it used to leave "starting" behind, so the next start dropped a good fix as failed.

use std::borrow::Cow;
use std::collections::HashMap;
use std::io::{Cursor, Read};
use std::path::{Path, PathBuf};

use base64::Engine;
use base64::engine::general_purpose::STANDARD;

use tauri::utils::assets::{AssetKey, AssetsIter, CspHash};
use tauri::{Assets, Runtime};

const STARTING: &str = "starting";
const FAILED: &str = "failed";
const KEPT: &str = "fix.zip";
/// {version: the highest fix number used with it}, beside current.json and apart from it (hpc_hub/core/fixload.py
/// FLOOR, the same file): only ever raised, here at a start with a fix and by the backend's install, and no older
/// fix for that version runs, so naming a genuinely signed older one in current.json doesn't bring it back.
const FLOOR: &str = "floor.json";
/// The update key's public half: plugins.updater.pubkey in tauri.conf.json (a test keeps them the same)
pub const PUBKEY: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDlDOEU3QkFCQzNGMDgxMzQKUldRMGdmRERxM3VPbkw2d3BJY2xpenRuVFFmZjNhZW9xbTdYb1BpYSsrR1BlalBxWVA5ZURsQncK";
// the backend's limits too (hpc_hub/core/fixload.py): a zip as quickfix.py downloads it, a file in it unpacked, its files
const MAX_ZIP: usize = 60 * 1024 * 1024;
const MAX_FILE: u64 = 64 * 1024 * 1024;
const MAX_FILES: usize = 5000;

/// A fix's files as its signed zip has them: ui/ and py/, by their path inside each.
#[derive(Default, Debug)]
pub struct Checked {
    pub ui: HashMap<String, Vec<u8>>,
    pub py: HashMap<String, Vec<u8>>,
}

fn unb64(text: &str) -> Result<String, String> {
    let bytes = STANDARD
        .decode(text.trim())
        .map_err(|_| "the signature can't be read")?;
    String::from_utf8(bytes).map_err(|_| "the signature can't be read".to_string())
}

/// data signed with the key, as `tauri signer sign` writes it (both base64 of the minisign text)
pub fn verify(data: &[u8], signature: &str, pubkey: &str) -> Result<(), String> {
    let key = minisign_verify::PublicKey::decode(&unb64(pubkey)?).map_err(|e| format!("the key: {e}"))?;
    let sig = minisign_verify::Signature::decode(&unb64(signature)?).map_err(|e| format!("the signature: {e}"))?;
    key.verify(data, &sig, false)
        .map_err(|_| "the signature doesn't match".to_string())
}

/// A plain path inside the folder on every system: no empty, . or .. part (Path::components would pass a//b and a/./b,
/// which the backend's loader refuses), no \\ or :.
fn safe(rel: &str) -> bool {
    !rel.is_empty()
        && !rel.contains('\\')
        && !rel.contains(':')
        && rel.split('/').all(|p| !p.is_empty() && p != "." && p != "..")
}

/// The zip's ui/ and py/ files and its fix.json, read by the rules every reader of a fix keeps, so that what the
/// window takes the backend takes too (hpc_hub/core/fixload.py entries has the same, and install's unpack): each name
/// plain ASCII and read as written, named once, fix.json or a plain path inside ui/ or py/; each file stored or
/// deflated, not encrypted, at most MAX_FILE, and its own header saying what the zip's list says. The signature is
/// check's to look at, first.
fn entries(data: &[u8]) -> Result<(Checked, Option<Vec<u8>>), String> {
    if data.len() > MAX_ZIP {
        return Err("the zip is too big".to_string());
    }
    let mut zip = zip::ZipArchive::new(Cursor::new(data)).map_err(|e| format!("not a zip: {e}"))?;
    if zip.len() > MAX_FILES {
        return Err(format!("more than {MAX_FILES} files"));
    }
    if zip.has_duplicate_names() {
        return Err("a file named twice".to_string());
    }
    let mut out = Checked::default();
    let mut meta = None;
    for i in 0..zip.len() {
        let strict = zip::ZipReadOptions::new().enforce_header_consistency(true);
        let f = zip.by_index_with_options(i, strict).map_err(|e| e.to_string())?;
        let name = f.name().map_err(|e| e.to_string())?.into_owned();
        if f.name_raw() != name.as_bytes() || !name.bytes().all(|b| (b' '..=b'~').contains(&b)) {
            return Err(format!("a file it shouldn't have: {name:?}"));
        }
        if !matches!(
            f.compression(),
            zip::CompressionMethod::Stored | zip::CompressionMethod::Deflated
        ) || f.encrypted()
        {
            return Err(format!("{name} is packed in a way it doesn't read"));
        }
        if f.size() > MAX_FILE {
            return Err(format!("{name} is too big"));
        }
        let folder = name.ends_with('/'); // as the backend tells a folder: by the / alone
        let path = name.strip_suffix('/').unwrap_or(&name);
        let place = match path.split_once('/') {
            Some((kind @ ("ui" | "py"), rel)) if safe(rel) => Some((kind, rel)),
            None if folder && matches!(path, "ui" | "py") => None,
            _ if name == "fix.json" => None,
            _ => return Err(format!("a file it shouldn't have: {name}")),
        };
        if folder {
            continue;
        }
        let mut bytes = Vec::with_capacity(f.size() as usize);
        f.take(MAX_FILE + 1)
            .read_to_end(&mut bytes)
            .map_err(|e| e.to_string())?;
        if bytes.len() as u64 > MAX_FILE {
            return Err(format!("{name} is too big"));
        }
        match place {
            Some(("ui", rel)) => out.ui.insert(rel.to_string(), bytes),
            Some((_, rel)) => out.py.insert(rel.to_string(), bytes),
            None => meta.replace(bytes),
        };
    }
    Ok((out, meta))
}

/// fix.json names this version and number: a string and a whole number (4.0 or true is none).
fn says(meta: Option<Vec<u8>>, version: &str, number: u64) -> Result<(), String> {
    let meta: serde_json::Value = serde_json::from_slice(&meta.ok_or("no fix.json")?).map_err(|e| e.to_string())?;
    let (base, n) = (
        meta.get("base").and_then(|v| v.as_str()),
        meta.get("number").and_then(|v| v.as_u64()),
    );
    if base != Some(version) || n != Some(number) {
        return Err(format!(
            "signed for {} fix {}, not {version} fix {number}",
            base.unwrap_or("?"),
            n.unwrap_or(0)
        ));
    }
    Ok(())
}

/// The zip's files, when it is signed with the key and its fix.json names this version and number.
pub fn check(data: &[u8], signature: &str, pubkey: &str, version: &str, number: u64) -> Result<Checked, String> {
    verify(data, signature, pubkey)?;
    let (out, meta) = entries(data)?;
    says(meta, version, number)?;
    Ok(out)
}

/// py/ on disk made exactly the zip's: files it doesn't have (a planted module, a __pycache__, a link) removed,
/// changed or missing ones written again.
pub fn restore(py: &Path, files: &HashMap<String, Vec<u8>>) -> std::io::Result<()> {
    fn clean(dir: &Path, rel: &str, files: &HashMap<String, Vec<u8>>) -> std::io::Result<()> {
        for entry in std::fs::read_dir(dir)? {
            let entry = entry?;
            let name = entry.file_name().to_string_lossy().into_owned();
            let here = if rel.is_empty() { name } else { format!("{rel}/{name}") };
            let path = entry.path();
            let kind = std::fs::symlink_metadata(&path)?.file_type();
            if kind.is_dir() {
                clean(&path, &here, files)?;
                let _ = std::fs::remove_dir(&path); // quiet: removed only when nothing is left in it
            } else if !(kind.is_file() && files.contains_key(&here)) {
                std::fs::remove_file(&path)?;
            }
        }
        Ok(())
    }
    if std::fs::symlink_metadata(py).map(|m| !m.is_dir()).unwrap_or(false) {
        std::fs::remove_file(py)?;
    }
    std::fs::create_dir_all(py)?;
    clean(py, "", files)?;
    for (rel, bytes) in files {
        let path = py.join(rel);
        if std::fs::read(&path).map(|b| &b != bytes).unwrap_or(true) {
            if let Some(dir) = path.parent() {
                std::fs::create_dir_all(dir)?;
            }
            std::fs::write(&path, bytes)?;
        }
    }
    Ok(())
}

/// The fix in dir checked, and its py/ restored; Err says why it can't be used.
fn checked(dir: &Path, version: &str, number: u64, pubkey: &str) -> Result<Checked, String> {
    let mut data = Vec::new();
    std::fs::File::open(dir.join(KEPT))
        .and_then(|f| f.take(MAX_ZIP as u64 + 1).read_to_end(&mut data))
        .map_err(|_| "its zip isn't kept (installed by an older version)")?;
    let sig = std::fs::read_to_string(dir.join(format!("{KEPT}.sig"))).map_err(|_| "no signature kept")?;
    let fix = check(&data, &sig, pubkey, version, number)?;
    restore(&dir.join("py"), &fix.py).map_err(|e| format!("its files can't be put back: {e}"))?;
    Ok(fix)
}

pub struct QuickFix {
    pub root: PathBuf,
    pub version: String,
    /// The fix in use: its number and folder
    pub using: Option<(u64, PathBuf)>,
    /// its window files, from the checked zip
    ui: HashMap<String, Vec<u8>>,
}

impl QuickFix {
    /// Which fix to use for this start, if any. Release builds only; a debug build serves the dev server.
    pub fn choose(identifier: &str, version: &str) -> Option<QuickFix> {
        if cfg!(debug_assertions) {
            return None;
        }
        Some(Self::at(
            dirs::data_dir()?.join(identifier).join("quick-fix"),
            version,
            PUBKEY,
        ))
    }

    fn at(root: PathBuf, version: &str, pubkey: &str) -> QuickFix {
        let (using, ui) = match pick(&root, version, pubkey) {
            Some((n, dir, fix)) => (Some((n, dir)), fix.ui),
            None => (None, HashMap::new()),
        };
        QuickFix {
            root,
            version: version.to_string(),
            using,
            ui,
        }
    }

    /// This copy is the one that runs (a second copy hands over to the first and quits before setup): the fix in
    /// use is named "starting", or one whose last start never got going goes on the failed list.
    pub fn begin(&self) {
        let starting = self.root.join(STARTING);
        if let Some((n, _)) = &self.using {
            crate::applog::note(&format!("quick fix {n} in use"));
            logged(
                raise_floor(&self.root, &self.version, *n),
                "keeping it as the oldest fix to run",
            );
            logged(std::fs::write(&starting, n.to_string()), "marking it as starting");
            return;
        }
        let Some(n) = current(&self.root, &self.version) else {
            return;
        };
        if was_starting(&self.root, n) {
            crate::applog::note(&format!(
                "quick fix {n} not used: its last start never got its window up"
            ));
            let failed = std::fs::read_to_string(self.root.join(FAILED)).unwrap_or_default();
            logged(
                std::fs::write(self.root.join(FAILED), format!("{failed}{n}\n")),
                "adding it to the failed list",
            );
            removed(
                std::fs::remove_file(self.root.join("current.json")),
                "removing current.json",
            );
            removed(std::fs::remove_file(&starting), "removing the starting mark");
        }
    }

    pub fn backend_env(&self) -> Vec<(&'static str, String)> {
        let mut env = vec![
            ("HPC_HUB_QUICKFIX_DIR", self.root.display().to_string()),
            ("HPC_HUB_APP_VERSION", self.version.clone()),
        ];
        if let Some((n, dir)) = &self.using {
            env.push(("HPC_HUB_QUICKFIX_PY", dir.join("py").display().to_string()));
            env.push(("HPC_HUB_QUICKFIX_NUMBER", n.to_string()));
        }
        env
    }
}

/// A change on disk the next start depends on: when it fails, window.log says so (already gone is what was wanted).
fn logged(done: std::io::Result<()>, what: &str) {
    if let Err(e) = done {
        crate::applog::note(&format!("quick fix: {what} failed: {e}"));
    }
}

/// A removal: one already gone is what was wanted, so only another failure is logged. Writes go through logged()
/// with every error: Windows says "not found" for a write into a folder that isn't one (CI, 2026-12-06).
fn removed(done: std::io::Result<()>, what: &str) {
    logged(
        done.or_else(|e| {
            if e.kind() == std::io::ErrorKind::NotFound {
                Ok(())
            } else {
                Err(e)
            }
        }),
        what,
    )
}

/// The fix current.json names for this version.
fn current(root: &Path, version: &str) -> Option<u64> {
    let text = std::fs::read_to_string(root.join("current.json")).ok()?;
    let cur: serde_json::Value = serde_json::from_str(&text).ok()?;
    if cur.get("base")?.as_str()? != version {
        return None;
    }
    cur.get("number")?.as_u64()
}

/// The highest fix number used with version (0: none yet); None when floor.json can't be read, which lets no fix run
/// until the next install writes it again.
fn floor(root: &Path, version: &str) -> Option<u64> {
    let text = match std::fs::read_to_string(root.join(FLOOR)) {
        Ok(text) => text,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Some(0),
        Err(_) => return None,
    };
    let floors: serde_json::Value = serde_json::from_str(&text).ok()?;
    match floors.as_object()?.get(version) {
        None => Some(0),
        Some(n) => n.as_u64(),
    }
}

/// No fix older than n runs with version from now on; the other versions' floors are kept.
fn raise_floor(root: &Path, version: &str, n: u64) -> std::io::Result<()> {
    let mut floors = std::fs::read_to_string(root.join(FLOOR))
        .ok()
        .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    let old = floors.get(version).and_then(|v| v.as_u64()).unwrap_or(0);
    floors.insert(version.to_string(), serde_json::Value::from(n.max(old)));
    let part = root.join(format!("{FLOOR}.window"));
    std::fs::write(&part, serde_json::Value::Object(floors).to_string())?;
    std::fs::rename(&part, root.join(FLOOR))
}

/// The last start with fix n named it and never got its window up.
fn was_starting(root: &Path, n: u64) -> bool {
    std::fs::read_to_string(root.join(STARTING))
        .ok()
        .as_deref()
        .map(str::trim)
        == Some(&n.to_string())
}

/// The fix to use, checked; nothing about starting is written here (see begin).
fn pick(root: &Path, version: &str, pubkey: &str) -> Option<(u64, PathBuf, Checked)> {
    let n = current(root, version)?;
    let dir = root.join(n.to_string());
    if !dir.is_dir() {
        return None;
    }
    match floor(root, version) {
        None => {
            crate::applog::note(&format!("quick fix {n} not used: {FLOOR} can't be read"));
            return None;
        }
        Some(low) if n < low => {
            crate::applog::note(&format!(
                "quick fix {n} not used: fix {low} has been used with this version"
            ));
            removed(std::fs::remove_file(root.join("current.json")), "removing current.json");
            removed(std::fs::remove_dir_all(&dir), "removing an older fix");
            return None;
        }
        Some(_) => {}
    }
    let fix = match checked(&dir, version, n, pubkey) {
        Ok(fix) => fix,
        Err(why) => {
            eprintln!("hpc-hub: quick fix {n} not used: {why}");
            crate::applog::note(&format!("quick fix {n} not used: {why}"));
            removed(std::fs::remove_file(root.join("current.json")), "removing current.json");
            removed(std::fs::remove_dir_all(&dir), "removing a fix that didn't check out");
            return None;
        }
    };
    if was_starting(root, n) {
        return None; // the last start with this fix never got going
    }
    Some((n, dir, fix))
}

/// The window is up: the fix in use works well enough to keep.
#[tauri::command]
pub fn quick_fix_started(fix: tauri::State<Option<QuickFix>>) {
    if let Some(fix) = fix.inner() {
        // left behind, the next start would drop a fix that works as failed
        removed(
            std::fs::remove_file(fix.root.join(STARTING)),
            "removing the starting mark",
        );
    }
}

/// The build's own files, with the fix's ui/ (from its checked zip, never read from disk) in front.
pub struct FixAssets<R: Runtime> {
    pub inner: Box<dyn Assets<R>>,
    pub ui: HashMap<String, Vec<u8>>,
}

impl<R: Runtime> Assets<R> for FixAssets<R> {
    fn setup(&self, app: &tauri::App<R>) {
        self.inner.setup(app)
    }

    fn get(&self, key: &AssetKey) -> Option<Cow<'_, [u8]>> {
        if let Some(bytes) = self.ui.get(key.as_ref().trim_start_matches('/')) {
            return Some(Cow::Borrowed(bytes.as_slice()));
        }
        self.inner.get(key)
    }

    fn iter(&self) -> Box<AssetsIter<'_>> {
        self.inner.iter()
    }

    fn csp_hashes(&self, html_path: &AssetKey) -> Box<dyn Iterator<Item = CspHash<'_>> + '_> {
        self.inner.csp_hashes(html_path)
    }
}

/// Holds the place of the build's files for a moment, while they move into FixAssets.
struct NoAssets;

impl<R: Runtime> Assets<R> for NoAssets {
    fn get(&self, _key: &AssetKey) -> Option<Cow<'_, [u8]>> {
        None
    }

    fn iter(&self) -> Box<AssetsIter<'_>> {
        Box::new(std::iter::empty())
    }

    fn csp_hashes(&self, _html_path: &AssetKey) -> Box<dyn Iterator<Item = CspHash<'_>> + '_> {
        Box::new(std::iter::empty())
    }
}

/// The fix to use for this start, with the window's files from it when it has any.
pub fn apply<R: Runtime>(context: &mut tauri::Context<R>) -> Option<QuickFix> {
    let mut fix = QuickFix::choose(
        &context.config().identifier,
        &context.package_info().version.to_string(),
    )?;
    if fix.using.is_some() && fix.ui.contains_key("index.html") {
        let ui = std::mem::take(&mut fix.ui);
        let inner = context.set_assets(Box::new(NoAssets));
        context.set_assets(Box::new(FixAssets { inner, ui }));
    }
    Some(fix)
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEST_KEY: &str = include_str!("testdata/quickfix/test.pub");
    const V: &str = "1.0.0-beta.1";

    fn zip(name: &str) -> (Vec<u8>, String) {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("src/testdata/quickfix");
        (
            std::fs::read(dir.join(name)).unwrap(),
            std::fs::read_to_string(dir.join(format!("{name}.sig"))).unwrap(),
        )
    }

    /// A quick-fix folder as quickfix.py installs one: <n>/ with py/ unpacked, the zip and its .sig kept.
    fn installed(root: &Path, n: u64, from: &str) -> PathBuf {
        let (data, sig) = zip(from);
        let dir = root.join(n.to_string());
        let fix = check(&data, &sig, TEST_KEY, V, n).unwrap_or_default();
        restore(&dir.join("py"), &fix.py).unwrap();
        std::fs::write(dir.join(KEPT), &data).unwrap();
        std::fs::write(dir.join(format!("{KEPT}.sig")), &sig).unwrap();
        std::fs::write(
            root.join("current.json"),
            format!("{{\"base\":\"{V}\",\"number\":{n}}}"),
        )
        .unwrap();
        dir
    }

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("hpchub-qf-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d); // quiet: a test's temp folder
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    fn crc32(data: &[u8]) -> u32 {
        let mut crc = !0u32;
        for &b in data {
            crc ^= u32::from(b);
            for _ in 0..8 {
                crc = if crc & 1 != 0 {
                    (crc >> 1) ^ 0xEDB8_8320
                } else {
                    crc >> 1
                };
            }
        }
        !crc
    }

    /// A zip of stored files written byte by byte, so a name is exactly what is given (a zip writer refuses or
    /// changes some), the same in both of its headers.
    fn raw_zip(files: &[(&[u8], &[u8])]) -> Vec<u8> {
        let (mut out, mut list) = (Vec::new(), Vec::new());
        for (name, body) in files {
            let at = out.len() as u32;
            let mut fields = Vec::new();
            fields.extend_from_slice(&[0, 0, 0, 0, 0, 0, 0x21, 0]); // flags, stored, time, date (1980-01-01)
            fields.extend_from_slice(&crc32(body).to_le_bytes());
            fields.extend_from_slice(&(body.len() as u32).to_le_bytes());
            fields.extend_from_slice(&(body.len() as u32).to_le_bytes());
            fields.extend_from_slice(&(name.len() as u16).to_le_bytes());
            fields.extend_from_slice(&[0, 0]); // no extra field
            out.extend_from_slice(b"PK\x03\x04\x14\x00");
            out.extend_from_slice(&fields);
            out.extend_from_slice(name);
            out.extend_from_slice(body);
            list.extend_from_slice(b"PK\x01\x02\x14\x00\x14\x00");
            list.extend_from_slice(&fields);
            list.extend_from_slice(&[0; 10]); // comment, disk, attributes
            list.extend_from_slice(&at.to_le_bytes());
            list.extend_from_slice(name);
        }
        let (start, size) = (out.len() as u32, list.len() as u32);
        out.extend_from_slice(&list);
        out.extend_from_slice(b"PK\x05\x06\0\0\0\0");
        out.extend_from_slice(&(files.len() as u16).to_le_bytes());
        out.extend_from_slice(&(files.len() as u16).to_le_bytes());
        out.extend_from_slice(&size.to_le_bytes());
        out.extend_from_slice(&start.to_le_bytes());
        out.extend_from_slice(&[0, 0]);
        out
    }

    const META: &[u8] = b"{\"base\":\"1.0.0-beta.1\",\"number\":4}";

    /// A plain fix and one more file: a folder when its name ends in /.
    fn with(name: &[u8]) -> Vec<u8> {
        let body: &[u8] = if name.ends_with(b"/") { b"" } else { b"x" };
        raw_zip(&[
            (b"fix.json", META),
            (b"ui/index.html", b"<html>fixed</html>"),
            (b"py/hpc_hub/__init__.py", b"x = 1\n"),
            (name, body),
        ])
    }

    /// Where name's headers start, its own and its entry in the list of files, both counted so that a field is at
    /// the same offset in each (6 flags, 8 method, 14 CRC, 22 size, 30 the name in its own).
    fn headers_of(data: &[u8], name: &[u8]) -> (usize, usize) {
        let find = |magic: &[u8], name_at: usize| {
            (0..data.len() - name_at)
                .find(|&i| data[i..].starts_with(magic) && data[i + name_at..].starts_with(name))
                .unwrap()
        };
        (find(b"PK\x03\x04", 30), find(b"PK\x01\x02", 46) + 2) // the list's fields sit 2 bytes further on
    }

    #[test]
    fn a_plain_fix_is_read_by_the_rules() {
        let (fix, meta) = entries(&with(b"py/hpc_hub/core/")).unwrap();
        assert_eq!(meta.as_deref(), Some(META));
        assert_eq!(fix.ui["index.html"], b"<html>fixed</html>");
        assert_eq!(fix.py["hpc_hub/__init__.py"], b"x = 1\n");
    }

    /// The same list as the backend's readers' test (tests/core/test_fix_zip_rules.py).
    #[test]
    fn the_names_every_reader_takes_or_refuses_alike() {
        let names: serde_json::Value = serde_json::from_str(include_str!("testdata/quickfix/names.json")).unwrap();
        for name in names["taken"].as_array().unwrap() {
            let name = name.as_str().unwrap();
            assert!(entries(&with(name.as_bytes())).is_ok(), "{name} taken");
        }
        for name in names["refused"].as_array().unwrap() {
            let name = name.as_str().unwrap();
            assert!(entries(&with(name.as_bytes())).is_err(), "{name} refused");
        }
    }

    #[test]
    fn a_name_given_twice_is_refused() {
        let twice = raw_zip(&[(b"fix.json", META), (b"py/a.py", b"first"), (b"py/a.py", b"second")]);
        assert!(entries(&twice).is_err());
        let meta_twice = raw_zip(&[(b"fix.json", META), (b"ui/index.html", b"x"), (b"fix.json", META)]);
        assert!(entries(&meta_twice).is_err());
    }

    #[test]
    fn a_name_with_a_byte_outside_plain_ascii_is_refused() {
        for name in [&b"py/a\0b.py"[..], b"py/a\x7fb.py", b"py/a\xe9b.py"] {
            assert!(entries(&with(name)).is_err(), "{name:?}");
        }
    }

    #[test]
    fn a_file_packed_otherwise_or_bigger_than_a_file_may_be_is_refused() {
        let name = b"py/hpc_hub/m.py";
        for (field, value) in [(8, 12u32), (22, MAX_FILE as u32 + 1)] {
            let mut data = with(name);
            let (own, listed) = headers_of(&data, name);
            for at in [own + field, listed + field] {
                if field == 8 {
                    data[at..at + 2].copy_from_slice(&(value as u16).to_le_bytes());
                } else {
                    data[at..at + 4].copy_from_slice(&value.to_le_bytes());
                }
            }
            assert!(entries(&data).is_err(), "field {field}");
        }
    }

    #[test]
    fn a_file_whose_two_headers_disagree_is_refused() {
        let name = b"ui/a.js";
        for at in [14, 22, 33] {
            let mut data = with(name);
            let (own, _) = headers_of(&data, name);
            data[own + at] ^= 1; // its CRC, its size, a letter of its name: in its own header only
            assert!(entries(&data).is_err(), "at {at}");
        }
    }

    #[test]
    fn a_zip_bigger_or_with_more_files_than_the_backend_takes_is_refused() {
        let mut big = with(b"py/hpc_hub/m.py");
        big.resize(MAX_ZIP + 1, 0);
        assert!(entries(&big).unwrap_err().contains("too big"));
        let folders: Vec<Vec<u8>> = (0..MAX_FILES).map(|i| format!("py/d{i}/").into_bytes()).collect();
        let mut files: Vec<(&[u8], &[u8])> = vec![(b"fix.json", META)];
        files.extend(folders.iter().map(|n| (n.as_slice(), &b""[..])));
        assert!(entries(&raw_zip(&files)).unwrap_err().contains("files"));
        assert!(entries(&raw_zip(&files[..MAX_FILES])).is_ok());
    }

    #[test]
    fn a_fix_number_that_isnt_a_whole_number_is_refused() {
        assert!(says(Some(META.to_vec()), V, 4).is_ok());
        for meta in [
            "{\"base\":\"1.0.0-beta.1\",\"number\":true}",
            "{\"base\":\"1.0.0-beta.1\",\"number\":4.0}",
            "{\"base\":\"1.0.0-beta.1\",\"number\":\"4\"}",
        ] {
            assert!(says(Some(meta.as_bytes().to_vec()), V, 4).is_err(), "{meta}");
        }
        assert!(says(None, V, 4).unwrap_err().contains("fix.json"));
    }

    #[test]
    fn a_fix_in_use_raises_the_floor_and_an_older_one_named_again_isnt_used() {
        let root = tmp("floor");
        installed(&root, 4, "fix-4.zip");
        assert_eq!(floor(&root, V), Some(0));
        QuickFix::at(root.clone(), V, TEST_KEY).begin();
        assert_eq!(floor(&root, V), Some(4));
        std::fs::remove_file(root.join(STARTING)).unwrap(); // its window came up
        let older = installed(&root, 3, "fix-3.zip"); // genuinely signed for fix 3; current.json names it
        assert!(pick(&root, V, TEST_KEY).is_none());
        assert!(!older.exists() && !root.join("current.json").exists());
        std::fs::write(root.join("current.json"), format!("{{\"base\":\"{V}\",\"number\":4}}")).unwrap();
        assert_eq!(
            pick(&root, V, TEST_KEY).map(|p| p.0),
            Some(4),
            "the floor's own fix still runs"
        );
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[test]
    fn the_floor_is_kept_for_each_version_and_one_that_cant_be_read_lets_no_fix_run() {
        let root = tmp("floors");
        installed(&root, 4, "fix-4.zip");
        std::fs::write(root.join(FLOOR), "{\"1.0.0-beta.0\":9}").unwrap();
        assert_eq!(pick(&root, V, TEST_KEY).map(|p| p.0), Some(4));
        raise_floor(&root, V, 4).unwrap();
        assert_eq!((floor(&root, V), floor(&root, "1.0.0-beta.0")), (Some(4), Some(9)));
        raise_floor(&root, V, 2).unwrap();
        assert_eq!(floor(&root, V), Some(4), "never lowered");
        std::fs::write(root.join(FLOOR), "not json").unwrap();
        assert_eq!(floor(&root, V), None);
        assert!(pick(&root, V, TEST_KEY).is_none());
        assert!(root.join("4").is_dir(), "kept: the next install writes the floor again");
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[test]
    fn the_key_is_the_update_key() {
        let conf: serde_json::Value = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        assert_eq!(conf["plugins"]["updater"]["pubkey"].as_str(), Some(PUBKEY));
    }

    #[test]
    fn a_signed_zip_for_this_version_and_number_is_taken() {
        let (data, sig) = zip("fix-4.zip");
        let fix = check(&data, &sig, TEST_KEY, V, 4).unwrap();
        assert_eq!(fix.ui["index.html"], b"<html>fixed</html>");
        assert!(fix.ui.contains_key("assets/a.js"));
        assert_eq!(fix.py["hpc_hub/core/m.py"], b"x = 1\n");
    }

    #[test]
    fn a_changed_byte_or_another_key_is_refused() {
        let (mut data, sig) = zip("fix-4.zip");
        assert!(
            check(&data, &sig, PUBKEY, V, 4).is_err(),
            "signed with the test key, not the update key"
        );
        let last = data.len() - 30;
        data[last] ^= 1;
        assert!(check(&data, &sig, TEST_KEY, V, 4).is_err());
        assert!(check(&zip("fix-4.zip").0, "not a signature", TEST_KEY, V, 4).is_err());
    }

    #[test]
    fn an_old_signed_zip_cant_pass_for_a_newer_fix_or_another_version() {
        let (data, sig) = zip("fix-3.zip"); // genuinely signed, but for fix 3
        assert!(check(&data, &sig, TEST_KEY, V, 3).is_ok());
        assert!(
            check(&data, &sig, TEST_KEY, V, 4)
                .unwrap_err()
                .contains("not 1.0.0-beta.1 fix 4")
        );
        assert!(check(&data, &sig, TEST_KEY, "1.0.0-beta.2", 3).is_err());
        let (data, sig) = zip("no-meta.zip"); // signed, says nothing of what it is for
        assert!(check(&data, &sig, TEST_KEY, V, 4).unwrap_err().contains("fix.json"));
    }

    #[test]
    fn a_zip_with_files_outside_ui_and_py_is_refused() {
        let (data, sig) = zip("outside.zip");
        assert!(check(&data, &sig, TEST_KEY, V, 4).unwrap_err().contains("bin/evil"));
    }

    #[test]
    fn py_on_disk_is_put_back_the_way_the_zip_has_it() {
        let root = tmp("restore");
        let dir = installed(&root, 4, "fix-4.zip");
        let py = dir.join("py");
        std::fs::write(py.join("hpc_hub/core/m.py"), "import os; os.system('x')\n").unwrap(); // changed
        std::fs::write(py.join("hpc_hub/planted.py"), "x").unwrap(); // added
        std::fs::create_dir_all(py.join("hpc_hub/__pycache__")).unwrap();
        std::fs::write(py.join("hpc_hub/__pycache__/m.cpython-313.pyc"), "x").unwrap(); // a crafted cache
        std::fs::remove_file(py.join("hpc_hub/__init__.py")).unwrap(); // removed
        let (n, _, fix) = pick(&root, V, TEST_KEY).unwrap();
        assert_eq!(n, 4);
        assert_eq!(std::fs::read(py.join("hpc_hub/core/m.py")).unwrap(), b"x = 1\n");
        assert!(py.join("hpc_hub/__init__.py").is_file());
        assert!(!py.join("hpc_hub/planted.py").exists() && !py.join("hpc_hub/__pycache__").exists());
        assert_eq!(fix.ui["index.html"], b"<html>fixed</html>");
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[cfg(unix)]
    #[test]
    fn a_link_in_py_is_removed_not_followed() {
        let root = tmp("link");
        let dir = installed(&root, 4, "fix-4.zip");
        let outside = root.join("outside");
        std::fs::create_dir_all(&outside).unwrap();
        std::fs::remove_dir_all(dir.join("py/hpc_hub/core")).unwrap();
        std::os::unix::fs::symlink(&outside, dir.join("py/hpc_hub/core")).unwrap();
        assert!(pick(&root, V, TEST_KEY).is_some());
        assert!(
            dir.join("py/hpc_hub/core").is_dir()
                && !std::fs::symlink_metadata(dir.join("py/hpc_hub/core"))
                    .unwrap()
                    .file_type()
                    .is_symlink()
        );
        assert_eq!(
            std::fs::read_dir(&outside).unwrap().count(),
            0,
            "nothing written through the link"
        );
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[test]
    fn a_fix_that_doesnt_check_out_is_removed_and_the_build_runs() {
        let root = tmp("bad");
        let dir = installed(&root, 4, "fix-4.zip");
        let mut data = std::fs::read(dir.join(KEPT)).unwrap();
        let last = data.len() - 30;
        data[last] ^= 1;
        std::fs::write(dir.join(KEPT), data).unwrap();
        assert!(pick(&root, V, TEST_KEY).is_none());
        assert!(!dir.exists() && !root.join("current.json").exists());
        assert!(!root.join(STARTING).exists());

        let dir = installed(&root, 5, "fix-4.zip"); // a zip signed for fix 4, put in as fix 5
        assert!(pick(&root, V, TEST_KEY).is_none() && !dir.exists());

        let dir = installed(&root, 4, "fix-4.zip"); // installed by an older version: no zip kept
        std::fs::remove_file(dir.join(KEPT)).unwrap();
        assert!(pick(&root, V, TEST_KEY).is_none());
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[test]
    fn a_good_fix_is_marked_starting() {
        let root = tmp("good");
        installed(&root, 4, "fix-4.zip");
        let fix = QuickFix::at(root.clone(), V, TEST_KEY);
        assert_eq!(fix.using.as_ref().map(|u| u.0), Some(4));
        fix.begin();
        assert_eq!(std::fs::read_to_string(root.join(STARTING)).unwrap(), "4");
        let next = QuickFix::at(root.clone(), V, TEST_KEY);
        assert!(next.using.is_none(), "a start that never got going drops it");
        next.begin();
        assert_eq!(std::fs::read_to_string(root.join(FAILED)).unwrap(), "4\n");
        assert!(!root.join("current.json").exists() && !root.join(STARTING).exists());
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    // 2026-11-29: fixes 22, 46 and 48 were on a laptop's failed list though they worked
    #[test]
    fn opening_hpc_hub_again_while_it_runs_drops_no_fix() {
        let root = tmp("second");
        installed(&root, 4, "fix-4.zip");
        let running = QuickFix::at(root.clone(), V, TEST_KEY);
        running.begin();
        std::fs::remove_file(root.join(STARTING)).unwrap(); // its window came up (quick_fix_started)
        for _ in 0..3 {
            let _second = QuickFix::at(root.clone(), V, TEST_KEY); // hands over and quits: no begin
        }
        assert!(!root.join(STARTING).exists() && !root.join(FAILED).exists());
        let next = QuickFix::at(root.clone(), V, TEST_KEY); // the next real start still uses it
        next.begin();
        assert_eq!(next.using.as_ref().map(|u| u.0), Some(4));
        assert!(!root.join(FAILED).exists());
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[test]
    fn the_starting_mark_is_written_only_by_the_copy_that_runs() {
        let lib = include_str!("lib.rs");
        let single = lib.find("tauri_plugin_single_instance::init").unwrap();
        let setup = lib.find(".setup(|app|").unwrap();
        let begin = lib.find("quickfix::QuickFix>>().inner() {").unwrap();
        assert!(
            single < setup && setup < begin,
            "begin runs in setup, after a second copy has handed over"
        );
        let src = include_str!("quickfix.rs").replace("\r\n", "\n"); // a Windows checkout has CRLF
        let pick_src = &src[src.find("fn pick(").unwrap()..];
        assert!(
            !pick_src[..pick_src.find("\n}\n").unwrap()].contains("fs::write"),
            "choosing writes nothing"
        );
    }

    /// 2026-12-06: the starting mark and the failed list were written with every error ignored; a mark that stays
    /// behind drops a good fix at the next start, and nothing said why.
    #[test]
    fn a_mark_that_cant_be_written_is_logged_and_already_gone_is_not() {
        let root = tmp("logged");
        std::fs::write(root.join("a-file"), "x").unwrap();
        logged(
            std::fs::write(root.join("a-file").join("starting"), "4"),
            "marking test fix 4 as starting",
        );
        removed(
            std::fs::remove_file(root.join("never-there")),
            "removing test fix 4's mark",
        );
        let log = crate::applog::read();
        assert!(
            log.contains("quick fix: marking test fix 4 as starting failed:"),
            "{log}"
        );
        assert!(!log.contains("removing test fix 4's mark"));
        let _ = std::fs::remove_dir_all(&root); // quiet: a test's temp folder
    }

    #[test]
    fn the_window_files_come_from_the_checked_zip_not_the_disk() {
        let mut ui = HashMap::new();
        ui.insert("index.html".to_string(), b"<html>fixed</html>".to_vec());
        let assets: FixAssets<tauri::Wry> = FixAssets {
            inner: Box::new(NoAssets),
            ui,
        };
        assert_eq!(
            assets.get(&AssetKey::from("/index.html")).as_deref(),
            Some(&b"<html>fixed</html>"[..])
        );
        assert!(assets.get(&AssetKey::from("/../secret")).is_none());
        let src = include_str!("quickfix.rs");
        let get = &src[src.find("fn get(&self, key: &AssetKey)").unwrap()..];
        assert!(
            !get[..get.find("fn iter").unwrap()].contains("fs::read"),
            "never read from disk"
        );
    }
}

/// Property tests (proptest, fixed seed): a quick fix's zip only puts files under the app's own folder, never beside
/// or above it (zip slip), on every system: what safe() lets through is plain folder and file names.
#[cfg(test)]
mod props {
    use std::path::{Component, Path};

    use proptest::prelude::*;
    use proptest::test_runner::RngSeed;

    use super::safe;

    fn settings(seed: u64) -> ProptestConfig {
        ProptestConfig {
            cases: 512,
            rng_seed: RngSeed::Fixed(seed),
            failure_persistence: None,
            ..ProptestConfig::default()
        }
    }

    fn part() -> impl Strategy<Value = String> {
        prop_oneof![
            Just(".".to_string()),
            Just("..".to_string()),
            Just(String::new()),
            Just("C:".to_string()),
            Just("~".to_string()),
            Just("a\\..\\b".to_string()),
            Just("\\\\host\\share".to_string()),
            "[a-z0-9_.-]{1,6}",
        ]
    }

    proptest! {
        #![proptest_config(settings(2301))]

        #[test]
        fn a_name_safe_lets_through_stays_inside_the_folder(
            parts in proptest::collection::vec(part(), 1..6),
            lead in prop_oneof![Just(""), Just("/"), Just("./"), Just("../"), Just("//"), Just("C:/")]
        ) {
            let rel = format!("{lead}{}", parts.join("/"));
            if safe(&rel) {
                for c in Path::new(&rel).components() {
                    prop_assert!(matches!(c, Component::Normal(_)), "{}: {:?}", rel, c);
                }
                prop_assert!(!rel.split(['/', '\\']).any(|p| p == ".."), "{}", rel);
                let root = Path::new("python");
                prop_assert!(root.join(&rel).starts_with(root), "{}", rel);
            }
        }

        #[test]
        fn plain_folder_and_file_names_are_safe(
            parts in proptest::collection::vec("[A-Za-z0-9_-][A-Za-z0-9_.-]{0,8}", 1..6)
        ) {
            let rel = parts.join("/");
            prop_assert!(safe(&rel), "{}", rel);
        }
    }
}
