use super::stack::full_name;
use super::*;

fn args(line: &str) -> Vec<String> {
    line.split_whitespace().map(str::to_string).collect()
}

#[test]
fn forwards_like_ocproxy() {
    let a = parse_args(&args("-L 52011:login.example.edu:22 -k 30 --pid-file /tmp/x.pid")).unwrap();
    assert_eq!(
        a.forwards,
        vec![Forward {
            local: 52011,
            host: "login.example.edu".into(),
            port: 22
        }]
    );
    assert_eq!(a.keepalive, Some(30));
    assert_eq!(a.pid_file.as_deref(), Some("/tmp/x.pid"));
    assert_eq!(parse_forward("2222:10.0.0.5:22").unwrap().host, "10.0.0.5");
}

#[test]
fn refuses_what_it_cant_forward() {
    assert!(parse_args(&args("")).is_err());
    assert!(parse_args(&args("-L 22")).is_err());
    assert!(parse_args(&args("-L x:host:22")).is_err());
    assert!(parse_args(&args("-L 1:host;rm:22")).is_err());
    assert!(parse_args(&args("-L 1:host:22 --unknown 1")).is_err());
    assert!(parse_args(&args("-L")).is_err());
}

#[test]
fn settings_from_openconnects_environment() {
    let env = |k: &str| match k {
        "INTERNAL_IP4_ADDRESS" => Some("10.9.0.10".to_string()),
        "INTERNAL_IP4_MTU" => Some("1390".to_string()),
        "INTERNAL_IP4_DNS" => Some("10.9.0.53 10.9.0.54".to_string()),
        "CISCO_DEF_DOMAIN" => Some("example.edu other.edu".to_string()),
        _ => None,
    };
    let s = settings(env, Some(30)).unwrap();
    assert_eq!(s.address, Ipv4Addr::new(10, 9, 0, 10));
    assert_eq!(s.mtu, 1390);
    assert_eq!(s.dns.len(), 2);
    assert_eq!(s.domains, vec!["example.edu", "other.edu"]);
    assert!(settings(|_| None, None).is_err());
    let odd = |k: &str| match k {
        "INTERNAL_IP4_ADDRESS" => Some("10.9.0.10".to_string()),
        "INTERNAL_IP4_MTU" => Some("12".to_string()),
        _ => None,
    };
    assert_eq!(settings(odd, None).unwrap().mtu, 1300);
}

#[test]
fn short_names_get_the_vpns_domain() {
    let d = vec!["example.edu".to_string()];
    assert_eq!(full_name("login1", &d), "login1.example.edu");
    assert_eq!(full_name("login1.example.edu", &d), "login1.example.edu");
    assert_eq!(full_name("login1", &[]), "login1");
}

#[test]
fn established_timeout_outlasts_ssh_keepalive_and_clock_is_monotonic() {
    const { assert!(stack::ESTABLISHED_TIMEOUT >= 240) };
    let a = stack::now();
    std::thread::sleep(std::time::Duration::from_millis(5));
    let b = stack::now();
    assert!(b >= a);
    let src = include_str!("stack.rs");
    assert!(
        src.contains("QueryUnbiasedInterruptTime"),
        "Windows must pause tunnel timers during sleep"
    );
    assert!(src.contains("CLOCK_MONOTONIC") && src.contains("CLOCK_UPTIME_RAW"));
}

#[cfg(unix)]
#[path = "far_side.rs"]
mod far_side;

/// A listener on a port the system picked, and that port: bound at once, so no other connection of a test running
/// beside it can take the port between picking it and binding it.
#[cfg(unix)]
fn bound() -> (TcpListener, u16) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    (listener, port)
}

