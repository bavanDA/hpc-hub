//! `install` and `uninstall`: copy the helper and openconnect into the admin-owned folder, write config.json,
//! register the service (Windows) or launchd daemon (macOS) and start it.
//!
//! The files come from the app's own folder, which its user can change (a per-user install on Windows), while install
//! runs as admin. So only the files this helper was built with are copied: their SHA-256 is built into it
//! (build.rs, from HPCHUB_VPN_BUNDLE), each one is checked as it is read, and the bytes checked are the bytes written.

use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Component, Path, PathBuf};

use crate::config::Config;
use crate::paths::{CONFIG, HELPER};
use crate::{openconnect, options, sha256};

/// The files of `<resources>/vpn/openconnect` this helper may install: (path under that folder with `/`, SHA-256
/// in hex, executable), made by build.rs. Empty when it was built without HPCHUB_VPN_BUNDLE: then it installs nothing.
pub mod bundle {
    include!(concat!(env!("OUT_DIR"), "/bundle.rs"));
}

/// Largest file install copies, and the most it copies in all (openconnect and its libraries are some tens of MB).
pub const MAX_FILE: u64 = 256 * 1024 * 1024;

pub struct Install {
    pub users: Vec<String>,
    pub gateways: Vec<String>,
    /// DNS suffixes split DNS may name
    pub domains: Vec<String>,
    /// (gateway, pin-sha256) an administrator accepts for that gateway
    pub pins: Vec<(String, String)>,
    pub from: PathBuf,
}

pub fn parse(args: &[String]) -> Result<Install, String> {
    let mut a = Install {
        users: vec![],
        gateways: vec![],
        domains: vec![],
        pins: vec![],
        from: PathBuf::new(),
    };
    for (name, value) in options(args, &["user", "gateway", "domain", "pin", "from"])? {
        match name.as_str() {
            "user" => a.users.push(value),
            "gateway" => a.gateways.push(value),
            "domain" => a.domains.push(value),
            "pin" => match value.split_once('=') {
                Some((host, pin)) if !host.is_empty() && pin.starts_with("pin-") => {
                    a.pins.push((host.to_string(), pin.to_string()))
                }
                _ => return Err(format!("--pin needs <gateway host>=pin-sha256:..., not {value}")),
            },
            _ => a.from = PathBuf::from(value),
        }
    }
    if a.users.is_empty() || a.gateways.is_empty() || a.from.as_os_str().is_empty() {
        return Err("install needs --user, --gateway and --from".into());
    }
    Ok(a)
}

/// A file read and checked: where it goes under the openconnect folder, its bytes, and whether it runs.
pub struct Verified {
    path: PathBuf,
    bytes: Vec<u8>,
    exec: bool,
}

/// `rel` ("lib/libx.dylib") as a relative path of plain names only: no "..", ".", root or empty part.
pub fn plain_path(rel: &str) -> Result<PathBuf, String> {
    let parts: Vec<&str> = rel.split('/').collect();
    let path: PathBuf = parts.iter().collect();
    // an empty part ("a//b", "a/", "") drops out of `path`, so the count below refuses it too
    let plain = parts.iter().all(|p| !p.contains('\\'))
        && path.components().count() == parts.len()
        && path.components().all(|c| matches!(c, Component::Normal(_)));
    if plain {
        Ok(path)
    } else {
        Err(format!("{rel:?} is not a path inside the openconnect folder"))
    }
}

/// Read every file of `list` from `from` (the app's openconnect folder) and check its SHA-256, before anything is
/// changed. Refuses an empty list, a list without openconnect itself, and any file that differs.
pub fn read_verified(from: &Path, list: &[(&str, &str, bool)]) -> Result<Vec<Verified>, String> {
    read_at_most(from, list, MAX_FILE)
}

