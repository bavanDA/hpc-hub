//! Terminals: one real PTY per open terminal (ConPTY on Windows), running a local command, usually ssh riding
//! the cluster's ControlMaster (the argv comes from `terminals.command` in the Python backend). Output goes to
//! the UI as "pty-data" events {id, data} with data in base64 (a read can end inside a UTF-8 character), and
//! the end as "pty-exit" {id, code}.
//!
//! Only an argv the backend made can start: it tells the window each one on its own output ("pty-argv" events,
//! read by backend.rs, never passed to the page), and pty_open refuses any other. A page can't put together
//! `ssh -oProxyCommand=...` or run a file it named ssh. Output is sent in batches (BATCH, BATCH_BYTES), not one
//! event per read, so a command printing fast doesn't flood the window with events.

use std::collections::{HashMap, VecDeque};
use std::io::{ErrorKind, Read, Write};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use base64::Engine;
use base64::engine::general_purpose::STANDARD;
use portable_pty::{ChildKiller, CommandBuilder, MasterPty, PtySize, native_pty_system};
use serde::Serialize;
use tauri::{AppHandle, Emitter, State};

struct Pty {
    master: Box<dyn MasterPty + Send>,
    input: Sender<Vec<u8>>,
    killer: Box<dyn ChildKiller + Send + Sync>,
}

/// The open PTYs by id, and the argv the backend made lately (the only ones that may start).
#[derive(Default)]
pub struct Ptys {
    open: Arc<Mutex<HashMap<u32, Pty>>>,
    next: AtomicU32,
    made: Mutex<VecDeque<Vec<String>>>,
}

/// Output that comes soon after the last batch waits up to this long for more, so a command printing fast is
/// one event per BATCH (or per BATCH_BYTES), not one per read. Output after a quiet moment (an echoed key) goes
/// at once.
const BATCH: Duration = Duration::from_millis(10);
const BATCH_BYTES: usize = 64 * 1024;

/// Sends what comes on chunks in batches until the sender is gone; everything, in order.
pub fn batches(chunks: Receiver<Vec<u8>>, window: Duration, most: usize, mut send: impl FnMut(&[u8])) {
    let mut buf: Vec<u8> = Vec::new();
    let mut last: Option<Instant> = None;
    while let Ok(first) = chunks.recv() {
        buf.extend_from_slice(&first);
        while buf.len() < most {
            match chunks.try_recv() {
                Ok(more) => buf.extend_from_slice(&more),
                Err(_) => break,
            }
        }
        let mut gone = false;
        if let Some(deadline) = last.map(|t| t + window).filter(|d| *d > Instant::now()) {
            // soon after the last batch: wait out the window for more
            while buf.len() < most {
                let Some(left) = deadline.checked_duration_since(Instant::now()) else {
                    break;
                };
                match chunks.recv_timeout(left) {
                    Ok(more) => buf.extend_from_slice(&more),
                    Err(RecvTimeoutError::Timeout) => break,
                    Err(RecvTimeoutError::Disconnected) => {
                        gone = true;
                        break;
                    }
                }
            }
        }
        send(&buf);
        buf.clear();
        last = Some(Instant::now());
        if gone {
            return;
        }
    }
}

/// How many of the backend's argv are kept: a tab starts its own within a second, a log tab may open again later.
const MADE: usize = 64;

/// The argv in one line of the backend's output, when it is a "pty-argv" event (the backend made it).
pub fn made_argv(line: &str) -> Option<Vec<String>> {
    if !line.contains("\"pty-argv\"") {
        return None; // most lines: no JSON parse
    }
    let v: serde_json::Value = serde_json::from_str(line).ok()?;
    if v.get("method")?.as_str()? != "event" || v.get("id").is_some() {
        return None;
    }
    let params = v.get("params")?;
    if params.get("name")?.as_str()? != "pty-argv" {
        return None;
    }
    params
        .get("data")?
        .get("argv")?
        .as_array()?
        .iter()
        .map(|a| a.as_str().map(String::from))
        .collect()
}

fn size(cols: u16, rows: u16) -> PtySize {
    PtySize {
        rows: rows.max(1),
        cols: cols.max(1),
        pixel_width: 0,
        pixel_height: 0,
    }
}

