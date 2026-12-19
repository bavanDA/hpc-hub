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

#[cfg(unix)]
fn free_port() -> u16 {
    std::net::TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap()
        .port()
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
    let port = free_port();
    let forward = Forward {
        local: port,
        host: "login".into(),
        port: 22,
    };
    let listener = TcpListener::bind(("127.0.0.1", port)).unwrap();
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener])));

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
    let port = free_port();
    let forward = Forward {
        local: port,
        host: "10.9.0.1".into(),
        port: 22,
    };
    let listener = TcpListener::bind(("127.0.0.1", port)).unwrap();
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: (1..=6).map(|i| Ipv4Addr::new(10, 9, 0, 50 + i)).collect(),
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener])));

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
    let port = free_port();
    let forward = Forward {
        local: port,
        host: "never-answers.example.edu".into(),
        port: 22,
    };
    let listener = TcpListener::bind(("127.0.0.1", port)).unwrap();
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec![],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, vec![forward], vec![listener])));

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
    let port1 = free_port();
    let port2 = free_port();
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
    let listeners = vec![
        TcpListener::bind(("127.0.0.1", port1)).unwrap(),
        TcpListener::bind(("127.0.0.1", port2)).unwrap(),
    ];
    let s = Settings {
        address: Ipv4Addr::new(10, 9, 0, 10),
        mtu: 1300,
        dns: vec![Ipv4Addr::new(10, 9, 0, 53)],
        domains: vec!["example.edu".into()],
        keepalive: Some(30),
    };
    let link: Arc<dyn link::Link> = Arc::new(link::Datagram::new(ours.try_clone().unwrap()));
    let (stopped, stack) = std::sync::mpsc::channel();
    std::thread::spawn(move || stopped.send(stack::run(link, s, forwards, listeners)));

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