/// Open `path` to read it, only if it is a file: a pipe or a device in its place would never end. Opened without
/// waiting (a pipe waits for its writer), then asked what it is, so it can't change in between.
fn open_file(path: &Path) -> io::Result<File> {
    let mut options = File::options();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NONBLOCK);
    }
    let file = options.open(path)?;
    if !file.metadata()?.is_file() {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "it is not a file"));
    }
    Ok(file)
}

/// `read_verified` with files of at most `max` bytes.
fn read_at_most(from: &Path, list: &[(&str, &str, bool)], max: u64) -> Result<Vec<Verified>, String> {
    if list.is_empty() {
        return Err("this helper was built without the list of files it may install (HPCHUB_VPN_BUNDLE)".into());
    }
    if !list.iter().any(|(p, ..)| *p == openconnect::PROGRAM) {
        return Err(format!(
            "the list of files this helper may install has no {}",
            openconnect::PROGRAM
        ));
    }
    let mut out = Vec::with_capacity(list.len());
    for (rel, sha, exec) in list {
        let path = plain_path(rel)?;
        let src = from.join(&path);
        let mut bytes = Vec::new();
        open_file(&src)
            .and_then(|f| f.take(max + 1).read_to_end(&mut bytes))
            .map_err(|e| format!("Can't read {}: {e}", src.display()))?;
        if bytes.len() as u64 > max || !sha256::hex(&bytes).eq_ignore_ascii_case(sha) {
            return Err(format!(
                "{} is not the file this VPN helper was built with, so nothing was installed. Install HPC Hub again.",
                src.display()
            ));
        }
        out.push(Verified {
            path,
            bytes,
            exec: *exec,
        });
    }
    Ok(out)
}

/// Write the checked files under `to` (folders as needed). On Unix, mode 0755 for programs, 0644 for the rest.
pub fn write_verified(to: &Path, files: &[Verified]) -> Result<(), String> {
    for f in files {
        let dst = to.join(&f.path);
        if let Some(parent) = dst.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("Can't create {}: {e}", parent.display()))?;
        }
        fs::write(&dst, &f.bytes).map_err(|e| format!("Can't write {}: {e}", dst.display()))?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = if f.exec { 0o755 } else { 0o644 };
            fs::set_permissions(&dst, fs::Permissions::from_mode(mode)).map_err(|e| e.to_string())?;
        }
        #[cfg(not(unix))]
        let _ = f.exec;
    }
    Ok(())
}

/// `verify --from <resources/vpn>`: check the shipped openconnect folder against the list built in, changing
/// nothing (the release build runs it on the bundle it made).
pub fn verify(args: &[String]) -> Result<(), String> {
    let mut from = None;
    for (_, value) in options(args, &["from"])? {
        from = Some(PathBuf::from(value));
    }
    let from = from.ok_or("verify needs --from")?;
    let files = read_verified(&openconnect::folder(&from), bundle::FILES)?;
    if files.iter().map(|f| f.bytes.len() as u64).sum::<u64>() > MAX_FILE {
        return Err(format!(
            "the files are more than {MAX_FILE} bytes in all, which install wouldn't copy"
        ));
    }
    println!("{} files match the ones this helper was built with", files.len());
    Ok(())
}

/// The running helper, read before anything is replaced (install may run from the install folder).
fn this_program() -> Result<Vec<u8>, String> {
    let me = std::env::current_exe().map_err(|e| format!("Can't find this program: {e}"))?;
    fs::read(&me).map_err(|e| format!("Can't read {}: {e}", me.display()))
}

/// The checked openconnect folder from `--from`, read before anything is changed.
#[cfg(not(windows))]
fn openconnect_files(from: &Path) -> Result<Vec<Verified>, String> {
    read_verified(&openconnect::folder(from), bundle::FILES)
}