impl Ptys {
    /// Start argv in a new PTY. on_data gets its output as it comes, then on_exit its exit code, once.
    pub fn open(
        &self,
        argv: &[String],
        cols: u16,
        rows: u16,
        mut on_data: impl FnMut(u32, &[u8]) + Send + 'static,
        on_exit: impl FnOnce(u32, u32) + Send + 'static,
    ) -> Result<u32, String> {
        let (program, args) = argv.split_first().ok_or("Nothing to run")?;
        let pair = native_pty_system()
            .openpty(size(cols, rows))
            .map_err(|e| e.to_string())?;
        let mut cmd = CommandBuilder::new(program);
        cmd.args(args);
        // this computer's libraries, not the AppImage's (ssh with the AppImage's OpenSSL refuses to start)
        if let Some(env) = crate::hostenv::host(&std::env::vars().collect::<Vec<_>>()) {
            cmd.env_clear();
            for (key, value) in env {
                cmd.env(key, value);
            }
        }
        cmd.env("TERM", "xterm-256color");
        cmd.env("COLORTERM", "truecolor");
        let mut child = pair.slave.spawn_command(cmd).map_err(|e| e.to_string())?;
        drop(pair.slave); // only the child holds it now, so its end reaches us as the end of the output
        let mut reader = pair.master.try_clone_reader().map_err(|e| e.to_string())?;
        let mut writer = pair.master.take_writer().map_err(|e| e.to_string())?;
        let id = self.next.fetch_add(1, Ordering::Relaxed) + 1;

        // Keys go through one thread per PTY: they stay in order, and a busy child never blocks the UI
        let (input, keys) = mpsc::channel::<Vec<u8>>();
        std::thread::spawn(move || {
            for chunk in keys {
                if let Err(e) = writer.write_all(&chunk).and_then(|_| writer.flush()) {
                    crate::applog::note(&format!("terminal {id}: typing stopped reaching it: {e}"));
                    break;
                }
            }
        });
        let killer = child.clone_killer();
        self.lock().insert(
            id,
            Pty {
                master: pair.master,
                input,
                killer,
            },
        );

        let (code_tx, code_rx) = mpsc::channel();
        let open = self.open.clone();
        std::thread::spawn(move || {
            let code = child.wait().map(|s| s.exit_code()).unwrap_or_else(|e| {
                crate::applog::note(&format!("terminal {id}: its end can't be read: {e}"));
                1
            });
            let _ = code_tx.send(code); // quiet: gone only if the output thread already ended, then nobody asks
            // ConPTY keeps the output open until the PTY itself is closed
            crate::applog::lock(&open, "the terminals").remove(&id);
        });
        let (chunk_tx, chunks) = mpsc::channel::<Vec<u8>>();
        std::thread::spawn(move || {
            let mut buf = [0u8; 16384];
            loop {
                match reader.read(&mut buf) {
                    Ok(0) => break,
                    Ok(n) => {
                        if chunk_tx.send(buf[..n].to_vec()).is_err() {
                            break;
                        }
                    }
                    Err(e) if e.kind() == ErrorKind::Interrupted => continue,
                    Err(e) => {
                        if !output_ended(&e) {
                            crate::applog::note(&format!("terminal {id}: its output can't be read: {e}"));
                        }
                        break;
                    }
                }
            }
        });
        std::thread::spawn(move || {
            batches(chunks, BATCH, BATCH_BYTES, |d| on_data(id, d));
            on_exit(id, code_rx.recv().unwrap_or(1)); // after the last output
        });
        Ok(id)
    }

    /// The backend made this argv: it may start.
    pub fn allow(&self, argv: Vec<String>) {
        let mut made = crate::applog::lock(&self.made, "the terminals' commands");
        made.retain(|a| a != &argv);
        made.push_back(argv);
        while made.len() > MADE {
            made.pop_front();
        }
    }

    /// Made by the backend, and ssh.
    pub fn may_start(&self, argv: &[String]) -> bool {
        ssh_only(argv)
            && crate::applog::lock(&self.made, "the terminals' commands")
                .iter()
                .any(|a| a == argv)
    }

    pub fn write(&self, id: u32, data: &[u8]) -> Result<(), String> {
        let open = self.lock();
        let pty = open.get(&id).ok_or("This terminal has ended")?;
        pty.input
            .send(data.to_vec())
            .map_err(|_| "This terminal has ended".to_string())
    }

    pub fn resize(&self, id: u32, cols: u16, rows: u16) -> Result<(), String> {
        match self.lock().get(&id) {
            Some(pty) => pty.master.resize(size(cols, rows)).map_err(|e| e.to_string()),
            None => Ok(()),
        }
    }

