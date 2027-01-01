//! The window's own log file, window.log beside the backend's hpc-hub.log (hpc_hub/core/applog.py, the same folder
//! as hpc_hub/core/paths.py log_dir): a panic here, and on Linux everything the app prints after it restarted for an
//! update. 2026-12-06: the owner's window closed by itself after 16 hours and nothing said why, because the copy
//! started after the update had its output thrown away. A bug report sends the end of it (report.py).

use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard};

pub const NAME: &str = "window.log";
/// Bytes, before it is moved to window.log.1 when opened.
pub const MAX: u64 = 1_000_000;

/// The log folder, as the backend's log_dir: %APPDATA%\HPC Hub\logs on Windows, else $XDG_CACHE_HOME/hpc-hub.
/// Tests write to a folder of their own, never to your real log.
pub fn dir() -> Option<PathBuf> {
    if cfg!(test) {
        return Some(std::env::temp_dir().join(format!("hpc-hub-window-log-test-{}", std::process::id())));
    }
    dir_from(|k| std::env::var_os(k), cfg!(windows))
}

fn dir_from(var: impl Fn(&str) -> Option<std::ffi::OsString>, windows: bool) -> Option<PathBuf> {
    if windows {
        return var("APPDATA").map(|a| PathBuf::from(a).join(crate::testapp::folder(true)).join("logs"));
    }
    let base = var("XDG_CACHE_HOME")
        .map(PathBuf::from)
        .or_else(|| var("HOME").map(|h| PathBuf::from(h).join(".cache")))?;
    Some(base.join(crate::testapp::folder(false)))
}

/// window.log to add to (moved to .1 first once past MAX), private to you; None if it can't be written.
pub fn open() -> Option<File> {
    let dir = dir()?;
    std::fs::create_dir_all(&dir).ok()?;
    let path = dir.join(NAME);
    if std::fs::metadata(&path).map(|m| m.len() > MAX).unwrap_or(false) {
        let _ = std::fs::rename(&path, dir.join(format!("{NAME}.1"))); // quiet: the log can't log this; it just grows
    }
    let mut options = OpenOptions::new();
    options.create(true).append(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(path).ok()
}

fn now() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("unix time {secs}")
}

/// One writer at a time, so the size check and the move to .1 in open() can't race either.
static WRITING: Mutex<()> = Mutex::new(());

/// One line in the log, with the time. The line goes out in one write: writeln! wrote the time, the space and the
/// text as separate writes, so two threads noting at once mixed their lines into one ("unix time 1unix time 1 the
/// backend stopped ...: 43the backend stopped ...: 44", CI 2026-12-07).
pub fn note(line: &str) {
    let text = format!("{} {line}\n", now());
    // not lock(): it notes a poisoned lock, which would come back here
    let _one = WRITING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(mut f) = open() {
        let _ = f.write_all(text.as_bytes()); // quiet: nowhere left to say the log can't be written
    }
}

/// The mutex's value even when a thread panicked while holding it. The panic is in this log already (catch_panics),
/// and one broken call must not break every later one: a poisoned lock used to fail, or quietly do nothing, for the
/// rest of the run (2026-12-06). Said once per lock: the poison is cleared.
pub fn lock<'a, T>(m: &'a Mutex<T>, what: &str) -> MutexGuard<'a, T> {
    m.lock().unwrap_or_else(|poisoned| {
        note(&format!("{what}: a panic left it locked; carrying on"));
        m.clear_poison();
        poisoned.into_inner()
    })
}

/// A panic goes in the log (with where it happened) before it does what it did before.
pub fn catch_panics() {
    let before = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        note(&format!(
            "HPC Hub's window panicked: {info}\n{}",
            std::backtrace::Backtrace::force_capture()
        ));
        before(info);
    }));
}

/// What the tests' log holds so far.
#[cfg(test)]
pub fn read() -> String {
    dir()
        .and_then(|d| std::fs::read_to_string(d.join(NAME)).ok())
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;

    #[test]
    fn the_folder_is_the_backends() {
        let env = |k: &str| match k {
            "HOME" => Some(OsString::from("/home/jdoe")),
            "APPDATA" => Some(OsString::from("C:\\Users\\jdoe\\AppData\\Roaming")),
            _ => None,
        };
        // as in hpc_hub/core/paths.py: HPC Hub Dev has folders of its own
        let (plain, windows) = match crate::testapp::TEST_APP {
            false => ("hpc-hub", "HPC Hub"),
            true => ("hpc-hub-dev", "HPC Hub Dev"),
        };
        assert_eq!(
            dir_from(env, false),
            Some(PathBuf::from("/home/jdoe/.cache").join(plain))
        );
        assert_eq!(
            dir_from(env, true),
            Some(
                PathBuf::from("C:\\Users\\jdoe\\AppData\\Roaming")
                    .join(windows)
                    .join("logs")
            )
        );
        let xdg = |k: &str| (k == "XDG_CACHE_HOME").then(|| OsString::from("/tmp/c"));
        assert_eq!(dir_from(xdg, false), Some(PathBuf::from("/tmp/c").join(plain)));
    }

    #[test]
    fn lines_noted_at_once_from_many_threads_stay_whole() {
        let threads: Vec<_> = (0..8)
            .map(|t| std::thread::spawn(move || (0..50).for_each(|i| note(&format!("whole-line-check t{t} i{i} end")))))
            .collect();
        threads.into_iter().for_each(|h| h.join().unwrap());
        let log = read();
        let ours: Vec<&str> = log.lines().filter(|l| l.contains("whole-line-check")).collect();
        assert_eq!(ours.len(), 400, "lines were mixed together");
        for l in ours {
            assert!(l.starts_with("unix time ") && l.ends_with(" end"), "{l}");
            assert_eq!(l.matches("whole-line-check").count(), 1, "{l}");
        }
    }

    #[test]
    fn tests_never_write_the_real_log() {
        let d = dir().unwrap();
        assert!(
            d.starts_with(std::env::temp_dir()) && d.to_string_lossy().contains("test"),
            "{d:?}"
        );
    }

    #[test]
    fn a_lock_a_panic_left_behind_still_works_and_says_so() {
        let m = std::sync::Arc::new(Mutex::new(1));
        let held = m.clone();
        let _ = std::thread::spawn(move || {
            // quiet: it panics on purpose
            let _g = held.lock().unwrap();
            panic!("on purpose, in a test");
        })
        .join();
        assert!(m.is_poisoned());
        *lock(&m, "the poisoned test lock") += 1;
        assert_eq!(*lock(&m, "the poisoned test lock"), 2);
        assert!(!m.is_poisoned());
        assert_eq!(
            read().matches("the poisoned test lock: a panic left it locked").count(),
            1
        );
    }
}
