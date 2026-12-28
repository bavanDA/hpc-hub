//! Who opened a connection to one of the forwarder's 127.0.0.1 ports. Anything on this computer can reach
//! 127.0.0.1, other people's programs on a shared computer too, so each accepted connection's owner is looked up
//! before anything is forwarded (one lookup answers for all that wait then: stack.rs), and a connection that isn't
//! yours is closed at once. The same check as HPC Hub's own 127.0.0.1 listeners (hpc_hub/core/loopback.py):
//!
//! - Linux: the connecting socket's owner, from /proc/net/tcp and /proc/net/tcp6 (the kernel lists every TCP
//!   socket of this network namespace with its owner's user id).
//! - macOS: lsof, which shows a user who isn't root only that user's own sockets, so another user's connection
//!   isn't found and is refused.
//! - Windows: GetExtendedTcpTable gives the connecting process, and its token's user (a SID) is compared with
//!   this process's.
//!
//! A connection whose owner can't be found is refused everywhere.

#[cfg(any(unix, test))]
use std::collections::HashMap;
use std::fmt;
use std::net::{IpAddr, SocketAddr, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};

/// Who a socket belongs to: a user id, or on Windows a SID ("S-1-5-21-...").
#[cfg(unix)]
pub type Who = u32;
#[cfg(windows)]
pub type Who = String;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refused {
    AnotherUser,
    NotFound,
}

impl fmt::Display for Refused {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(match self {
            Refused::AnotherUser => "another user's program",
            Refused::NotFound => "a program whose owner couldn't be found",
        })
    }
}

/// The connection's owner is you: anyone else is refused, and so is an owner that wasn't found.
pub fn decide<T: PartialEq>(owner: Option<T>, me: Option<T>) -> Result<(), Refused> {
    match (owner, me) {
        (Some(o), Some(m)) if o == m => Ok(()),
        (Some(_), Some(_)) => Err(Refused::AnotherUser),
        _ => Err(Refused::NotFound),
    }
}

static SAID: [AtomicBool; 2] = [AtomicBool::new(false), AtomicBool::new(false)];

/// A connection: its peer, and the listener's end.
pub type Ends = (SocketAddr, SocketAddr);

/// Which of these accepted connections come from a program of yours, with one lookup for all of them. Anyone else's
/// is refused (said once in the log for each reason); the caller closes it.
pub fn from_you(streams: &[TcpStream]) -> Vec<bool> {
    // None: it closed already, nothing to forward
    let ends: Vec<Option<Ends>> = streams
        .iter()
        .map(|s| Some((s.peer_addr().ok()?, s.local_addr().ok()?)))
        .collect();
    let open: Vec<Ends> = ends.iter().flatten().copied().collect();
    let mut found = owners(&open).into_iter();
    let me = me();
    ends.iter()
        .map(|e| e.is_some_and(|(_, local)| yours(found.next().flatten(), me.as_ref(), local.port())))
        .collect()
}

fn yours(owner: Option<Who>, me: Option<&Who>, port: u16) -> bool {
    match decide(owner.as_ref(), me) {
        Ok(()) => true,
        Err(why) => {
            if !SAID[why as usize].swap(true, Ordering::Relaxed) {
                eprintln!(
                    "hpc-hub-vpn-tunnel: port {port}: closed a connection from {why} (only your programs may use it)"
                );
            }
            false
        }
    }
}

/// An IPv4 address written as IPv6 (::ffff:a.b.c.d) as the IPv4 one, so both spellings compare equal.
fn plain(a: SocketAddr) -> SocketAddr {
    match a.ip() {
        IpAddr::V6(v6) => match v6.to_ipv4_mapped() {
            Some(v4) => SocketAddr::new(IpAddr::V4(v4), a.port()),
            None => a,
        },
        IpAddr::V4(_) => a,
    }
}

/// Who runs this forwarder, in owner()'s terms.
#[cfg(unix)]
pub fn me() -> Option<Who> {
    // SAFETY: getuid takes nothing and can't fail.
    Some(unsafe { libc::getuid() })
}

// --- Linux: /proc/net/tcp ---------------------------------------------------------------------------------------

/// For each connection, who owns the socket at its peer's end; None when it isn't found.
#[cfg(all(unix, not(target_os = "macos")))]
pub fn owners(ends: &[Ends]) -> Vec<Option<Who>> {
    let tables = ["/proc/net/tcp", "/proc/net/tcp6"].map(|t| std::fs::read_to_string(t).unwrap_or_default());
    uids_in_tables(&tables, ends)
}