/// The same on Windows, where this runs from the setup's admin-only folder (vpn_helper.py windows_elevation): the
/// files of the list alone are copied into a folder there first (stage::bring), and read from that copy.
#[cfg(windows)]
fn openconnect_files(from: &Path) -> Result<Vec<Verified>, String> {
    use crate::stage;
    let me = std::env::current_exe().map_err(|e| format!("Can't find this program: {e}"))?;
    let files = me.parent().ok_or("This program is in no folder")?.join(stage::FILES);
    let robocopy = crate::windows::system_dir().join("robocopy.exe"); // Windows' own, whatever the environment says
    let (src, dst) = (openconnect::folder(from), openconnect::folder(&files));
    let read = stage::bring(&robocopy, &src, &dst, bundle::FILES, &stage::LIMITS)
        .and_then(|()| read_verified(&dst, bundle::FILES));
    let _ = remove_dir(&files);
    read
}

/// Remove the folders of setups that were stopped part way (stage.rs), beside the install folder.
#[cfg(any(target_os = "macos", windows))]
fn clean_stages() -> Result<(), String> {
    let dir = crate::paths::dir()?;
    let me = std::env::current_exe().ok();
    let own = me.as_deref().and_then(Path::parent);
    match dir.parent() {
        Some(parent) => crate::stage::clean(parent, own, std::time::SystemTime::now()),
        None => Ok(()),
    }
}

/// Remove `dir` (or a symlink in its place) if it is there.
fn remove_dir(dir: &Path) -> io::Result<()> {
    match fs::symlink_metadata(dir) {
        Ok(m) if m.is_dir() => fs::remove_dir_all(dir),
        Ok(_) => fs::remove_file(dir),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
    }
}

/// Write the checked openconnect files, the helper and config.json into `dir` (fresh).
fn fill(dir: &Path, files: &[Verified], me: &[u8], config: &Config) -> Result<(), String> {
    write_verified(&openconnect::folder(dir), files)?;
    let helper = dir.join(HELPER);
    fs::write(&helper, me).map_err(|e| format!("Can't write {}: {e}", helper.display()))?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&helper, fs::Permissions::from_mode(0o755)).map_err(|e| e.to_string())?;
    }
    let cfg = dir.join(CONFIG);
    fs::write(&cfg, config.to_json()).map_err(|e| format!("Can't write {}: {e}", cfg.display()))
}

#[cfg(target_os = "macos")]
mod platform {
    use std::fs;
    use std::os::unix::fs::{FileTypeExt, PermissionsExt, chown};
    use std::path::Path;
    use std::process::Command;

    use super::{Install, clean_stages, fill, openconnect_files, remove_dir, this_program};
    use crate::config::Config;
    use crate::paths::{self, CONFIG, ENDPOINT, HELPER};

    const LABEL: &str = "org.hpchub.vpn";
    const PLIST: &str = "/Library/LaunchDaemons/org.hpchub.vpn.plist";

    fn need_root() -> Result<(), String> {
        if unsafe { libc::geteuid() } != 0 {
            return Err("this must run as root (the app asks for your password)".into());
        }
        Ok(())
    }

    fn launchctl(args: &[&str]) -> Result<(), String> {
        let out = Command::new("/bin/launchctl")
            .args(args)
            .output()
            .map_err(|e| format!("launchctl: {e}"))?;
        if out.status.success() {
            return Ok(());
        }
        let err = String::from_utf8_lossy(&out.stderr);
        Err(format!(
            "launchctl {} failed: {}",
            args[0],
            err.lines().next().unwrap_or("").trim()
        ))
    }

    fn xml(s: &str) -> String {
        s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
    }

    fn plist(helper: &str) -> String {
        format!(
            r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>{}</string><string>serve</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
"#,
            xml(helper)
        )
    }

    /// root:wheel everywhere; folders 0755, config.json 0600 (files keep the mode the copy gave them).
    fn lock_down(path: &Path) -> std::io::Result<()> {
        let meta = fs::symlink_metadata(path)?;
        chown(path, Some(0), Some(0))?;
        if meta.is_dir() {
            fs::set_permissions(path, fs::Permissions::from_mode(0o755))?;
            for entry in fs::read_dir(path)? {
                lock_down(&entry?.path())?;
            }
        } else if path.file_name().is_some_and(|n| n == CONFIG) {
            fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
        }
        Ok(())
    }