#[cfg(unix)]
#[test]
fn forwards_a_port_through_the_tunnel_by_name() {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::os::unix::net::UnixDatagram;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::Duration;

    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let far = {
        let stop = stop.clone();
        std::thread::spawn(move || far_side::run(&far_side::Datagram::new(theirs), stop))
    };
    let (listener, port) = bound();
    let forward = Forward {
        local: port,
        host: "login".into(),
        port: 22,
    };
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener], owner::from_you)));

    for round in 0..2 {
        let c = std::net::TcpStream::connect(("127.0.0.1", port)).unwrap();
        c.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
        let mut r = BufReader::new(c.try_clone().unwrap());
        let mut line = String::new();
        r.read_line(&mut line).unwrap();
        assert_eq!(line, "SSH-2.0-far-side\r\n", "round {round}");
        // a megabyte there and back, in order
        let data: Vec<u8> = (0..1_000_000u32).map(|i| (i % 251) as u8).collect();
        let writer = {
            let mut c = c.try_clone().unwrap();
            let data = data.clone();
            std::thread::spawn(move || c.write_all(&data).unwrap())
        };
        let mut back = vec![0; data.len()];
        r.read_exact(&mut back).unwrap();
        writer.join().unwrap();
        assert!(back == data, "round {round}: the bytes came back changed");
    }

    stop.store(true, Ordering::SeqCst);
    far.join().unwrap();
    // the tunnel goes: far_side's end is closed. On macOS that alone stops the stack (a waiting recv isn't woken
    // there; within a second it sees the socket is no longer connected); Linux's recv waits on until our end is
    // shut too
    if !cfg!(target_os = "macos") {
        ours.shutdown(std::net::Shutdown::Both).unwrap();
    }
    assert!(
        stack
            .recv_timeout(Duration::from_secs(10))
            .expect("the stack went on without the tunnel")
            .is_ok()
    );
}

/// macOS tells of openconnect's end closing only once, and a send can take that news before recv sees it: recv must
/// still end (it waited forever, 1 CI run in 3 on macOS, 2026-12-01)
#[cfg(target_os = "macos")]
#[test]
fn recv_ends_when_the_far_end_closes_even_after_a_send() {
    use std::os::unix::net::UnixDatagram;
    use std::time::Duration;

    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let link = link::Datagram::new(ours);
    drop(theirs);
    // the packet the stack would send then (a FIN, an ACK): it gets the ECONNRESET meant for recv
    let _ = link::Link::send(&link, &[0x45; 40]);
    let (done, ended) = std::sync::mpsc::channel();
    std::thread::spawn(move || done.send(link::Link::recv(&link, &mut [0; 2048]).is_err()));
    assert!(
        ended
            .recv_timeout(Duration::from_secs(5))
            .expect("recv went on without the tunnel")
    );
}

/// macOS gives a datagram socket 4 KB, about three packets: the tunnel asks for more, or a fast transfer through it
/// loses most of its packets (it did, 2026-11-24)
#[cfg(unix)]
#[test]
fn the_tunnel_socket_has_room_for_many_packets() {
    use std::os::fd::AsRawFd;
    use std::os::unix::net::UnixDatagram;

    let (ours, _theirs) = UnixDatagram::pair().unwrap();
    let fd = ours.as_raw_fd();
    let _link = link::Datagram::new(ours);
    for option in [libc::SO_SNDBUF, libc::SO_RCVBUF] {
        let mut room: libc::c_int = 0;
        let mut len = size_of::<libc::c_int>() as libc::socklen_t;
        // SAFETY: the socket _link owns, still open; room and len live for the call.
        let got = unsafe {
            libc::getsockopt(
                fd,
                libc::SOL_SOCKET,
                option,
                (&mut room as *mut libc::c_int).cast(),
                &mut len,
            )
        };
        assert_eq!(got, 0);
        assert!(room >= 200_000, "option {option}: {room} bytes");
    }
}

/// Gateways that push more than 4 DNS servers must not panic smoltcp's dns-max-server-count-4 limit.
#[cfg(unix)]
#[test]
fn more_than_four_dns_servers_does_not_panic() {
    use std::os::unix::net::UnixDatagram;
    use std::time::Duration;

    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let (listener, port) = bound();
    let forward = Forward {
        local: port,
        host: "10.9.0.1".into(),
        port: 22,
    };
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: (1..=6).map(|i| Ipv4Addr::new(10, 9, 0, 50 + i)).collect(),
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener], owner::from_you)));

    // Give the stack a moment to initialize DNS socket & enter the loop, then close the tunnel cleanly.
    std::thread::sleep(Duration::from_millis(50));
    drop(theirs);
    if !cfg!(target_os = "macos") {
        let _ = ours.shutdown(std::net::Shutdown::Both);
    }
    assert!(
        stack
            .recv_timeout(Duration::from_secs(5))
            .expect("stack panicked or hung")
            .is_ok()
    );
}

