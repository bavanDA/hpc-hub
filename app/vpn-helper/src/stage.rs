//! The admin-only folder a setup runs in (docs/design/vpn-helper.md "Running the helper as admin"): the app's elevated
//! step makes it, copies this helper into it, checks the copy's SHA-256 and only then runs it. Here: bringing the files
//! install needs into it (Windows), and removing the folders of setups that were stopped before they removed theirs.

/// In a setup's folder: where `bring` puts the files. Never beside the helper, which would look there for its DLLs.
#[cfg(any(windows, target_os = "macos", test))]
pub const FILES: &str = "files";

#[cfg(any(windows, test))]
pub use bring::{LIMITS, bring};
#[cfg(any(windows, target_os = "macos", test))]
pub use left::clean;

#[cfg(any(windows, test))]
mod bring {
    use std::collections::BTreeMap;
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::process::{Command, Stdio};
    use std::thread::sleep;
    use std::time::{Duration, Instant};

    use crate::install::{MAX_FILE, plain_path};

    /// The most `bring` copies in all, in bytes, and how long it may take (some tens of MB on this computer's disk).
    pub struct Limits {
        pub bytes: u64,
        pub time: Duration,
    }

    pub const LIMITS: Limits = Limits {
        bytes: MAX_FILE,
        time: Duration::from_secs(60),
    };

    fn size(to: &Path, names: &[PathBuf]) -> u64 {
        let sizes = names.iter().filter_map(|n| fs::symlink_metadata(to.join(n)).ok());
        sizes.map(|m| m.len()).sum()
    }

    /// Copy the files of `list`, by name, from `from` (in the app's folder, which its user can change) to `to`, with
    /// Windows' `robocopy`: it is not steered through a link to another computer, as opening each path here could be.
    /// Nothing that isn't on the list is copied, however much is there. Over a limit it is stopped, with an error.
    /// What came is not checked here: read_verified reads it from `to`.
    pub fn bring(
        robocopy: &Path,
        from: &Path,
        to: &Path,
        list: &[(&str, &str, bool)],
        limits: &Limits,
    ) -> Result<(), String> {
        let end = Instant::now() + limits.time;
        let mut names = Vec::new();
        let mut folders: BTreeMap<PathBuf, Vec<PathBuf>> = BTreeMap::new();
        for (rel, ..) in list {
            let path = plain_path(rel)?;
            let name = path.file_name().ok_or("a file with no name")?.into();
            let folder = path.parent().unwrap_or(Path::new("")).to_path_buf();
            folders.entry(folder).or_default().push(name);
            names.push(path);
        }
        for (folder, files) in &folders {
            // not join(""): it would end the path with a separator
            let within = |root: &Path| root.components().chain(folder.components()).collect::<PathBuf>();
            let mut copy = Command::new(robocopy)
                .args([within(from), within(to)])
                .args(files)
                .arg(format!("/MAX:{}", limits.bytes))
                // /XJ: no link is followed; no folder below this one (/E, /S) and no second try
                .args(["/XJ", "/COPY:D", "/R:0", "/W:0", "/NJH", "/NJS", "/NFL", "/NDL", "/NP"])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .map_err(|e| format!("Can't start {}: {e}", robocopy.display()))?;
            let mut over = None;
            let status = loop {
                let ended = copy.try_wait().map_err(|e| format!("robocopy: {e}"))?;
                if over.is_none() && size(to, &names) > limits.bytes {
                    over = Some(format!("more than {} bytes", limits.bytes));
                } else if over.is_none() && ended.is_none() && Instant::now() >= end {
                    over = Some(format!("not done after {} seconds", limits.time.as_secs()));
                }
                match (ended, &over) {
                    (None, Some(_)) => {
                        let _ = copy.kill();
                        let _ = copy.wait();
                        break None;
                    }
                    (Some(status), _) => break status.code(),
                    (None, None) => sleep(Duration::from_millis(50)),
                }
            };
            if let Some(why) = over {
                return Err(format!(
                    "Copying the VPN's files was stopped: {why}. Nothing was installed."
                ));
            }
            // below 8 robocopy did what it was asked (1: files were copied, 2: others are there, ...)
            if status.is_none_or(|code| !(0..8).contains(&code)) {
                return Err(format!("Can't copy the VPN's files from {}", within(from).display()));
            }
        }
        Ok(())
    }
}

#[cfg(any(windows, target_os = "macos", test))]
mod left {
    use std::fs;
    use std::io;
    use std::path::Path;
    use std::time::{Duration, SystemTime};

    use super::FILES;
    use crate::paths::HELPER;