/// "0100007F:1F90" (the kernel's hex, each 32-bit word in host order) as 127.0.0.1:8080.
#[cfg(any(all(unix, not(target_os = "macos")), test))]
fn proc_address(field: &str) -> Option<SocketAddr> {
    let (host, port) = field.split_once(':')?;
    if !matches!(host.len(), 8 | 32) || !host.is_ascii() {
        return None;
    }
    let mut bytes = Vec::with_capacity(16);
    for i in (0..host.len()).step_by(8) {
        bytes.extend(u32::from_str_radix(&host[i..i + 8], 16).ok()?.to_ne_bytes());
    }
    let ip = match <[u8; 4]>::try_from(bytes.as_slice()) {
        Ok(v4) => IpAddr::from(v4),
        Err(_) => IpAddr::from(<[u8; 16]>::try_from(bytes.as_slice()).ok()?),
    };
    Some(plain(SocketAddr::new(ip, u16::from_str_radix(port, 16).ok()?)))
}

/// The owners' user ids in /proc/net/tcp and tcp6 tables of the sockets whose own end is a connection's peer and whose
/// other end is its local one: established connections only, matched on both ends. None when there's no such row.
#[cfg(any(all(unix, not(target_os = "macos")), test))]
pub fn uids_in_tables<T: AsRef<str>>(tables: &[T], ends: &[Ends]) -> Vec<Option<u32>> {
    const ESTABLISHED: &str = "01";
    let mut found: HashMap<Ends, Option<u32>> = ends.iter().map(|&(p, l)| ((plain(p), plain(l)), None)).collect();
    for line in tables.iter().flat_map(|t| t.as_ref().lines().skip(1)) {
        let cols: Vec<&str> = line.split_whitespace().collect();
        if cols.len() < 8 || cols[3] != ESTABLISHED {
            continue;
        }
        // a line this reader doesn't know is passed over; the others are looked at
        let (Some(peer), Some(local)) = (proc_address(cols[1]), proc_address(cols[2])) else {
            continue;
        };
        if let Some(uid) = found.get_mut(&(peer, local)) {
            *uid = uid.or(cols[7].parse().ok());
        }
    }
    ends.iter().map(|&(p, l)| found[&(plain(p), plain(l))]).collect()
}

// --- macOS: lsof ------------------------------------------------------------------------------------------------

#[cfg(target_os = "macos")]
const LSOF: &str = "/usr/sbin/lsof";

/// How long lsof may take before the connections waiting for it are refused (as LSOF_TIMEOUT in loopback.py).
#[cfg(target_os = "macos")]
const LSOF_LIMIT: std::time::Duration = std::time::Duration::from_secs(2);

#[cfg(target_os = "macos")]
pub fn owners(ends: &[Ends]) -> Vec<Option<Who>> {
    if ends.is_empty() {
        return vec![];
    }
    let out = bounded(std::process::Command::new(LSOF).args(lsof_args(ends)), LSOF_LIMIT);
    uids_in_lsof(&out.unwrap_or_default(), ends)
}

/// An address as lsof writes it: 127.0.0.1:22, [::1]:22.
#[cfg(any(target_os = "macos", test))]
fn lsof_endpoint(a: SocketAddr) -> String {
    let a = plain(a);
    match a.ip() {
        IpAddr::V4(ip) => format!("{ip}:{}", a.port()),
        IpAddr::V6(ip) => format!("[{ip}]:{}", a.port()),
    }
}

/// lsof's arguments: the established TCP sockets at the peers' addresses, as user ids and names.
#[cfg(any(target_os = "macos", test))]
pub fn lsof_args(ends: &[Ends]) -> Vec<String> {
    let hosts: std::collections::BTreeSet<IpAddr> = ends.iter().map(|&(peer, _)| plain(peer).ip()).collect();
    let mut args = vec!["-nP".to_string(), "-a".into()];
    args.extend(hosts.iter().map(|h| match h {
        IpAddr::V4(ip) => format!("-iTCP@{ip}"),
        IpAddr::V6(ip) => format!("-iTCP@[{ip}]"),
    }));
    args.extend(["-sTCP:ESTABLISHED".into(), "-Fun".into()]);
    args
}

/// The user id lsof -Fun lists for each connection's socket peer->local; None when it isn't there.
#[cfg(any(target_os = "macos", test))]
pub fn uids_in_lsof(out: &str, ends: &[Ends]) -> Vec<Option<u32>> {
    let mut uid = None;
    let mut found: HashMap<&str, Option<u32>> = HashMap::new();
    for line in out.lines() {
        if let Some(u) = line.strip_prefix('u') {
            uid = u.parse().ok().filter(|_| u.bytes().all(|b| b.is_ascii_digit()));
        } else if let Some(name) = line.strip_prefix('n') {
            found.entry(name).or_insert(uid);
        }
    }
    ends.iter()
        .map(|&(peer, local)| {
            let name = format!("{}->{}", lsof_endpoint(peer), lsof_endpoint(local));
            found.get(name.as_str()).copied().flatten()
        })
        .collect()
}

