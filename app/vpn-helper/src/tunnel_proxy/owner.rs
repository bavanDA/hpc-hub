//! Who opened a connection to one of the forwarder's 127.0.0.1 ports. Anything on this computer can reach
//! 127.0.0.1, other people's programs on a shared computer too, so each accepted connection's owner is looked up
//! once, before anything is forwarded, and a connection that isn't yours is closed at once. The same check as
//! HPC Hub's own 127.0.0.1 listeners (hpc_hub/core/loopback.py):
//!
//! - Linux: the connecting socket's owner, from /proc/net/tcp and /proc/net/tcp6 (the kernel lists every TCP
//!   socket of this network namespace with its owner's user id).
//! - macOS: lsof, which shows a user who isn't root only that user's own sockets, so another user's connection
//!   isn't found and is refused.
//! - Windows: GetExtendedTcpTable gives the connecting process, and its token's user (a SID) is compared with
//!   this process's.
//!
//! A connection whose owner can't be found is refused everywhere.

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

/// The accepted connection comes from a program of yours. Anyone else's is refused (said once in the log for
/// each reason); the caller closes it.
pub fn from_you(stream: &TcpStream) -> bool {
    let (Ok(peer), Ok(local)) = (stream.peer_addr(), stream.local_addr()) else {
        return false; // it closed already: nothing to forward
    };
    match decide(owner(peer, local), me()) {
        Ok(()) => true,
        Err(why) => {
            if !SAID[why as usize].swap(true, Ordering::Relaxed) {
                eprintln!(
                    "hpc-hub-vpn-tunnel: port {}: closed a connection from {why} (only your programs may use it)",
                    local.port()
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

/// Who owns the socket at peer connected to local (the listener's end); None when it isn't found.
#[cfg(all(unix, not(target_os = "macos")))]
pub fn owner(peer: SocketAddr, local: SocketAddr) -> Option<Who> {
    ["/proc/net/tcp", "/proc/net/tcp6"]
        .iter()
        .filter_map(|table| std::fs::read_to_string(table).ok())
        .find_map(|text| uid_in_table(&text, peer, local))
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

/// The owner's user id in a /proc/net/tcp or tcp6 table of the socket whose own end is peer and whose other end is
/// local: established connections only, matched on both ends. None when there's no such row.
#[cfg(any(all(unix, not(target_os = "macos")), test))]
pub fn uid_in_table(table: &str, peer: SocketAddr, local: SocketAddr) -> Option<u32> {
    const ESTABLISHED: &str = "01";
    let want = (plain(peer), plain(local));
    table.lines().skip(1).find_map(|line| {
        let cols: Vec<&str> = line.split_whitespace().collect();
        if cols.len() < 8 || cols[3] != ESTABLISHED {
            return None;
        }
        // a line this reader doesn't know is passed over; the others are looked at
        if proc_address(cols[1])? == want.0 && proc_address(cols[2])? == want.1 {
            cols[7].parse().ok()
        } else {
            None
        }
    })
}

// --- macOS: lsof ------------------------------------------------------------------------------------------------

#[cfg(target_os = "macos")]
const LSOF: &str = "/usr/sbin/lsof";

/// How long lsof may take before the connection is refused.
#[cfg(target_os = "macos")]
const LSOF_LIMIT: std::time::Duration = std::time::Duration::from_secs(5);

#[cfg(target_os = "macos")]
pub fn owner(peer: SocketAddr, local: SocketAddr) -> Option<Who> {
    let out = bounded(std::process::Command::new(LSOF).args(lsof_args(peer)), LSOF_LIMIT)?;
    uid_in_lsof(&out, peer, local)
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

/// lsof's arguments: the established TCP sockets with peer at one end, as user ids and names.
#[cfg(any(target_os = "macos", test))]
pub fn lsof_args(peer: SocketAddr) -> Vec<String> {
    vec![
        "-nP".into(),
        "-a".into(),
        format!("-iTCP@{}", lsof_endpoint(peer)),
        "-sTCP:ESTABLISHED".into(),
        "-Fun".into(),
    ]
}

/// The user id lsof -Fun lists for the socket peer->local; None when it isn't there.
#[cfg(any(target_os = "macos", test))]
pub fn uid_in_lsof(out: &str, peer: SocketAddr, local: SocketAddr) -> Option<u32> {
    let want = format!("{}->{}", lsof_endpoint(peer), lsof_endpoint(local));
    let mut uid = None;
    for line in out.lines() {
        if let Some(u) = line.strip_prefix('u') {
            uid = u.parse().ok().filter(|_| u.bytes().all(|b| b.is_ascii_digit()));
        } else if line.strip_prefix('n') == Some(want.as_str()) {
            return uid;
        }
    }
    None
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
pub use win::{me, owner};

#[cfg(windows)]
mod win {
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

    use super::{Who, plain, row_port, row_v4};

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

    pub fn owner(peer: SocketAddr, local: SocketAddr) -> Option<Who> {
        let pid = pid_of(plain(peer), plain(local))?;
        // SAFETY: plain call; a null handle (another user's process usually can't be opened) is refused below.
        let process = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if process.is_null() {
            return None;
        }
        let process = Handle(process);
        sid_of(process.0)
    }

    /// The process id that owns the socket at peer, connected to local (TCP_TABLE_OWNER_PID_CONNECTIONS).
    fn pid_of(peer: SocketAddr, local: SocketAddr) -> Option<u32> {
        let family = if peer.is_ipv6() { AF_INET6 } else { AF_INET };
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
        let buf = table?;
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
                    return None;
                }
                (0..n).find_map(|i| {
                    let r = rows.add(i * row).cast::<MIB_TCPROW_OWNER_PID>().read_unaligned();
                    let ours = SocketAddr::new(IpAddr::V4(row_v4(r.dwLocalAddr)), row_port(r.dwLocalPort));
                    let theirs = SocketAddr::new(IpAddr::V4(row_v4(r.dwRemoteAddr)), row_port(r.dwRemotePort));
                    (ours == peer && theirs == local).then_some(r.dwOwningPid)
                })
            } else {
                let row = size_of::<MIB_TCP6ROW_OWNER_PID>();
                if !fits(n, row) {
                    return None;
                }
                (0..n).find_map(|i| {
                    let r = rows.add(i * row).cast::<MIB_TCP6ROW_OWNER_PID>().read_unaligned();
                    let ours = SocketAddr::new(IpAddr::from(r.ucLocalAddr), row_port(r.dwLocalPort));
                    let theirs = SocketAddr::new(IpAddr::from(r.ucRemoteAddr), row_port(r.dwRemotePort));
                    (plain(ours) == peer && plain(theirs) == local).then_some(r.dwOwningPid)
                })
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
