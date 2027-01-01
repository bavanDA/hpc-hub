//! The Python backend as a child process: JSON-RPC lines go to its stdin, and every line it prints comes back to
//! the UI as an "rpc" event. Debug builds run `python3 -m hpc_hub.api` from the repository; release builds run
//! the frozen backend that ships next to the app (packaging/build_backend.py). See docs/design/tauri.md.

use std::io::{BufRead, BufReader, ErrorKind, Read, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager, State};

use crate::applog;

/// The backend now running. A Restart from the window (the banner after it stopped by itself) puts a new one here.
pub struct Backend {
    now: Mutex<Arc<Process>>,
    /// one restart at a time: a second click waits for the first
    restarting: Mutex<()>,
}

/// One backend process, and what its reading thread knows of it.
struct Process {
    stdin: Mutex<Option<ChildStdin>>,
    child: Mutex<Child>,
    /// stop() was called: the backend's end is expected, not a crash
    stopping: AtomicBool,
    /// it ended without being asked to: the page shows the banner with Restart (also after the page loads again)
    crashed: AtomicBool,
}

impl Backend {
    fn now(&self) -> Arc<Process> {
        applog::lock(&self.now, "the backend now running").clone()
    }
}

/// What the page hears when the backend's output ends ("rpc-closed"), and asks for when it starts (backend_stopped).
/// crashed: nobody asked it to stop, so the page offers Restart; false when the window quits or updates. log: the
/// folder with hpc-hub.log and window.log, to say where to look.
#[derive(Clone, Debug, serde::Serialize, PartialEq, Eq)]
pub struct Ended {
    pub crashed: bool,
    pub log: Option<String>,
}

fn ended(crashed: bool) -> Ended {
    Ended {
        crashed,
        log: applog::dir().map(|d| d.display().to_string()),
    }
}

/// One JSON-RPC message from the UI to the backend.
#[tauri::command]
pub fn rpc_send(webview: tauri::Webview, line: String, backend: State<Backend>) -> Result<(), String> {
    crate::ipc::app_window(&webview)?;
    let process = backend.now();
    let mut stdin = applog::lock(&process.stdin, "the backend's input");
    let stdin = stdin.as_mut().ok_or("The backend has stopped")?;
    writeln!(stdin, "{}", line.trim())
        .and_then(|_| stdin.flush())
        .map_err(|e| e.to_string())
}

/// Asked by the page when it starts: did the backend stop by itself? Then it shows the banner again (a page loaded
/// again after the window's crash would otherwise wait for a backend that is gone).
#[tauri::command]
pub fn backend_stopped(webview: tauri::Webview, backend: State<Backend>) -> Result<Option<Ended>, String> {
    crate::ipc::app_window(&webview)?;
    Ok(backend.now().crashed.load(Ordering::SeqCst).then(|| ended(true)))
}

/// The banner's Restart: a new backend in place of the one that stopped. The page loads again after it, so all it
/// shows comes from the new one. Off the main thread: stopping can take up to 4 s.
#[tauri::command]
pub async fn backend_restart(webview: tauri::Webview, app: AppHandle) -> Result<(), String> {
    crate::ipc::app_window(&webview)?;
    let restart = tauri::async_runtime::spawn_blocking(move || restart(&app));
    restart.await.map_err(|e| e.to_string())?.map_err(|e| e.to_string())
}

#[cfg(debug_assertions)]
fn command() -> std::io::Result<Command> {
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let python = std::env::var("HPC_HUB_PYTHON").unwrap_or_else(|_| {
        if cfg!(windows) {
            "python".into()
        } else {
            "python3".into()
        }
    });
    let mut cmd = Command::new(python);
    cmd.args(["-m", "hpc_hub.api"]).current_dir(root);
    Ok(cmd)
}

#[cfg(not(debug_assertions))]
fn command() -> std::io::Result<Command> {
    // Tauri installs bundle.externalBin next to the app's own executable, without the target triple
    let name = format!("hpc-hub-backend{}", std::env::consts::EXE_SUFFIX);
    Ok(Command::new(std::env::current_exe()?.with_file_name(name)))
}

fn override_backend(exe: Option<std::ffi::OsString>) -> Option<std::ffi::OsString> {
    exe.filter(|_| cfg!(debug_assertions))
}