/// Closing local clients while DNS never answers must cancel their queries and allow clean shutdown.
#[cfg(unix)]
#[test]
fn closing_local_client_during_dns_resolution_cancels_cleanly() {
    use std::os::unix::net::UnixDatagram;
    use std::time::Duration;

    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let (listener, port) = bound();
    let forward = Forward {
        local: port,
        host: "never-answers.example.edu".into(),
        port: 22,
    };
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec![],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener], owner::from_you)));

    // Connect and immediately drop several clients while DNS is silent
    for _ in 0..8 {
        let c = std::net::TcpStream::connect(("127.0.0.1", port)).unwrap();
        drop(c);
    }
    std::thread::sleep(Duration::from_millis(50));
    drop(theirs);
    if !cfg!(target_os = "macos") {
        let _ = ours.shutdown(std::net::Shutdown::Both);
    }
    assert!(
        stack
            .recv_timeout(Duration::from_secs(5))
            .expect("stack hung after cancelled DNS")
            .is_ok()
    );
}

/// Two forwarded ports (e.g. cluster SSH + Yale key page) must work simultaneously on one tunnel.
#[cfg(unix)]
#[test]
fn forwards_multiple_ports_through_one_tunnel() {
    use std::io::{BufRead, BufReader};
    use std::os::unix::net::UnixDatagram;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::Duration;

    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let far = {
        let stop = stop.clone();
        std::thread::spawn(move || far_side::run(&far_side::Datagram::new(theirs), stop))
    };
    let (listener1, port1) = bound();
    let (listener2, port2) = bound();
    let forwards = vec![
        Forward {
            local: port1,
            host: "login".into(),
            port: 22,
        },
        Forward {
            local: port2,
            host: "login.example.edu".into(),
            port: 22,
        },
    ];
    let listeners = vec![listener1, listener2];
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, forwards, listeners, owner::from_you)));

    for port in [port1, port2] {
        let c = std::net::TcpStream::connect(("127.0.0.1", port)).unwrap();
        c.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
        let mut r = BufReader::new(c);
        let mut line = String::new();
        r.read_line(&mut line).unwrap();
        assert_eq!(line, "SSH-2.0-far-side\r\n");
    }

    stop.store(true, Ordering::SeqCst);
    far.join().unwrap();
    if !cfg!(target_os = "macos") {
        ours.shutdown(std::net::Shutdown::Both).unwrap();
    }
    assert!(
        stack
            .recv_timeout(Duration::from_secs(10))
            .expect("stack went on")
            .is_ok()
    );
}

// --- only your own programs may use the forwarded ports -----------------------------------------------------------

fn addr(s: &str) -> std::net::SocketAddr {
    s.parse().unwrap()
}

/// An address as /proc/net/tcp writes it: each 32-bit word in host order, in hex.
fn proc_hex(a: std::net::SocketAddr) -> String {
    let bytes = match a.ip() {
        std::net::IpAddr::V4(ip) => ip.octets().to_vec(),
        std::net::IpAddr::V6(ip) => ip.octets().to_vec(),
    };
    let words: String = bytes
        .chunks(4)
        .map(|w| format!("{:08X}", u32::from_ne_bytes(w.try_into().unwrap())))
        .collect();
    format!("{words}:{:04X}", a.port())
}

fn proc_row(n: usize, ours: &str, theirs: &str, state: &str, uid: u32) -> String {
    format!(
        "{n:4}: {} {} {state} 00000000:00000000 00:00000000 00000000 {uid:5} 0 {} 1 0000000000000000 20 4 30 10 -1",
        proc_hex(addr(ours)),
        proc_hex(addr(theirs)),
        40000 + n
    )
}

const PROC_HEADER: &str =
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode";

fn uid_in_table(table: &str, peer: std::net::SocketAddr, local: std::net::SocketAddr) -> Option<u32> {
    owner::uids_in_tables(&[table], &[(peer, local)])[0]
}

fn uid_in_lsof(out: &str, peer: std::net::SocketAddr, local: std::net::SocketAddr) -> Option<u32> {
    owner::uids_in_lsof(out, &[(peer, local)])[0]
}

#[test]
fn the_proc_table_gives_the_owner_of_the_connecting_end() {
    let (peer, local) = (addr("127.0.0.1:50000"), addr("127.0.0.1:52011"));
    let table = [
        PROC_HEADER.to_string(),
        proc_row(0, "127.0.0.1:52011", "0.0.0.0:0", "0A", 1000), // the listener
        proc_row(1, "127.0.0.1:50000", "127.0.0.1:52011", "06", 0), // an old connection on the same ports
        proc_row(2, "127.0.0.1:52011", "127.0.0.1:50000", "01", 1000), // the forwarder's end
        proc_row(3, "127.0.0.1:50000", "127.0.0.1:52011", "01", 1001), // the connecting end
    ]
    .join("\n");
    assert_eq!(uid_in_table(&table, peer, local), Some(1001));
    // both ends must match, and only established connections count
    assert_eq!(uid_in_table(&table, peer, addr("127.0.0.1:52012")), None);
    assert_eq!(uid_in_table(&table, addr("127.0.0.1:50001"), local), None);
    let old_only = [
        PROC_HEADER.to_string(),
        proc_row(0, "127.0.0.1:50000", "127.0.0.1:52011", "06", 0),
    ]
    .join("\n");
    assert_eq!(uid_in_table(&old_only, peer, local), None);
}