    pub fn clean() -> Result<(), String> {
        need_root()?;
        clean_stages()
    }

    pub fn install(a: Install) -> Result<(), String> {
        need_root()?;
        let _ = clean_stages(); // one that can't be removed doesn't stop the setup
        let config = Config::new(a.users, a.gateways, a.domains, a.pins)?;
        let files = openconnect_files(&a.from)?; // checked before anything changes
        let me = this_program()?;
        let _ = launchctl(&["bootout", &format!("system/{LABEL}")]); // the old one, if loaded

        let dir = &paths::dir()?;
        let shown = dir.display();
        remove_dir(dir).map_err(|e| format!("Can't remove the old {shown}: {e}"))?;
        fs::create_dir_all(dir).map_err(|e| format!("Can't create {shown}: {e}"))?;
        fs::set_permissions(dir, fs::Permissions::from_mode(0o700)).map_err(|e| e.to_string())?;
        fill(dir, &files, &me, &config)?;
        lock_down(dir).map_err(|e| format!("Can't set the owner of {shown}: {e}"))?;

        let tmp = format!("{PLIST}.tmp");
        let helper = dir.join(HELPER);
        fs::write(&tmp, plist(&helper.to_string_lossy())).map_err(|e| format!("Can't write {PLIST}: {e}"))?;
        chown(&tmp, Some(0), Some(0)).map_err(|e| e.to_string())?;
        fs::set_permissions(&tmp, fs::Permissions::from_mode(0o644)).map_err(|e| e.to_string())?;
        fs::rename(&tmp, PLIST).map_err(|e| format!("Can't write {PLIST}: {e}"))?;
        launchctl(&["bootstrap", "system", PLIST])
    }

    pub fn uninstall() -> Result<(), String> {
        need_root()?;
        let _ = clean_stages();
        let _ = launchctl(&["bootout", &format!("system/{LABEL}")]);
        match fs::remove_file(PLIST) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(format!("Can't remove {PLIST}: {e}")),
            _ => {}
        }
        let dir = paths::dir()?;
        remove_dir(&dir).map_err(|e| format!("Can't remove {}: {e}", dir.display()))?;
        if fs::symlink_metadata(ENDPOINT).is_ok_and(|m| m.file_type().is_socket()) {
            let _ = fs::remove_file(ENDPOINT);
        }
        Ok(())
    }

    #[cfg(test)]
    mod tests {
        #[test]
        fn plist_has_the_helper() {
            let p = super::plist("/Library/Application Support/HPC Hub VPN/hpc-hub-vpn-helper");
            assert!(p.contains("<string>/Library/Application Support/HPC Hub VPN/hpc-hub-vpn-helper</string>"));
            assert!(p.contains("<key>KeepAlive</key><true/>"));
        }
    }
}

#[cfg(windows)]
mod platform {
    use std::ffi::{OsStr, OsString};
    use std::fs;
    use std::path::Path;
    use std::process::Command;
    use std::thread::sleep;
    use std::time::{Duration, Instant};

    use windows_service::service::{
        ServiceAccess, ServiceAction, ServiceActionType, ServiceErrorControl, ServiceFailureActions,
        ServiceFailureResetPeriod, ServiceInfo, ServiceStartType, ServiceState, ServiceType,
    };
    use windows_service::service_manager::{ServiceManager, ServiceManagerAccess};
    use windows_sys::Win32::Foundation::{ERROR_SERVICE_DOES_NOT_EXIST, ERROR_SERVICE_MARKED_FOR_DELETE};

    use super::{Install, clean_stages, fill, openconnect_files, remove_dir, this_program};
    use crate::config::Config;
    use crate::paths::{self, HELPER};
    use crate::windows::{SERVICE, is_elevated, system_dir};