    /// A folder changed this recently may be a setup that runs now: the steps before its helper runs take seconds.
    const BUSY: Duration = Duration::from_secs(120);

    /// Is this what a setup calls its folder, exactly? "HPC Hub VPN setup." and, on Windows, 16 hex digits
    /// (vpn_helper.py windows_stage), else mktemp's 6 letters and digits (macos_shell).
    pub fn is_name(name: &str) -> bool {
        name.strip_prefix("HPC Hub VPN setup.").is_some_and(|run| {
            if cfg!(windows) {
                run.len() == 16 && run.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
            } else {
                run.len() == 6 && run.bytes().all(|b| b.is_ascii_alphanumeric())
            }
        })
    }

    /// Does the folder hold only what a setup puts there (no link among it) and, on macOS, belong to the account this
    /// runs as (root) and to it alone, as mktemp makes it? On Windows only an administrator can make one in Program
    /// Files at all.
    fn is_ours(dir: &Path) -> io::Result<bool> {
        let meta = fs::symlink_metadata(dir)?;
        if !meta.is_dir() {
            return Ok(false); // a file, or a link or junction, which is_dir never follows here
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            if meta.uid() != unsafe { libc::geteuid() } || meta.mode() & 0o077 != 0 {
                return Ok(false);
            }
        }
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            let name = entry.file_name();
            let known =
                (kind.is_file() && (name == HELPER || name == "sha256.txt")) || (kind.is_dir() && name == FILES);
            if !known {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// Remove `dir` unless it is a setup that runs now: changed just now, or its helper's file is in use (Windows
    /// doesn't delete a running program). remove_dir_all removes a link itself, never what it leads to.
    fn remove(dir: &Path, now: SystemTime) -> io::Result<()> {
        let changed = fs::symlink_metadata(dir)?.modified()?;
        let age = now.duration_since(changed).unwrap_or_else(|later| later.duration());
        if age < BUSY || !is_ours(dir)? {
            return Ok(());
        }
        match fs::remove_file(dir.join(HELPER)) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
            _ => {}
        }
        fs::remove_dir_all(dir)
    }

    /// Remove every folder in `parent` that a stopped setup left, but not `own`, this setup's. All are tried; the
    /// error is of the last one that couldn't be removed.
    pub fn clean(parent: &Path, own: Option<&Path>, now: SystemTime) -> Result<(), String> {
        let entries = fs::read_dir(parent).map_err(|e| format!("Can't read {}: {e}", parent.display()))?;
        let mut result = Ok(());
        for entry in entries.flatten() {
            let name = entry.file_name();
            let mine = own.is_some_and(|o| o.file_name() == Some(&name));
            if mine || !name.to_str().is_some_and(is_name) {
                continue;
            }
            if let Err(e) = remove(&entry.path(), now) {
                result = Err(format!("Can't remove {}: {e}", entry.path().display()));
            }
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::time::{Duration, SystemTime};

    use super::bring::Limits;
    use super::left::is_name;
    use super::*;
    use crate::openconnect::PROGRAM;
    use crate::paths::HELPER;

    struct Temp(PathBuf);

    impl Temp {
        fn new(tag: &str) -> Self {
            let dir = std::env::temp_dir().join(format!("hpchub-stage-{tag}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&dir);
            fs::create_dir_all(&dir).unwrap();
            Temp(dir)
        }
    }

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    /// A run's folder name; `n` makes it another run's.
    fn name(n: u8) -> String {
        let run = if cfg!(windows) { "0123456789abcde" } else { "aB3xY" };
        format!("HPC Hub VPN setup.{run}{n}")
    }

    fn folder(parent: &Path, name: &str, files: &[&str]) -> PathBuf {
        let dir = parent.join(name);
        fs::create_dir_all(&dir).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).unwrap();
        }
        for f in files {
            let path = dir.join(f);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, "x").unwrap();
        }
        dir
    }

    #[cfg(unix)]
    fn link(to: &Path, at: &Path) {
        std::os::unix::fs::symlink(to, at).unwrap();
    }

    /// A junction, which needs no permission to make.
    #[cfg(windows)]
    fn link(to: &Path, at: &Path) {
        let made = std::process::Command::new(crate::windows::system_dir().join("cmd.exe"))
            .args(["/c", "mklink", "/J"])
            .args([at, to])
            .output()
            .unwrap();
        assert!(made.status.success(), "{made:?}");
    }

    fn later() -> SystemTime {
        SystemTime::now() + Duration::from_secs(3600)
    }

    #[test]
    fn removes_the_folders_of_stopped_setups_and_nothing_else() {
        let t = Temp::new("clean");
        let outside = folder(&t.0, "outside", &[HELPER]);
        let parent = t.0.join("parent");
        folder(&parent, &name(0), &[]); // stopped before the copy
        folder(&parent, &name(1), &[HELPER, "sha256.txt", "files/openconnect/a.dll"]);
        link(&outside, &parent.join(name(1)).join(FILES).join("link"));
        let own = folder(&parent, &name(2), &[HELPER]);
        let kept = [
            folder(&parent, &name(3), &[HELPER, "notes.txt"]), // someone else's file in it
            folder(&parent, "HPC Hub VPN", &[HELPER]),
            folder(&parent, "HPC Hub VPN setup", &[HELPER]),
            folder(&parent, &format!("{}.old", name(0)), &[HELPER]),
            folder(&parent, &format!("My {}", name(0)), &[HELPER]),
            own.clone(),
        ];
        let linked = parent.join(name(4));
        link(&outside, &linked);
        let inside = folder(&parent, &name(5), &[]);
        link(&outside, &inside.join(FILES));
        fs::write(parent.join(name(6)), "a file").unwrap();

        clean(&parent, Some(&own), later()).unwrap();
        assert!(!parent.join(name(0)).exists() && !parent.join(name(1)).exists());
        for dir in &kept {
            assert!(dir.is_dir(), "{}", dir.display());
        }
        assert!(kept[0].join(HELPER).exists() && own.join(HELPER).exists());
        assert!(fs::symlink_metadata(&linked).is_ok() && inside.exists() && parent.join(name(6)).exists());
        assert!(outside.join(HELPER).exists(), "no link is followed");
    }

    #[test]
    fn a_folder_changed_just_now_is_a_setup_that_runs() {
        let t = Temp::new("busy");
        let dir = folder(&t.0, &name(0), &[HELPER]);
        clean(&t.0, None, SystemTime::now()).unwrap();
        assert!(dir.join(HELPER).exists());
        clean(&t.0, None, later()).unwrap();
        assert!(!dir.exists());
        assert!(clean(&t.0.join("missing"), None, later()).is_err());
    }

    /// Windows' file is in use while the program runs: that setup is left whole.
    #[cfg(windows)]
    #[test]
    fn a_setup_whose_helper_runs_is_left_alone() {
        let t = Temp::new("runs");
        let dir = folder(&t.0, &name(0), &["sha256.txt"]);
        fs::copy(crate::windows::system_dir().join("ping.exe"), dir.join(HELPER)).unwrap();
        let mut running = std::process::Command::new(dir.join(HELPER))
            .args(["-n", "30", "127.0.0.1"])
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        let cleaned = clean(&t.0, None, later());
        let whole = dir.join(HELPER).exists() && dir.join("sha256.txt").exists();
        running.kill().unwrap();
        running.wait().unwrap();
        assert!(cleaned.is_err() && whole);
    }

    /// macOS: mktemp's folder is its owner's alone; one others can read was not made by a setup.
    #[cfg(unix)]
    #[test]
    fn a_folder_open_to_others_is_not_a_setups() {
        use std::os::unix::fs::PermissionsExt;
        let t = Temp::new("open");
        let dir = folder(&t.0, &name(0), &[HELPER]);
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o755)).unwrap();
        clean(&t.0, None, later()).unwrap();
        assert!(dir.join(HELPER).exists());
    }