pub fn start(app: &AppHandle) -> std::io::Result<Backend> {
    Ok(Backend {
        now: Mutex::new(spawn(app)?),
        restarting: Mutex::new(()),
    })
}

/// Stops the backend now running, if it still is (as asked: no banner), and starts a new one.
pub fn restart(app: &AppHandle) -> std::io::Result<()> {
    let Some(backend) = app.try_state::<Backend>() else {
        return Err(std::io::Error::other("the backend was never started"));
    };
    let _one = applog::lock(&backend.restarting, "the backend's restart");
    applog::note("the backend restarts, asked from the window");
    end(&backend.now());
    let new = spawn(app)?;
    *applog::lock(&backend.now, "the backend now running") = new;
    Ok(())
}

fn spawn(app: &AppHandle) -> std::io::Result<Arc<Process>> {
    // HPC_HUB_BACKEND: run a frozen backend from a debug build too. Never in a release build: anything that can
    // set your environment could otherwise have HPC Hub start its program with your logins.
    let mut cmd = match override_backend(std::env::var_os("HPC_HUB_BACKEND")) {
        Some(exe) => Command::new(exe),
        None => command()?,
    };
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW: no console flashing up next to the app
    }
    // a test build's backend keeps to the test build's folders, and an installed app's never does
    cmd.env("HPC_HUB_TEST_APP", if crate::testapp::TEST_APP { "1" } else { "" });
    // where openconnect and the VPN helper ship (hpc_hub/core/paths.py resources_dir)
    if let Ok(dir) = app.path().resource_dir() {
        cmd.env("HPC_HUB_RESOURCES", dir);
    }
    // quick fixes: where they're kept, and the one in use (quickfix.rs)
    if let Some(fix) = app.try_state::<Option<crate::quickfix::QuickFix>>() {
        for (key, value) in fix.inner().iter().flat_map(|f| f.backend_env()) {
            cmd.env(key, value);
        }
    }
    // the program's file name only: its folder has your user name in it
    let program = std::path::Path::new(cmd.get_program())
        .file_name()
        .map(|n| n.to_string_lossy().into_owned());
    let program = program.unwrap_or_default();
    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .map_err(|e| {
            applog::note(&format!("the backend ({program}) couldn't start: {e}"));
            e
        })?;
    let (Some(stdout), Some(stdin)) = (child.stdout.take(), child.stdin.take()) else {
        let _ = child.kill(); // quiet: it is useless without its pipes; the error below says why
        return Err(std::io::Error::other("the backend started without its pipes"));
    };
    applog::note(&format!("the backend ({program}) started, process {}", child.id()));
    let process = Arc::new(Process {
        stdin: Mutex::new(Some(stdin)),
        child: Mutex::new(child),
        stopping: AtomicBool::new(false),
        crashed: AtomicBool::new(false),
    });
    let this = process.clone();
    let handle = app.clone();
    std::thread::spawn(move || {
        let mut told = false;
        let crashed = read_until_end(stdout, &this.child, &this.stdin, &this.stopping, |line| {
            // an argv the backend made for a terminal: the window may start it (pty.rs); the page needn't see it
            if let Some(argv) = crate::pty::made_argv(&line) {
                if let Some(ptys) = handle.try_state::<crate::pty::Ptys>() {
                    ptys.allow(argv);
                }
                return;
            }
            if let Err(e) = handle.emit("rpc", line)
                && !std::mem::replace(&mut told, true)
            {
                applog::note(&format!("a message from the backend couldn't reach the page: {e}"));
            }
        });
        this.crashed.store(crashed, Ordering::SeqCst);
        // one that was restarted already: the page now talks to the new one, and must not hear the old one's end
        let current = handle
            .try_state::<Backend>()
            .map(|b| Arc::ptr_eq(&b.now(), &this))
            .unwrap_or(true);
        if current && let Err(e) = handle.emit("rpc-closed", ended(crashed)) {
            applog::note(&format!("the page couldn't be told the backend stopped: {e}"));
        }
    });
    Ok(process)
}