    fn need_admin() -> Result<(), String> {
        if !is_elevated() {
            return Err("this must run as administrator (the app asks Windows for permission)".into());
        }
        Ok(())
    }

    fn os_error(e: &windows_service::Error) -> Option<u32> {
        match e {
            windows_service::Error::Winapi(io) => io.raw_os_error().map(|c| c as u32),
            _ => None,
        }
    }

    /// Retry `f` for a while: files stay locked for a moment after the service and openconnect stop.
    fn retry<T>(what: &str, mut f: impl FnMut() -> std::io::Result<T>) -> Result<T, String> {
        let end = Instant::now() + Duration::from_secs(15);
        loop {
            match f() {
                Ok(v) => return Ok(v),
                Err(e) if Instant::now() >= end => return Err(format!("{what}: {e}")),
                Err(_) => sleep(Duration::from_millis(500)),
            }
        }
    }

    /// Stop and delete the old service, if there is one.
    fn remove_service(manager: &ServiceManager) -> Result<(), String> {
        let access = ServiceAccess::QUERY_STATUS | ServiceAccess::STOP | ServiceAccess::DELETE;
        let service = match manager.open_service(SERVICE, access) {
            Ok(s) => s,
            Err(e) if os_error(&e) == Some(ERROR_SERVICE_DOES_NOT_EXIST) => return Ok(()),
            Err(e) => return Err(format!("Can't open the old service: {e}")),
        };
        let _ = service.stop();
        let end = Instant::now() + Duration::from_secs(30);
        while Instant::now() < end {
            match service.query_status() {
                Ok(s) if s.current_state != ServiceState::Stopped => sleep(Duration::from_millis(300)),
                _ => break,
            }
        }
        match service.delete() {
            Err(e) if os_error(&e) != Some(ERROR_SERVICE_MARKED_FOR_DELETE) => {
                Err(format!("Can't delete the old service: {e}"))
            }
            _ => Ok(()),
        }
    }

    /// Admins and SYSTEM may change the folder, Users may only read and run it. Nothing inherited.
    fn lock_down(dir: &Path) -> Result<(), String> {
        let icacls = system_dir().join("icacls.exe"); // Windows' own, whatever the environment says
        let out = Command::new(icacls)
            .arg(dir)
            .args([
                "/inheritance:r",
                "/grant:r",
                "*S-1-5-18:(OI)(CI)F",
                "*S-1-5-32-544:(OI)(CI)F",
            ])
            .args(["*S-1-5-32-545:(OI)(CI)RX", "/Q"])
            .output()
            .map_err(|e| format!("icacls: {e}"))?;
        if !out.status.success() {
            let text = String::from_utf8_lossy(&out.stdout) + String::from_utf8_lossy(&out.stderr);
            return Err(format!(
                "icacls failed: {}",
                text.lines().find(|l| !l.trim().is_empty()).unwrap_or("")
            ));
        }
        Ok(())
    }

    fn create_service(manager: &ServiceManager, dir: &Path) -> Result<(), String> {
        let info = ServiceInfo {
            name: OsString::from(SERVICE),
            display_name: OsString::from("HPC Hub VPN"),
            service_type: ServiceType::OWN_PROCESS,
            start_type: ServiceStartType::AutoStart,
            error_control: ServiceErrorControl::Normal,
            executable_path: dir.join(HELPER),
            launch_arguments: vec![OsString::from("serve")],
            dependencies: vec![],
            account_name: None, // LocalSystem
            account_password: None,
        };
        let access = ServiceAccess::START | ServiceAccess::CHANGE_CONFIG | ServiceAccess::QUERY_STATUS;
        let end = Instant::now() + Duration::from_secs(15);
        let service = loop {
            match manager.create_service(&info, access) {
                Ok(s) => break s,
                // the old one goes once nothing holds it open any more
                Err(e) if os_error(&e) == Some(ERROR_SERVICE_MARKED_FOR_DELETE) && Instant::now() < end => {
                    sleep(Duration::from_millis(500))
                }
                Err(e) => return Err(format!("Can't create the service: {e}")),
            }
        };
        let _ = service
            .set_description("Runs the VPN tunnel for HPC Hub (openconnect), for the gateways it was set up for.");
        let restart = ServiceAction {
            action_type: ServiceActionType::Restart,
            delay: Duration::from_secs(5),
        };
        let _ = service.update_failure_actions(ServiceFailureActions {
            reset_period: ServiceFailureResetPeriod::After(Duration::from_secs(86400)),
            reboot_msg: None,
            command: None,
            actions: Some(vec![restart.clone(), restart.clone(), restart]),
        });
        service
            .start(&[] as &[&OsStr])
            .map_err(|e| format!("Can't start the service: {e}"))
    }