    #[test]
    fn only_a_runs_exact_name_counts() {
        assert!(is_name(&name(0)));
        let shorter = &name(0)[..name(0).len() - 1];
        for odd in [
            shorter,
            &format!("{}0", name(0)),
            &format!("{shorter}-"),
            "HPC Hub VPN setup.",
            "",
        ] {
            assert!(!is_name(odd), "{odd}");
        }
    }

    const LIST: &[(&str, &str, bool)] = &[(PROGRAM, "", true), ("licenses/a b/COPYING", "", false)];

    /// <tmp>/from with the listed files and much that isn't on the list.
    fn app(tag: &str) -> (Temp, PathBuf, PathBuf) {
        let t = Temp::new(tag);
        let files = [
            PROGRAM,
            "licenses/a b/COPYING",
            "planted.dll",
            "licenses/planted",
            "deep/er/planted",
        ];
        let from = folder(&t.0, "from", &files);
        let to = t.0.join("files").join("openconnect");
        (t, from, to)
    }

    /// Everything under `dir`, as paths with `/`.
    fn all(dir: &Path) -> Vec<String> {
        let mut out = Vec::new();
        for entry in fs::read_dir(dir).unwrap().flatten() {
            let name = entry.file_name().into_string().unwrap();
            if entry.file_type().unwrap().is_dir() {
                out.extend(all(&entry.path()).iter().map(|p| format!("{name}/{p}")));
            } else {
                out.push(name);
            }
        }
        out.sort();
        out
    }