    /// Ends the command (for ssh into tmux: detaches, the session keeps running).
    pub fn close(&self, id: u32) -> Result<(), String> {
        if let Some(mut pty) = self.lock().remove(&id)
            && let Err(e) = pty.killer.kill()
        {
            crate::applog::note(&format!("terminal {id}: its command couldn't be ended: {e}"));
        }
        Ok(())
    }

    /// The open terminals, even after a panic in a thread that held them: one bad moment must not leave every
    /// terminal answering an error for the rest of the run (2026-12-06).
    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<u32, Pty>> {
        crate::applog::lock(&self.open, "the terminals")
    }
}

/// The end of a terminal's output, not a failure: Linux says EIO once the child side is gone, Windows a broken pipe.
fn output_ended(e: &std::io::Error) -> bool {
    e.kind() == ErrorKind::BrokenPipe || (cfg!(unix) && e.raw_os_error() == Some(5))
}

#[derive(Clone, Serialize)]
struct Data {
    id: u32,
    data: String,
}

#[derive(Clone, Serialize)]
struct Exit {
    id: u32,
    code: u32,
}

/// The UI may only start ssh: even a bug in the page can't run other programs on this computer.
fn ssh_only(argv: &[String]) -> bool {
    argv.first()
        .and_then(|p| std::path::Path::new(p).file_stem())
        .is_some_and(|name| name == "ssh")
}

#[tauri::command]
pub fn pty_open(
    webview: tauri::Webview,
    argv: Vec<String>,
    cols: u16,
    rows: u16,
    app: AppHandle,
    ptys: State<Ptys>,
) -> Result<u32, String> {
    crate::ipc::app_window(&webview)?;
    if !ptys.may_start(&argv) {
        return Err("Terminals only run the ssh command HPC Hub made for them".into());
    }
    let out = app.clone();
    let mut told = false;
    ptys.open(
        &argv,
        cols,
        rows,
        move |id, data| {
            if let Err(e) = out.emit(
                "pty-data",
                Data {
                    id,
                    data: STANDARD.encode(data),
                },
            ) && !std::mem::replace(&mut told, true)
            {
                crate::applog::note(&format!("terminal {id}: its output couldn't reach the page: {e}"));
            }
        },
        move |id, code| {
            if let Err(e) = app.emit("pty-exit", Exit { id, code }) {
                crate::applog::note(&format!("terminal {id}: the page couldn't be told it ended: {e}"));
            }
        },
    )
    // the program's name only: the rest of the command names you and your cluster
    .inspect_err(|e| {
        let program = argv
            .first()
            .and_then(|p| std::path::Path::new(p).file_name())
            .unwrap_or_default();
        crate::applog::note(&format!(
            "a terminal ({}) couldn't start: {e}",
            program.to_string_lossy()
        ))
    })
}

#[tauri::command]
pub fn pty_write(webview: tauri::Webview, id: u32, data: String, ptys: State<Ptys>) -> Result<(), String> {
    crate::ipc::app_window(&webview)?;
    ptys.write(id, data.as_bytes())
}

#[tauri::command]
pub fn pty_resize(webview: tauri::Webview, id: u32, cols: u16, rows: u16, ptys: State<Ptys>) -> Result<(), String> {
    crate::ipc::app_window(&webview)?;
    ptys.resize(id, cols, rows)
}

#[tauri::command]
pub fn pty_close(webview: tauri::Webview, id: u32, ptys: State<Ptys>) -> Result<(), String> {
    crate::ipc::app_window(&webview)?;
    ptys.close(id)
}

#[cfg(test)]
mod tests {

    #[test]
    fn only_ssh_may_start() {
        let v = |a: &[&str]| a.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        assert!(ssh_only(&v(&["ssh", "-t", "host"])) && ssh_only(&v(&["/usr/bin/ssh"])) && ssh_only(&v(&["ssh.exe"])));
        assert!(!ssh_only(&v(&["bash", "-c", "ssh"])) && !ssh_only(&v(&["sshd"])) && !ssh_only(&[]));
    }
    use super::*;
    use std::time::{Duration, Instant};