/// A program's output, if it ends within limit; it is killed if it doesn't.
#[cfg(any(target_os = "macos", all(unix, test)))]
pub fn bounded(cmd: &mut std::process::Command, limit: std::time::Duration) -> Option<String> {
    use std::io::Read;
    use std::process::Stdio;
    let mut child = cmd
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let mut stdout = child.stdout.take()?;
    let (done, out) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut text = String::new();
        let _ = done.send(stdout.read_to_string(&mut text).map(|_| text));
    });
    let got = out.recv_timeout(limit).ok().and_then(Result::ok);
    if got.is_none() {
        let _ = child.kill();
    }
    let _ = child.wait();
    got
}

// --- Windows: GetExtendedTcpTable and the process's token -------------------------------------------------------

/// A port in a MIB_TCPROW: network order in the DWORD's first two bytes.
#[cfg(any(windows, test))]
pub fn row_port(dw: u32) -> u16 {
    let b = dw.to_ne_bytes();
    u16::from_be_bytes([b[0], b[1]])
}

/// An IPv4 address in a MIB_TCPROW: the address's bytes as they are in memory.
#[cfg(any(windows, test))]
pub fn row_v4(dw: u32) -> std::net::Ipv4Addr {
    dw.to_ne_bytes().into()
}

#[cfg(windows)]
pub use win::{me, owners};