/// Each line the backend prints, without its line end, until its output ends. A byte that isn't UTF-8 is replaced:
/// it used to end the reading (lines() gives an error there), and the window then heard nothing more from a backend
/// that still ran (2026-12-06). Err only when reading itself failed.
fn pump(out: impl Read, mut line: impl FnMut(String)) -> std::io::Result<()> {
    let mut out = BufReader::new(out);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match out.read_until(b'\n', &mut buf) {
            Ok(0) => return Ok(()),
            Ok(_) => {
                if buf.last() == Some(&b'\n') {
                    buf.pop();
                    if buf.last() == Some(&b'\r') {
                        buf.pop();
                    }
                }
                line(String::from_utf8_lossy(&buf).into_owned());
            }
            Err(e) if e.kind() == ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
}

/// The backend's exit status once it has ended. Its output can close a moment before it is gone: waits up to most.
fn exit_status(child: &Mutex<Child>, most: Duration) -> String {
    let deadline = Instant::now() + most;
    loop {
        match applog::lock(child, "the backend process").try_wait() {
            Ok(Some(status)) => return status.to_string(),
            Ok(None) if Instant::now() < deadline => {}
            Ok(None) => return "still running, its output closed".into(),
            Err(e) => return format!("unknown ({e})"),
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

/// Hands each line of the backend's output to line, then says in window.log how the backend ended, with its exit
/// status: before 2026-12-06 a backend that died left no trace on the window's side. An end nobody asked for also
/// closes its input, so the page's next call hears "The backend has stopped" rather than a pipe error. True when it
/// ended without being asked to (a crash: the page shows the banner).
fn read_until_end(
    stdout: impl Read,
    child: &Mutex<Child>,
    stdin: &Mutex<Option<ChildStdin>>,
    stopping: &AtomicBool,
    line: impl FnMut(String),
) -> bool {
    let read = pump(stdout, line);
    let status = exit_status(child, Duration::from_secs(3));
    let why = read
        .err()
        .map(|e| format!("; reading its output failed: {e}"))
        .unwrap_or_default();
    if stopping.load(Ordering::SeqCst) {
        applog::note(&format!("the backend stopped as asked: {status}{why}"));
        false
    } else {
        applog::note(&format!("the backend stopped unexpectedly: {status}{why}"));
        applog::lock(stdin, "the backend's input").take();
        true
    }
}

/// The window is closing (or stops the backend for an update): a notification, no answer wanted.
pub const BYE: &str = "{\"jsonrpc\":\"2.0\",\"method\":\"app.bye\"}\n";

/// On exit: closing stdin lets the backend finish by itself (a frozen one then removes its unpacked files),
/// and it is killed if it takes too long.
pub fn stop(app: &AppHandle) {
    let Some(backend) = app.try_state::<Backend>() else {
        return;
    };
    end(&backend.now());
}

/// What a backend gets to stop by itself: more than it gives its running calls (server.py CLOSE_WAIT, 2 s), or it is
/// killed as it writes its log's last line and before its unpacked files are removed.
const STOP_WAIT: Duration = Duration::from_secs(4);

/// Stops one backend process as asked (its end is then no crash), killed after STOP_WAIT.
fn end(backend: &Process) {
    backend.stopping.store(true, Ordering::SeqCst);
    {
        let mut stdin = applog::lock(&backend.stdin, "the backend's input");
        // said first: the backend's log tells a window that closed from one that died (hpc_hub/core/applog.py)
        if let Some(s) = stdin.as_mut()
            && let Err(e) = s.write_all(BYE.as_bytes()).and_then(|_| s.flush())
        {
            applog::note(&format!("couldn't say bye to the backend (already gone?): {e}"));
        }
        stdin.take();
    }
    let mut child = applog::lock(&backend.child, "the backend process");
    let deadline = Instant::now() + STOP_WAIT;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return,
            Ok(None) if Instant::now() > deadline => {
                applog::note(&format!(
                    "the backend took over {} s to stop: killed",
                    STOP_WAIT.as_secs()
                ));
                if let Err(e) = child.kill() {
                    applog::note(&format!("the backend couldn't be killed: {e}"));
                }
                return;
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(50)),
            Err(e) => {
                applog::note(&format!("can't tell whether the backend stopped: {e}"));
                return;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hpc_hub_backend_is_for_debug_builds_only() {
        let exe = Some(std::ffi::OsString::from("/tmp/other-backend"));
        assert_eq!(override_backend(exe.clone()).is_some(), cfg!(debug_assertions));
        assert!(override_backend(None).is_none());
        let src = include_str!("backend.rs");
        assert!(src.contains("override_backend(std::env::var_os(\"HPC_HUB_BACKEND\"))"));
    }

    #[test]
    fn closing_says_bye_first_as_one_notification_line() {
        let msg: serde_json::Value = serde_json::from_str(BYE.trim_end()).unwrap();
        assert_eq!((msg["method"].as_str(), msg.get("id")), (Some("app.bye"), None));
        assert!(BYE.ends_with('\n') && BYE.matches('\n').count() == 1);
        let src = include_str!("backend.rs");
        let stop = &src[src.find("fn end(backend: &Process)").unwrap()..];
        assert!(stop.find("BYE.as_bytes()").unwrap() < stop.find("stdin.take()").unwrap());
    }

    /// 2026-12-06: a byte that isn't UTF-8 ended the reading for good (lines() then gives an error), and the window
    /// heard nothing more from a backend that still ran.
    #[test]
    fn a_line_that_isnt_utf8_doesnt_end_the_reading() {
        let out: &[u8] = b"{\"a\":1}\n\xff\xfe caf\xe9\r\n{\"b\":2}\nlast";
        let mut lines = vec![];
        pump(out, |l| lines.push(l)).unwrap();
        assert_eq!(lines.len(), 4, "{lines:?}");
        assert_eq!(
            (lines[0].as_str(), lines[2].as_str(), lines[3].as_str()),
            ("{\"a\":1}", "{\"b\":2}", "last")
        );
        assert!(lines[1].ends_with(" caf\u{fffd}"));
    }

    struct Broken;
    impl Read for Broken {
        fn read(&mut self, _: &mut [u8]) -> std::io::Result<usize> {
            Err(std::io::Error::other("the pipe broke in a test"))
        }
    }

    #[test]
    fn a_read_that_fails_is_an_error_not_a_quiet_end() {
        assert!(
            pump(Broken, |_| {})
                .unwrap_err()
                .to_string()
                .contains("pipe broke in a test")
        );
    }

    fn exits(code: u32) -> Child {
        let mut cmd = if cfg!(windows) {
            let mut c = Command::new("cmd");
            c.args(["/C", &format!("echo hello& exit {code}")]);
            c
        } else {
            let mut c = Command::new("sh");
            c.args(["-c", &format!("echo hello; exit {code}")]);
            c
        };
        cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap()
    }

    /// The line says this exit code after what: the log is shared by every test and each line starts with the time,
    /// so "44" alone also matched a line logged at 17:27:44 by another test (CI, 2026-12-07).
    fn says_code(line: &str, what: &str, code: &str) -> bool {
        line.split_once(what)
            .is_some_and(|(_, rest)| rest.split(|c: char| !c.is_ascii_digit()).any(|n| n == code))
    }

    #[test]
    fn the_exit_code_is_read_after_the_words_not_from_the_time() {
        let at = "2026-12-07T17:27:44 the backend stopped unexpectedly: exit status: 43";
        assert!(says_code(at, "the backend stopped unexpectedly: ", "43"));
        assert!(!says_code(at, "the backend stopped unexpectedly: ", "44"));
        assert!(says_code(
            "t the backend stopped as asked: exit code: 44",
            "the backend stopped as asked: ",
            "44"
        ));
    }

    #[test]
    fn a_backend_that_dies_leaves_its_exit_status_in_the_log() {
        let mut child = exits(43);
        let (out, input) = (child.stdout.take().unwrap(), child.stdin.take());
        let (child, stdin) = (Mutex::new(child), Mutex::new(input));
        let mut lines = vec![];
        assert!(
            read_until_end(out, &child, &stdin, &AtomicBool::new(false), |l| lines.push(l)),
            "a crash"
        );
        assert_eq!(lines, vec!["hello".to_string()]);
        let log = applog::read();
        let said = log
            .lines()
            .find(|l| says_code(l, "the backend stopped unexpectedly: ", "43"));
        assert!(said.is_some(), "{log}");
        assert!(
            stdin.lock().unwrap().is_none(),
            "the page's next call hears the backend has stopped"
        );
    }

    #[test]
    fn a_backend_stopped_on_purpose_is_logged_as_such() {
        let mut child = exits(44);
        let (out, input) = (child.stdout.take().unwrap(), child.stdin.take());
        let (child, stdin) = (Mutex::new(child), Mutex::new(input));
        assert!(
            !read_until_end(out, &child, &stdin, &AtomicBool::new(true), |_| {}),
            "no crash: no banner"
        );
        let log = applog::read();
        assert!(
            log.lines()
                .any(|l| says_code(l, "the backend stopped as asked: ", "44")),
            "{log}"
        );
        assert!(
            !log.lines()
                .any(|l| says_code(l, "the backend stopped unexpectedly: ", "44")),
            "{log}"
        );
    }

    /// A process that runs until its input closes, as the backend does.
    fn waits_for_input() -> Process {
        let mut cmd = if cfg!(windows) {
            let mut c = Command::new("cmd");
            c.args(["/C", "more"]);
            c
        } else {
            Command::new("cat")
        };
        let mut child = cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
        let stdin = child.stdin.take();
        Process {
            stdin: Mutex::new(stdin),
            child: Mutex::new(child),
            stopping: AtomicBool::new(false),
            crashed: AtomicBool::new(false),
        }
    }

    /// Quit, an update and Restart all stop the backend through end(): never a crash, so never the banner.
    #[test]
    fn a_backend_ended_on_purpose_is_no_crash() {
        let process = Arc::new(waits_for_input());
        let out = applog::lock(&process.child, "test").stdout.take().unwrap();
        let reading = process.clone();
        let reader =
            std::thread::spawn(move || read_until_end(out, &reading.child, &reading.stdin, &reading.stopping, |_| {}));
        end(&process);
        assert!(!reader.join().unwrap(), "a stop on purpose read as a crash");
        assert!(process.stopping.load(Ordering::SeqCst));
        assert!(applog::lock(&process.stdin, "test").is_none());
        assert!(
            applog::lock(&process.child, "test").try_wait().unwrap().is_some(),
            "still running"
        );
    }

    /// The page reads these two names (app/src/components/app/backendGone.ts).
    #[test]
    fn the_page_hears_whether_it_crashed_and_where_the_log_is() {
        let said = serde_json::to_value(ended(true)).unwrap();
        assert_eq!(said["crashed"], serde_json::Value::Bool(true));
        assert!(
            said["log"]
                .as_str()
                .is_some_and(|l| l.contains("hpc-hub-window-log-test")),
            "{said}"
        );
        assert_eq!(
            serde_json::to_value(ended(false)).unwrap()["crashed"],
            serde_json::Value::Bool(false)
        );
    }

    /// Restart ends the old backend as asked before it starts the new one, and the old one's end is not told to the
    /// page once the new one is in its place (the page, loaded again, would think the new one stopped).
    #[test]
    fn a_restart_ends_the_old_one_quietly_first() {
        let src = include_str!("backend.rs").replace("\r\n", "\n");
        let restart = &src[src.find("pub fn restart(").unwrap()..];
        let restart = &restart[..restart.find("\n}\n").unwrap()];
        let (end_at, spawn_at) = (
            restart.find("end(&backend.now())").unwrap(),
            restart.find("spawn(app)?").unwrap(),
        );
        assert!(end_at < spawn_at && spawn_at < restart.find("= new;").unwrap());
        assert!(restart.contains("applog::lock(&backend.restarting"));
        assert!(src.contains("if current && let Err(e) = handle.emit(\"rpc-closed\", ended(crashed))"));
        let lib = include_str!("lib.rs");
        assert!(lib.contains("backend::backend_stopped,") && lib.contains("backend::backend_restart,"));
    }

    #[test]
    fn a_poisoned_input_lock_doesnt_break_every_later_call() {
        let src = include_str!("backend.rs");
        let send = &src[src.find("pub fn rpc_send(").unwrap()..];
        assert!(send[..send.find("\n}\n").unwrap_or(send.len())].contains("applog::lock(&process.stdin"));
        assert!(!src.contains(&[".lock()", ".map_err("].concat()));
    }

    #[test]
    fn the_window_allows_no_plugins_base_or_form_posts() {
        let conf: serde_json::Value = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let csp = conf["app"]["security"]["csp"].as_str().unwrap();
        for rule in [
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            "default-src 'self'",
        ] {
            assert!(csp.split(';').any(|r| r.trim() == rule), "no {rule} in {csp}");
        }
    }
}