    fn run(ptys: &Ptys, argv: &[&str]) -> (u32, Arc<Mutex<Vec<u8>>>, mpsc::Receiver<u32>) {
        let out = Arc::new(Mutex::new(Vec::new()));
        let (seen, (done, ended)) = (out.clone(), mpsc::channel());
        let argv: Vec<String> = argv.iter().map(|s| s.to_string()).collect();
        let id = ptys
            .open(
                &argv,
                80,
                24,
                move |_, d| seen.lock().unwrap().extend_from_slice(d),
                move |_, code| done.send(code).unwrap(),
            )
            .unwrap();
        (id, out, ended)
    }

    fn text(out: &Arc<Mutex<Vec<u8>>>) -> String {
        String::from_utf8_lossy(&out.lock().unwrap()).into_owned()
    }

    #[test]
    fn runs_a_command_and_reads_its_output() {
        let ptys = Ptys::default();
        let argv: &[&str] = if cfg!(windows) {
            &["cmd", "/c", "echo hi"]
        } else {
            &["sh", "-c", "echo hi"]
        };
        let (id, out, ended) = run(&ptys, argv);
        // ConPTY first asks where the cursor is (ESC[6n) and holds the command's output until a terminal answers,
        // as xterm.js does in the window
        let start = Instant::now();
        let mut answered = false;
        let code = loop {
            match ended.recv_timeout(Duration::from_millis(20)) {
                Ok(code) => break code,
                Err(_) if start.elapsed() < Duration::from_secs(10) => {
                    if !answered && text(&out).contains("\x1b[6n") {
                        ptys.write(id, b"\x1b[1;1R").unwrap();
                        answered = true;
                    }
                }
                Err(e) => panic!("{e:?}; got {:?}", text(&out)),
            }
        };
        assert_eq!(code, 0);
        assert!(text(&out).contains("hi"), "got {:?}", text(&out));
    }

    #[cfg(unix)]
    #[test]
    fn types_resizes_and_closes() {
        let ptys = Ptys::default();
        let (id, out, ended) = run(&ptys, &["sh", "-c", "stty size; read line; stty size; cat"]);
        let wait_for = |want: &str| {
            let start = Instant::now();
            while !text(&out).contains(want) && start.elapsed() < Duration::from_secs(10) {
                std::thread::sleep(Duration::from_millis(20));
            }
            assert!(text(&out).contains(want), "no {want:?} in {:?}", text(&out));
        };
        wait_for("24 80");
        ptys.resize(id, 100, 30).unwrap();
        ptys.write(id, b"go\n").unwrap();
        wait_for("30 100");
        ptys.write(id, b"hello pty\n").unwrap();
        wait_for("hello pty");
        ptys.close(id).unwrap();
        ended.recv_timeout(Duration::from_secs(10)).unwrap();
        assert!(ptys.write(id, b"x").is_err());
        assert!(ptys.open(&[], 80, 24, |_, _| {}, |_, _| {}).is_err());
    }

    fn v(a: &[&str]) -> Vec<String> {
        a.iter().map(|x| x.to_string()).collect()
    }

    const MADE_LINE: &str = r#"{"jsonrpc":"2.0","method":"event","params":{"name":"pty-argv","data":{"argv":["ssh","-o","BatchMode=yes","-tt","-p","22","-l","jdoe","--","login.example.edu","tmux attach"]}}}"#;