#[cfg(windows)]
mod win {
    use std::collections::{HashMap, HashSet};
    use std::net::{IpAddr, SocketAddr};
    use std::ptr::null_mut;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, LocalFree, NO_ERROR};
    use windows_sys::Win32::NetworkManagement::IpHelper::{
        GetExtendedTcpTable, MIB_TCP6ROW_OWNER_PID, MIB_TCPROW_OWNER_PID, TCP_TABLE_OWNER_PID_CONNECTIONS,
    };
    use windows_sys::Win32::Security::Authorization::ConvertSidToStringSidW;
    use windows_sys::Win32::Security::{GetTokenInformation, TOKEN_QUERY, TOKEN_USER, TokenUser};
    use windows_sys::Win32::System::Threading::{
        GetCurrentProcess, OpenProcess, OpenProcessToken, PROCESS_QUERY_LIMITED_INFORMATION,
    };

    use super::{Ends, Who, plain, row_port, row_v4};

    const AF_INET: u32 = 2;
    const AF_INET6: u32 = 23;

    struct Handle(HANDLE);

    impl Drop for Handle {
        fn drop(&mut self) {
            // SAFETY: a handle this module opened and owns; closed once.
            unsafe { CloseHandle(self.0) };
        }
    }

    pub fn me() -> Option<Who> {
        static ME: std::sync::OnceLock<Option<Who>> = std::sync::OnceLock::new();
        // SAFETY: the current process's pseudo-handle needs no closing.
        ME.get_or_init(|| sid_of(unsafe { GetCurrentProcess() })).clone()
    }

    pub fn owners(ends: &[Ends]) -> Vec<Option<Who>> {
        let want: Vec<Ends> = ends.iter().map(|&(p, l)| (plain(p), plain(l))).collect();
        let mut pids = HashMap::new();
        for family in [AF_INET, AF_INET6] {
            if want.iter().any(|(peer, _)| peer.is_ipv6() == (family == AF_INET6)) {
                pids_of(family, &want, &mut pids);
            }
        }
        let mut users: HashMap<u32, Option<Who>> = HashMap::new(); // each process is asked once
        want.iter()
            .map(|e| {
                let pid = *pids.get(e)?;
                users.entry(pid).or_insert_with(|| user_of(pid)).clone()
            })
            .collect()
    }

    fn user_of(pid: u32) -> Option<Who> {
        // SAFETY: plain call; a null handle (another user's process usually can't be opened) is refused below.
        let process = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if process.is_null() {
            return None;
        }
        let process = Handle(process);
        sid_of(process.0)
    }

    /// Adds to pids the process id that owns the socket at each wanted connection's peer end, from one family's table
    /// (TCP_TABLE_OWNER_PID_CONNECTIONS).
    fn pids_of(family: u32, want: &[Ends], pids: &mut HashMap<Ends, u32>) {
        let want: HashSet<&Ends> = want.iter().collect();
        let mut keep = |ends: Ends, pid: u32| {
            if want.contains(&ends) {
                pids.entry(ends).or_insert(pid);
            }
        };
        let mut size = 0u32;
        // SAFETY: a null table asks only for the size, written to size.
        unsafe { GetExtendedTcpTable(null_mut(), &mut size, 0, family, TCP_TABLE_OWNER_PID_CONNECTIONS, 0) };
        let mut table = None;
        for _ in 0..3 {
            // the table may grow between two calls
            let mut buf = vec![0u64; (size as usize + 4096).div_ceil(8)]; // u64: aligned for the table
            size = (buf.len() * 8) as u32;
            // SAFETY: buf has size bytes and lives for the call.
            let got = unsafe {
                GetExtendedTcpTable(
                    buf.as_mut_ptr().cast(),
                    &mut size,
                    0,
                    family,
                    TCP_TABLE_OWNER_PID_CONNECTIONS,
                    0,
                )
            };
            if got == NO_ERROR {
                table = Some(buf);
                break;
            }
        }
        let Some(buf) = table else { return };
        let bytes = buf.len() * 8;
        let fits = |n: usize, row: usize| {
            n.checked_mul(row)
                .and_then(|b| b.checked_add(4))
                .is_some_and(|end| end <= bytes)
        };
        // SAFETY: the table starts with dwNumEntries, then that many rows (4-byte aligned after it), all inside buf
        // (checked with fits); plain integers.
        unsafe {
            let n = buf.as_ptr().cast::<u32>().read() as usize;
            let rows = buf.as_ptr().cast::<u8>().add(4);
            if family == AF_INET {
                let row = size_of::<MIB_TCPROW_OWNER_PID>();
                if !fits(n, row) {
                    return;
                }
                for i in 0..n {
                    let r = rows.add(i * row).cast::<MIB_TCPROW_OWNER_PID>().read_unaligned();
                    let ours = SocketAddr::new(IpAddr::V4(row_v4(r.dwLocalAddr)), row_port(r.dwLocalPort));
                    let theirs = SocketAddr::new(IpAddr::V4(row_v4(r.dwRemoteAddr)), row_port(r.dwRemotePort));
                    keep((ours, theirs), r.dwOwningPid);
                }
            } else {
                let row = size_of::<MIB_TCP6ROW_OWNER_PID>();
                if !fits(n, row) {
                    return;
                }
                for i in 0..n {
                    let r = rows.add(i * row).cast::<MIB_TCP6ROW_OWNER_PID>().read_unaligned();
                    let ours = SocketAddr::new(IpAddr::from(r.ucLocalAddr), row_port(r.dwLocalPort));
                    let theirs = SocketAddr::new(IpAddr::from(r.ucRemoteAddr), row_port(r.dwRemotePort));
                    keep((plain(ours), plain(theirs)), r.dwOwningPid);
                }
            }
        }
    }

    /// The user (a SID string) of the process's token; None when it can't be read.
    fn sid_of(process: HANDLE) -> Option<Who> {
        let mut token: HANDLE = null_mut();
        // SAFETY: process is open with query rights; token is written on success.
        if unsafe { OpenProcessToken(process, TOKEN_QUERY, &mut token) } == 0 {
            return None;
        }
        let token = Handle(token);
        let mut len = 0u32;
        // SAFETY: asks only for the size.
        unsafe { GetTokenInformation(token.0, TokenUser, null_mut(), 0, &mut len) };
        if len == 0 {
            return None;
        }
        let mut buf = vec![0u64; (len as usize).div_ceil(8)]; // u64: aligned for TOKEN_USER
        // SAFETY: buf has len bytes and lives for the call.
        if unsafe { GetTokenInformation(token.0, TokenUser, buf.as_mut_ptr().cast(), len, &mut len) } == 0 {
            return None;
        }
        // SAFETY: GetTokenInformation filled buf with a TOKEN_USER; its SID points inside buf.
        let user = unsafe { &*(buf.as_ptr() as *const TOKEN_USER) };
        let mut s: *mut u16 = null_mut();
        // SAFETY: a valid SID; s gets a string LocalFree frees.
        if unsafe { ConvertSidToStringSidW(user.User.Sid, &mut s) } == 0 {
            return None;
        }
        // SAFETY: s is a NUL-terminated wide string until LocalFree.
        let sid = unsafe {
            let n = (0..).take_while(|&i| *s.add(i) != 0).count();
            let sid = String::from_utf16_lossy(std::slice::from_raw_parts(s, n));
            LocalFree(s.cast());
            sid
        };
        Some(sid)
    }
}