#[test]
fn the_proc_table_reads_ipv6_and_ipv4_written_as_ipv6() {
    let table = [
        PROC_HEADER.to_string(),
        proc_row(0, "[::1]:50000", "[::1]:52011", "01", 1002),
        proc_row(1, "[::ffff:127.0.0.1]:50001", "[::ffff:127.0.0.1]:52011", "01", 1003),
    ]
    .join("\n");
    assert_eq!(
        uid_in_table(&table, addr("[::1]:50000"), addr("[::1]:52011")),
        Some(1002)
    );
    assert_eq!(
        uid_in_table(&table, addr("127.0.0.1:50001"), addr("127.0.0.1:52011")),
        Some(1003)
    );
}

#[test]
fn the_proc_table_passes_over_lines_it_cannot_read() {
    let (peer, local) = (addr("127.0.0.1:50000"), addr("127.0.0.1:52011"));
    let table = [
        PROC_HEADER.to_string(),
        "garbage".into(),
        "   0: 0100007F 0100007F:1F90 01".into(),
        "   1: ZZ00007F:C350 0100007F:CB2B 01 0 0 0 0 1001 0 1".into(),
        proc_row(2, "127.0.0.1:50000", "127.0.0.1:52011", "01", 1004),
    ]
    .join("\n");
    assert_eq!(uid_in_table(&table, peer, local), Some(1004));
    assert_eq!(uid_in_table("", peer, local), None);
    assert_eq!(uid_in_table(PROC_HEADER, peer, local), None);
}

#[test]
fn lsof_is_asked_once_about_all_the_connecting_ends() {
    let v4 = |port: u16| (addr(&format!("127.0.0.1:{port}")), addr("127.0.0.1:52011"));
    let mapped = (addr("[::ffff:127.0.0.1]:50002"), addr("[::ffff:127.0.0.1]:52011"));
    let v6 = (addr("[::1]:50000"), addr("[::1]:52011"));
    assert_eq!(
        owner::lsof_args(&[v4(50000), v4(50001), mapped]),
        ["-nP", "-a", "-iTCP@127.0.0.1", "-sTCP:ESTABLISHED", "-Fun"]
    );
    assert_eq!(
        owner::lsof_args(&[v6, v4(50000)]),
        [
            "-nP",
            "-a",
            "-iTCP@127.0.0.1",
            "-iTCP@[::1]",
            "-sTCP:ESTABLISHED",
            "-Fun"
        ]
    );
}

#[test]
fn one_lookup_tells_each_connection_its_owner() {
    let local = addr("127.0.0.1:52011");
    let ends = [50000, 50001, 50002].map(|p| (addr(&format!("127.0.0.1:{p}")), local));
    let v4 = [
        PROC_HEADER.to_string(),
        proc_row(0, "127.0.0.1:50002", "127.0.0.1:52011", "01", 1002),
    ]
    .join("\n");
    let v6 = [
        PROC_HEADER.to_string(),
        proc_row(0, "[::ffff:127.0.0.1]:50000", "[::ffff:127.0.0.1]:52011", "01", 1000),
    ]
    .join("\n");
    assert_eq!(owner::uids_in_tables(&[v4, v6], &ends), [Some(1000), None, Some(1002)]);
    let out = "p1\nu502\nf5\nn127.0.0.1:50002->127.0.0.1:52011\nf6\nn127.0.0.1:50000->127.0.0.1:52011\n";
    assert_eq!(owner::uids_in_lsof(out, &ends), [Some(502), None, Some(502)]);
    assert!(owner::owners(&[]).is_empty());
}