    pub fn clean() -> Result<(), String> {
        need_admin()?;
        clean_stages()
    }

    pub fn install(a: Install) -> Result<(), String> {
        need_admin()?;
        let _ = clean_stages(); // one that can't be removed doesn't stop the setup
        let config = Config::new(a.users, a.gateways, a.domains, a.pins)?;
        let files = openconnect_files(&a.from)?; // checked before anything changes
        let me = this_program()?;
        let access = ServiceManagerAccess::CONNECT | ServiceManagerAccess::CREATE_SERVICE;
        let manager = ServiceManager::local_computer(None::<&str>, access)
            .map_err(|e| format!("Can't open the service manager: {e}"))?;
        remove_service(&manager)?;

        let dir = &paths::dir()?;
        retry(&format!("Can't remove the old {}", dir.display()), || remove_dir(dir))?;
        fs::create_dir_all(dir).map_err(|e| format!("Can't create {}: {e}", dir.display()))?;
        lock_down(dir)?; // before the copy, so every file inherits it
        fill(dir, &files, &me, &config)?;
        create_service(&manager, dir)
    }

    pub fn uninstall() -> Result<(), String> {
        need_admin()?;
        let _ = clean_stages();
        let manager = ServiceManager::local_computer(None::<&str>, ServiceManagerAccess::CONNECT)
            .map_err(|e| format!("Can't open the service manager: {e}"))?;
        remove_service(&manager)?;
        let dir = paths::dir()?;
        retry(&format!("Can't remove {}", dir.display()), || remove_dir(&dir))
    }
}

#[cfg(not(any(target_os = "macos", windows)))]
mod platform {
    use super::Install;

    pub fn install(a: Install) -> Result<(), String> {
        let _ = (
            super::fill,
            super::openconnect_files,
            super::remove_dir,
            super::this_program,
        );
        crate::config::Config::new(a.users, a.gateways, a.domains, a.pins)?;
        Err("install is for Windows and macOS".into())
    }

    pub fn uninstall() -> Result<(), String> {
        Err("uninstall is for Windows and macOS".into())
    }

    pub fn clean() -> Result<(), String> {
        Err("clean is for Windows and macOS".into())
    }
}