    #[test]
    fn the_backends_pty_argv_event_is_read() {
        let argv = made_argv(MADE_LINE).unwrap();
        assert_eq!(argv[0], "ssh");
        assert_eq!(argv.last().unwrap(), "tmux attach");
        // not one: other events, replies that merely carry the words, broken lines
        assert!(made_argv(r#"{"jsonrpc":"2.0","method":"event","params":{"name":"log","data":"pty-argv"}}"#).is_none());
        assert!(
            made_argv(r#"{"jsonrpc":"2.0","id":7,"result":{"name":"pty-argv","argv":["ssh","-oProxyCommand=x"]}}"#)
                .is_none()
        );
        assert!(
            made_argv(
                r#"{"jsonrpc":"2.0","id":7,"method":"event","params":{"name":"pty-argv","data":{"argv":["ssh"]}}}"#
            )
            .is_none()
        );
        assert!(made_argv(r#"{"jsonrpc":"2.0","id":3,"result":"{\"pty-argv\"}"}"#).is_none());
        assert!(
            made_argv(r#"{"jsonrpc":"2.0","method":"event","params":{"name":"pty-argv","data":{"argv":["ssh",1]}}}"#)
                .is_none()
        );
        assert!(made_argv(r#"{"jsonrpc":"2.0","method":"event","params":{"name":"session","data":{}}}"#).is_none());
        assert!(made_argv("not json \"pty-argv\"").is_none());
    }

    #[test]
    fn only_an_argv_the_backend_made_may_start() {
        let ptys = Ptys::default();
        let made = made_argv(MADE_LINE).unwrap();
        assert!(!ptys.may_start(&made), "nothing made yet");
        ptys.allow(made.clone());
        assert!(ptys.may_start(&made));
        assert!(ptys.may_start(&made), "a log tab may open the same one again");
        let mut evil = made.clone();
        evil.insert(1, "-oProxyCommand=calc.exe".into());
        assert!(!ptys.may_start(&evil));
        assert!(!ptys.may_start(&v(&["ssh", "-oProxyCommand=sh -c id", "x"])));
        assert!(!ptys.may_start(&v(&["/tmp/ssh"])));
        ptys.allow(v(&["bash", "-c", "x"])); // even if the backend ever said so: ssh only
        assert!(!ptys.may_start(&v(&["bash", "-c", "x"])));
    }

    #[test]
    fn only_the_newest_argv_are_kept() {
        let ptys = Ptys::default();
        for n in 0..(MADE + 5) {
            ptys.allow(v(&["ssh", &format!("host{n}")]));
        }
        assert!(!ptys.may_start(&v(&["ssh", "host0"])));
        assert!(ptys.may_start(&v(&["ssh", &format!("host{}", MADE + 4)])));
        assert_eq!(ptys.made.lock().unwrap().len(), MADE);
    }

    #[test]
    fn pty_open_and_the_backend_reader_use_it() {
        let src = include_str!("pty.rs");
        let open = &src[src.find("pub fn pty_open(").unwrap()..];
        assert!(open[..open.find("ptys.open(").unwrap()].contains("ptys.may_start(&argv)"));
        let backend = include_str!("backend.rs");
        let reader = &backend[backend.find("read_until_end(stdout").unwrap()..];
        let made = reader.find("made_argv(&line)").unwrap();
        assert!(made < reader.find("handle.emit(\"rpc\"").unwrap() && reader[made..].contains("ptys.allow(argv)"));
    }

    /// 2026-12-06: a panic while the terminals were locked made every later write, resize and close fail
    /// ("PoisonError") for the rest of the run.
    #[test]
    fn a_panic_while_the_terminals_were_locked_doesnt_break_them_all() {
        let ptys = Ptys::default();
        std::thread::scope(|s| {
            let _ = s // quiet: it panics on purpose
                .spawn(|| {
                    let (_open, _made) = (ptys.open.lock().unwrap(), ptys.made.lock().unwrap());
                    panic!("on purpose, in a test");
                })
                .join();
        });
        assert!(ptys.open.is_poisoned() && ptys.made.is_poisoned());
        assert_eq!(ptys.write(42, b"x").unwrap_err(), "This terminal has ended");
        assert!(ptys.resize(42, 80, 24).is_ok() && ptys.close(42).is_ok());
        ptys.allow(v(&["ssh", "host"]));
        assert!(ptys.may_start(&v(&["ssh", "host"])));
    }

    #[test]
    fn the_end_of_a_terminals_output_is_not_logged_as_a_failure() {
        assert!(output_ended(&std::io::Error::from(ErrorKind::BrokenPipe)));
        assert_eq!(output_ended(&std::io::Error::from_raw_os_error(5)), cfg!(unix));
        assert!(!output_ended(&std::io::Error::other("something else")));
    }

    fn collect(
        window: Duration,
        most: usize,
        feed: impl FnOnce(Sender<Vec<u8>>) + Send + 'static,
    ) -> Vec<(Instant, Vec<u8>)> {
        let (tx, rx) = mpsc::channel();
        let feeder = std::thread::spawn(move || feed(tx));
        let mut got = Vec::new();
        batches(rx, window, most, |d| got.push((Instant::now(), d.to_vec())));
        feeder.join().unwrap();
        got
    }

    #[test]
    fn a_flood_of_output_is_a_few_batches_with_every_byte_in_order() {
        let got = collect(Duration::from_millis(50), 1 << 20, |tx| {
            for n in 0..2000u32 {
                tx.send(n.to_be_bytes().to_vec()).unwrap();
            }
        });
        assert!(got.len() <= 3, "{} events for 2000 reads", got.len());
        let all: Vec<u8> = got.iter().flat_map(|(_, d)| d.clone()).collect();
        assert_eq!(all, (0..2000u32).flat_map(|n| n.to_be_bytes()).collect::<Vec<_>>());
    }

    #[test]
    fn output_after_a_quiet_moment_goes_at_once() {
        // an echoed key: nobody waits for the batch window
        let start = Instant::now();
        let got = collect(Duration::from_secs(5), 1 << 20, |tx| {
            tx.send(b"a".to_vec()).unwrap();
            std::thread::sleep(Duration::from_millis(300));
        });
        assert_eq!(got.len(), 1);
        assert!(
            got[0].0 - start < Duration::from_millis(200),
            "took {:?}",
            got[0].0 - start
        );
    }

    #[test]
    fn a_batch_never_grows_past_its_size() {
        let got = collect(Duration::from_secs(5), 100, |tx| {
            for _ in 0..10 {
                tx.send(vec![7u8; 60]).unwrap();
            }
        });
        assert_eq!(got.iter().map(|(_, d)| d.len()).sum::<usize>(), 600);
        assert!(
            got.iter().all(|(_, d)| d.len() < 100 + 60),
            "{:?}",
            got.iter().map(|(_, d)| d.len()).collect::<Vec<_>>()
        );
        assert!(got.len() >= 4);
    }

    #[test]
    fn what_comes_soon_after_a_batch_waits_for_more() {
        let got = collect(Duration::from_millis(200), 1 << 20, |tx| {
            tx.send(b"1".to_vec()).unwrap();
            std::thread::sleep(Duration::from_millis(20));
            tx.send(b"2".to_vec()).unwrap();
            std::thread::sleep(Duration::from_millis(20));
            tx.send(b"3".to_vec()).unwrap();
        });
        assert_eq!(
            got.iter().map(|(_, d)| d.clone()).collect::<Vec<_>>(),
            vec![b"1".to_vec(), b"23".to_vec()]
        );
    }
}

/// Property tests (proptest, fixed seed): the backend's "pty-argv" event (hpc_hub/api/hub.py) gives back its argv,
/// whatever words it holds, and nothing else does; and batches sends "everything, in order".
#[cfg(test)]
mod props {
    use std::sync::mpsc;
    use std::time::Duration;

    use proptest::prelude::*;
    use proptest::test_runner::RngSeed;

    use super::{batches, made_argv};

    fn settings(seed: u64) -> ProptestConfig {
        ProptestConfig {
            cases: 512,
            rng_seed: RngSeed::Fixed(seed),
            failure_persistence: None,
            ..ProptestConfig::default()
        }
    }

    proptest! {
        #![proptest_config(settings(2401))]

        #[test]
        fn an_argv_event_gives_back_its_argv_and_nothing_else_does(
            argv in proptest::collection::vec(any::<String>(), 0..8), junk in any::<String>()
        ) {
            let event = |name: &str, id: Option<u32>| {
                let mut v = serde_json::json!({"jsonrpc": "2.0", "method": "event",
                    "params": {"name": name, "data": {"argv": &argv}}});
                if let Some(id) = id {
                    v["id"] = id.into();
                }
                v.to_string()
            };
            prop_assert_eq!(made_argv(&event("pty-argv", None)), Some(argv.clone()));
            prop_assert_eq!(made_argv(&event("pty-argv", Some(3))), None); // an answer, not an event
            prop_assert_eq!(made_argv(&event("terminal-output", None)), None);
            let _ = made_argv(&junk); // never panics
            let _ = made_argv(&format!("{{\"pty-argv\": {junk:?}}}"));
        }

        #[test]
        fn batches_send_everything_in_order(
            chunks in proptest::collection::vec(proptest::collection::vec(any::<u8>(), 0..300), 0..40),
            most in 1usize..2000
        ) {
            let (tx, rx) = mpsc::channel();
            for c in &chunks {
                tx.send(c.clone()).unwrap();
            }
            drop(tx);
            let mut sent: Vec<Vec<u8>> = Vec::new();
            batches(rx, Duration::from_millis(1), most, |b| sent.push(b.to_vec()));
            prop_assert_eq!(sent.concat(), chunks.concat());
            for b in &sent {
                prop_assert!(b.len() < most + 300, "{} bytes, most {}", b.len(), most); // one chunk past it at most
            }
        }
    }
}