#[test]
fn lsof_output_gives_the_owner_of_the_connecting_end() {
    let out = "p100\nu501\nf9\nn127.0.0.1:52011->127.0.0.1:50000\n\
               p200\nu502\nf5\nn127.0.0.1:50000->127.0.0.1:52011\n\
               p300\nu503\nf7\nn[::1]:50001->[::1]:52011\n";
    let local = addr("127.0.0.1:52011");
    assert_eq!(uid_in_lsof(out, addr("127.0.0.1:50000"), local), Some(502));
    assert_eq!(uid_in_lsof(out, addr("[::1]:50001"), addr("[::1]:52011")), Some(503));
    assert_eq!(uid_in_lsof(out, addr("127.0.0.1:50002"), local), None);
    assert_eq!(uid_in_lsof("", addr("127.0.0.1:50000"), local), None);
    // a user line that isn't a number belongs to no one
    let odd = "p200\nu+502\nf5\nn127.0.0.1:50000->127.0.0.1:52011\n";
    assert_eq!(uid_in_lsof(odd, addr("127.0.0.1:50000"), local), None);
}

#[cfg(unix)]
#[test]
fn a_lookup_program_that_hangs_is_stopped() {
    use std::process::Command;
    use std::time::{Duration, Instant};

    let started = Instant::now();
    let got = owner::bounded(Command::new("sh").args(["-c", "sleep 30"]), Duration::from_millis(300));
    assert_eq!(got, None);
    assert!(started.elapsed() < Duration::from_secs(10), "{:?}", started.elapsed());
    let said = owner::bounded(Command::new("sh").args(["-c", "echo u501"]), Duration::from_secs(10));
    assert_eq!(said.as_deref(), Some("u501\n"));
}

#[test]
fn only_a_connection_of_yours_is_let_through() {
    use owner::Refused;
    assert_eq!(owner::decide(Some(1000), Some(1000)), Ok(()));
    assert_eq!(owner::decide(Some(1001), Some(1000)), Err(Refused::AnotherUser));
    assert_eq!(owner::decide(None, Some(1000)), Err(Refused::NotFound));
    assert_eq!(owner::decide(Some(1000), None), Err(Refused::NotFound));
    assert_eq!(owner::decide::<u32>(None, None), Err(Refused::NotFound));
}

#[test]
fn windows_table_rows_are_read_in_network_order() {
    assert_eq!(owner::row_port(u32::from_ne_bytes([0xCB, 0x2B, 0, 0])), 52011);
    assert_eq!(owner::row_v4(u32::from_ne_bytes([127, 0, 0, 1])), Ipv4Addr::LOCALHOST);
}

#[test]
fn a_connection_from_this_program_is_yours() {
    for host in ["127.0.0.1", "::1"] {
        let Ok(listener) = TcpListener::bind((host, 0)) else {
            continue; // no IPv6 here
        };
        let client = std::net::TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (accepted, _) = listener.accept().unwrap();
        let (peer, local) = (accepted.peer_addr().unwrap(), accepted.local_addr().unwrap());
        assert_eq!(peer, client.local_addr().unwrap());
        let who = owner::owners(&[(peer, local)]).remove(0);
        assert!(who.is_some(), "{host}: no owner found");
        assert_eq!(who, owner::me(), "{host}");
        assert_eq!(owner::from_you(&[accepted]), [true], "{host}");
    }
}

/// A connection the owner check turns down is closed before it is forwarded: nothing from the cluster reaches it.
#[cfg(unix)]
#[test]
fn a_connection_that_is_not_yours_is_closed_at_once() {
    use std::io::Read;
    use std::os::unix::net::UnixDatagram;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::Duration;

    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let far = {
        let stop = stop.clone();
        std::thread::spawn(move || far_side::run(&far_side::Datagram::new(theirs), stop))
    };
    let (listener, port) = bound();
    let forward = Forward {
        local: port,
        host: "login".into(),
        port: 22,
    };
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    let nobody: stack::Allow = |streams| vec![false; streams.len()];
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener], nobody)));

    let mut c = std::net::TcpStream::connect(("127.0.0.1", port)).unwrap();
    c.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
    let mut got = Vec::new();
    let _ = c.read_to_end(&mut got); // ends with the close (or a reset)
    assert!(
        got.is_empty(),
        "the refused connection was forwarded: {:?}",
        String::from_utf8_lossy(&got)
    );

    stop.store(true, Ordering::SeqCst);
    far.join().unwrap();
    if !cfg!(target_os = "macos") {
        ours.shutdown(std::net::Shutdown::Both).unwrap();
    }
    assert!(
        stack
            .recv_timeout(Duration::from_secs(10))
            .expect("stack went on")
            .is_ok()
    );
}