pub use platform::{clean, install, uninstall};

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sha256;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    const PIN: &str = "pin-sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";

    #[test]
    fn parses_install() {
        let a = parse(&s(&[
            "--user",
            "4242",
            "--gateway",
            "vpn.example.edu",
            "--gateway",
            "b.example.org",
            "--from",
            "/r/vpn",
            "--domain",
            "example.edu",
            "--domain",
            "example.org",
            "--pin",
            &format!("vpn.example.edu={PIN}"),
        ]))
        .unwrap();
        assert_eq!(a.users, ["4242"]);
        assert_eq!(a.gateways, ["vpn.example.edu", "b.example.org"]);
        assert_eq!(a.from, PathBuf::from("/r/vpn"));
        assert_eq!(a.domains, ["example.edu", "example.org"]);
        assert_eq!(a.pins, [("vpn.example.edu".to_string(), PIN.to_string())]);
        assert!(parse(&s(&["--user", "4242", "--from", "/r"])).is_err());
        assert!(parse(&s(&["--gateway", "g", "--from", "/r"])).is_err());
        assert!(parse(&s(&["--user", "4242", "--gateway", "g"])).is_err());
        assert!(
            parse(&s(&["--user", "4242", "--gateway", "g", "--from", "/r", "--pin", PIN])).is_err(),
            "host=pin"
        );
    }

    struct Temp(PathBuf);

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    const PROG: &str = crate::openconnect::PROGRAM;

    /// <tmp>/from/openconnect/{openconnect[.exe], lib/libx.dylib, extra.dll}
    fn bundle(tag: &str) -> (Temp, PathBuf, PathBuf) {
        let base = std::env::temp_dir().join(format!("hpchub-copy-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let (from, to) = (base.join("from/openconnect"), base.join("to/openconnect"));
        fs::create_dir_all(from.join("lib")).unwrap();
        fs::write(from.join(PROG), "bin").unwrap();
        fs::write(from.join("lib/libx.dylib"), "lib").unwrap();
        fs::write(from.join("extra.dll"), "not listed").unwrap();
        (Temp(base), from, to)
    }

    fn list() -> Vec<(&'static str, String, bool)> {
        vec![
            (PROG, sha256::hex(b"bin"), true),
            ("lib/libx.dylib", sha256::hex(b"lib"), false),
        ]
    }

    fn as_refs<'a>(l: &'a [(&'static str, String, bool)]) -> Vec<(&'static str, &'a str, bool)> {
        l.iter().map(|(p, h, x)| (*p, h.as_str(), *x)).collect()
    }

    /// Install copies from the app's folder, which its user can change, into the admin-only one: only the
    /// files the helper was built with (their SHA-256 is built into it, build.rs), checked as read, and the bytes
    /// checked are the bytes written.
    #[test]
    fn copies_only_the_listed_files_when_their_hashes_match() {
        let (_t, from, to) = bundle("ok");
        let l = list();
        let files = read_verified(&from, &as_refs(&l)).unwrap();
        write_verified(&to, &files).unwrap();
        assert_eq!(fs::read_to_string(to.join(PROG)).unwrap(), "bin");
        assert_eq!(fs::read_to_string(to.join("lib/libx.dylib")).unwrap(), "lib");
        assert!(
            !to.join("extra.dll").exists(),
            "a file the build didn't list is never copied"
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(to.join(PROG)).unwrap().permissions().mode() & 0o777, 0o755);
            assert_eq!(
                fs::metadata(to.join("lib/libx.dylib")).unwrap().permissions().mode() & 0o777,
                0o644
            );
        }
    }

    #[test]
    fn a_changed_file_is_refused_before_anything_is_copied() {
        let (_t, from, to) = bundle("changed");
        fs::write(from.join("lib/libx.dylib"), "changed").unwrap();
        let l = list();
        let err = read_verified(&from, &as_refs(&l)).err().expect("refused");
        assert!(err.contains("libx.dylib"), "{err}");
        assert!(!to.exists());
    }

    #[test]
    fn a_missing_file_a_path_out_of_the_folder_or_no_list_is_refused() {
        let (t, from, _to) = bundle("odd");
        let (bin, lib) = (sha256::hex(b"bin"), sha256::hex(b"lib"));
        fs::write(t.0.join("from/outside"), "bin").unwrap(); // what each path below would reach: right hash
        #[cfg(unix)]
        fs::write(from.join("lib\\libx.dylib"), "lib").unwrap(); // a name on Unix; on Windows, lib/libx.dylib
        let outside = t.0.join("from/outside").to_string_lossy().into_owned();
        assert!(
            read_verified(&from, &[]).is_err(),
            "a helper built without the list installs nothing"
        );
        let prog = format!("lib/../{PROG}");
        let here = format!("./{PROG}");
        for (path, h) in [
            ("missing", &bin),
            ("../outside", &bin),
            (prog.as_str(), &bin),
            (outside.as_str(), &bin),
            (here.as_str(), &bin),
            ("lib//libx.dylib", &lib),
            ("lib/", &lib),
            ("", &bin),
            ("lib\\libx.dylib", &lib),
        ] {
            let with_program = [(PROG, bin.as_str(), true), (path, h.as_str(), false)];
            assert!(read_verified(&from, &with_program).is_err(), "{path}");
        }
        let l = list();
        let no_program = [as_refs(&l)[1]];
        assert!(
            read_verified(&from, &no_program).is_err(),
            "the list must have openconnect itself"
        );
        assert!(
            read_verified(&from, &as_refs(&l)).is_ok(),
            "the same files with plain paths"
        );
    }

    #[test]
    fn a_file_over_the_limit_is_refused_even_with_its_hash() {
        let (_t, from, _to) = bundle("big");
        let l = list();
        assert!(read_at_most(&from, &as_refs(&l), 3).is_ok(), "3 bytes each");
        assert!(read_at_most(&from, &as_refs(&l), 2).is_err());
    }

    /// A pipe in a file's place would hold install, as root, until something wrote to it.
    #[cfg(unix)]
    #[test]
    fn a_pipe_in_a_files_place_is_refused_at_once() {
        use std::os::unix::ffi::OsStrExt;
        let (_t, from, _to) = bundle("pipe");
        let lib = from.join("lib/libx.dylib");
        fs::remove_file(&lib).unwrap();
        let name = std::ffi::CString::new(lib.as_os_str().as_bytes()).unwrap();
        assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let l = list();
            let _ = tx.send(read_verified(&from, &as_refs(&l)).err());
        });
        let err = rx
            .recv_timeout(std::time::Duration::from_secs(10))
            .expect("it waited on the pipe")
            .expect("refused");
        assert!(err.contains("libx.dylib") && err.contains("it is not a file"), "{err}");
    }

    #[test]
    fn fill_writes_openconnect_the_helper_and_the_config() {
        let (t, from, _to) = bundle("fill");
        let l = list();
        let files = read_verified(&from, &as_refs(&l)).unwrap();
        let dir = t.0.join("install");
        let config = Config {
            version: 1,
            users: vec!["4242".into()],
            gateways: vec!["vpn.example.edu".into()],
            ..Config::default()
        };
        fill(&dir, &files, b"helper", &config).unwrap();
        assert_eq!(fs::read_to_string(dir.join("openconnect").join(PROG)).unwrap(), "bin");
        assert_eq!(fs::read(dir.join(HELPER)).unwrap(), b"helper");
        assert_eq!(fs::read_to_string(dir.join(CONFIG)).unwrap(), config.to_json());
    }

    /// Tests build the helper without HPCHUB_VPN_BUNDLE: its list is empty, so it verifies and installs nothing.
    #[test]
    fn a_helper_built_without_the_list_verifies_and_installs_nothing() {
        if !std::hint::black_box(bundle::FILES).is_empty() {
            return; // built with a list (HPCHUB_VPN_BUNDLE set): build.yml checks that one with `verify`
        }
        let (t, _from, _to) = bundle("nolist");
        let from = t.0.join("from");
        let err = verify(&s(&["--from", &from.to_string_lossy()])).unwrap_err();
        assert!(err.contains("built without the list"), "{err}");
        assert!(openconnect_files(&from).is_err());
        assert!(verify(&[]).is_err(), "--from is needed");
    }

    #[cfg(not(any(target_os = "macos", windows)))]
    #[test]
    fn install_is_only_for_windows_and_macos() {
        let a = parse(&s(&["--user", "4242", "--gateway", "vpn.example.edu", "--from", "/r"])).unwrap();
        assert!(install(a).unwrap_err().contains("Windows and macOS"));
    }
}