    fn listed() -> Vec<String> {
        let mut names: Vec<String> = LIST.iter().map(|(p, ..)| p.to_string()).collect();
        names.sort();
        names
    }

    #[cfg(windows)]
    #[test]
    fn robocopy_brings_only_the_listed_files() {
        let robocopy = crate::windows::system_dir().join("robocopy.exe");
        let (_t, from, to) = app("bring");
        bring(&robocopy, &from, &to, LIST, &LIMITS).unwrap();
        assert_eq!(all(&to), listed());
        // one over the limit is left out by /MAX (read_verified then misses it); more in all is an error
        let (_t, from, to) = app("bring-big");
        fs::write(from.join(PROGRAM), "12345678").unwrap();
        let limits = |bytes| Limits { bytes, ..LIMITS };
        bring(&robocopy, &from, &to, LIST, &limits(7)).unwrap();
        assert_eq!(all(&to), ["licenses/a b/COPYING"]);
        let err = bring(&robocopy, &from, &to, LIST, &limits(8)).unwrap_err();
        assert!(err.contains("more than 8 bytes"), "{err}");
        let err = bring(&robocopy, &from.join("missing"), &to, LIST, &LIMITS).unwrap_err();
        assert!(err.contains("Can't copy"), "{err}");
    }

    /// A stand-in for robocopy: `body` runs in sh with `src`, `dst` and `names` (one a line) from its arguments.
    #[cfg(unix)]
    fn robocopy(t: &Temp, body: &str) -> PathBuf {
        use std::os::unix::fs::PermissionsExt;
        let path = t.0.join("robocopy");
        let script = format!(
            "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$0.log\"\nsrc=$1 dst=$2; shift 2\n/bin/mkdir -p \"$dst\"\n{body}\n"
        );
        fs::write(&path, script).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o755)).unwrap();
        path
    }

    #[cfg(unix)]
    const COPY: &str = r#"for a in "$@"; do case $a in /*) ;; *) /bin/cp "$src/$a" "$dst/$a" ;; esac; done; exit 1"#;

    #[cfg(unix)]
    #[test]
    fn brings_only_the_listed_files_by_name() {
        let (t, from, to) = app("names");
        let program = robocopy(&t, COPY);
        bring(&program, &from, &to, LIST, &LIMITS).unwrap();
        assert_eq!(all(&to), listed());
        let log = fs::read_to_string(t.0.join("robocopy.log")).unwrap();
        assert_eq!(log.lines().count(), 2, "one for each folder: {log}");
        assert!(
            log.lines()
                .all(|l| l.contains("/MAX:") && l.contains("/XJ") && l.contains("/R:0"))
        );
        assert!(
            !log.contains("/E") && !log.contains("/S") && !log.contains("/MIR"),
            "never a whole folder: {log}"
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_copy_that_takes_too_long_or_grows_too_big_is_stopped() {
        let short = |bytes, time| Limits {
            bytes,
            time: Duration::from_millis(time),
        };
        let (t, from, to) = app("slow");
        let started = std::time::Instant::now();
        let err = bring(&robocopy(&t, "exec /bin/sleep 30"), &from, &to, LIST, &short(100, 300)).unwrap_err();
        assert!(err.contains("not done"), "{err}");
        let grows = format!("printf 1234567890 > \"$dst/{PROGRAM}\"; exec /bin/sleep 30");
        let err = bring(&robocopy(&t, &grows), &from, &to, LIST, &short(9, 20_000)).unwrap_err();
        assert!(err.contains("more than 9 bytes"), "{err}");
        assert!(started.elapsed() < Duration::from_secs(15), "both were stopped");
        // done before anyone looked: still an error
        let quick = format!("printf 1234567890 > \"$dst/{PROGRAM}\"; exit 1");
        assert!(bring(&robocopy(&t, &quick), &from, &to, LIST, &short(9, 20_000)).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_copy_that_fails_or_a_path_out_of_the_folder_is_an_error() {
        let (t, from, to) = app("fails");
        assert!(bring(&robocopy(&t, "exit 7"), &from, &to, LIST, &LIMITS).is_ok());
        assert!(bring(&robocopy(&t, "exit 8"), &from, &to, LIST, &LIMITS).is_err());
        assert!(bring(&t.0.join("none"), &from, &to, LIST, &LIMITS).is_err());
        let program = robocopy(&t, "exit 1");
        assert!(bring(&program, &from, &to, &[("../x", "", false)], &LIMITS).is_err());
    }
}