/// Someone opens many connections and each lookup is slow (lsof): yours, the last one, still gets through at once,
/// and only yours.
#[cfg(unix)]
#[test]
fn a_crowd_of_connections_doesnt_hold_yours_up() {
    use std::io::{BufRead, BufReader};
    use std::os::unix::net::UnixDatagram;
    use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
    use std::time::{Duration, Instant};

    static YOURS: AtomicU16 = AtomicU16::new(0);
    let slow: stack::Allow = |streams| {
        std::thread::sleep(Duration::from_millis(300));
        let yours = YOURS.load(Ordering::SeqCst);
        streams
            .iter()
            .map(|s| s.peer_addr().is_ok_and(|p| p.port() == yours))
            .collect()
    };
    let (ours, theirs) = UnixDatagram::pair().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let far = {
        let stop = stop.clone();
        std::thread::spawn(move || far_side::run(&far_side::Datagram::new(theirs), stop))
    };
    let (listener, port) = bound();
    let forward = Forward {
        local: port,
        host: "login".into(),
        port: 22,
    };
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener], slow)));

    let crowd: Vec<_> = (0..30)
        .map(|_| std::net::TcpStream::connect(("127.0.0.1", port)).unwrap())
        .collect();
    let began = Instant::now();
    let c = std::net::TcpStream::connect(("127.0.0.1", port)).unwrap();
    YOURS.store(c.local_addr().unwrap().port(), Ordering::SeqCst);
    c.set_read_timeout(Some(Duration::from_secs(20))).unwrap();
    let mut line = String::new();
    BufReader::new(c).read_line(&mut line).unwrap();
    assert_eq!(line, "SSH-2.0-far-side\r\n");
    assert!(began.elapsed() < Duration::from_secs(5), "{:?}", began.elapsed()); // one by one: 30 x 0.3 s first
    drop(crowd);

    stop.store(true, Ordering::SeqCst);
    far.join().unwrap();
    if !cfg!(target_os = "macos") {
        ours.shutdown(std::net::Shutdown::Both).unwrap();
    }
    assert!(
        stack
            .recv_timeout(Duration::from_secs(10))
            .expect("stack went on")
            .is_ok()
    );
}

/// Connections past the limit wait in the system's queue, not in this program: each one here takes a file descriptor.
#[cfg(unix)]
#[test]
fn few_connections_wait_for_their_lookup_here() {
    use std::sync::Mutex;
    use std::time::Duration;

    static LOOKS: Mutex<Vec<usize>> = Mutex::new(Vec::new());
    let slow: stack::Allow = |streams| {
        LOOKS.lock().unwrap().push(streams.len());
        std::thread::sleep(Duration::from_millis(300));
        vec![false; streams.len()]
    };
    let (listener, port) = bound();
    let (events, _inbox) = std::sync::mpsc::channel();
    stack::take_connections(vec![listener], slow, events);
    let mut crowd: Vec<_> = (0..120)
        .map(|_| std::net::TcpStream::connect(("127.0.0.1", port)).unwrap())
        .collect();
    for c in &mut crowd {
        use std::io::Read;
        c.set_read_timeout(Some(Duration::from_secs(20))).unwrap();
        assert!(!matches!(c.read(&mut [0; 8]), Ok(n) if n > 0)); // each one is closed in the end
    }
    let looks = LOOKS.lock().unwrap();
    assert_eq!(looks.iter().sum::<usize>(), 120);
    assert!(looks.iter().all(|&n| n <= stack::WAITING), "{looks:?}");
}

#[test]
fn accept_that_fails_is_tried_again_after_a_pause_and_said_once() {
    use std::io::{Error, ErrorKind};
    use std::time::{Duration, Instant};

    let full = || Err(Error::other("Too many open files"));
    // that one left: the next one isn't held up
    let gone = || Err::<u8, _>(Error::from(ErrorKind::ConnectionAborted));
    let (mut taken, mut said) = (vec![], vec![]);
    let began = Instant::now();
    let steps = [full(), full(), full(), Ok(1), full(), Ok(2)];
    stack::accept_each(
        steps.into_iter(),
        |e| said.push(e.to_string()),
        |n| {
            taken.push(n);
            true
        },
    );
    assert_eq!((taken, said.len()), (vec![1, 2], 1));
    assert!(began.elapsed() >= stack::ACCEPT_PAUSE * 4, "{:?}", began.elapsed());

    let began = Instant::now();
    stack::accept_each((0..50).map(|_| gone()), |e| panic!("{e}"), |_| true);
    assert!(began.elapsed() < Duration::from_secs(1));
}
