//! Checks on what a caller sends (and on config.json). Small pure functions, so they are easy to test.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

/// Longest string a request may carry, in bytes.
pub const MAX_STR: usize = 8 * 1024;

/// The openconnect protocols the helper runs.
pub const PROTOCOLS: &[&str] = &["anyconnect", "gp", "nc", "pulse", "f5", "fortinet", "array"];

/// No newline, carriage return or NUL, and at most 8 KB.
pub fn check_str(name: &str, s: &str) -> Result<(), String> {
    if s.len() > MAX_STR {
        return Err(format!("{name} is too long"));
    }
    if s.contains(['\n', '\r', '\0']) {
        return Err(format!("{name} has a newline or NUL in it"));
    }
    Ok(())
}

/// A host name: letters, digits, dots and dashes, not starting with a dot or dash.
pub fn is_host(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 253
        && !s.starts_with(['.', '-'])
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-')
}

/// The gateway url: `https://host[:port][/path]` with host in `gateways` (any case). Returns the host, lowercase.
pub fn check_url(url: &str, gateways: &[String]) -> Result<String, String> {
    gateway_url(url, gateways).map(|(host, _)| host)
}

/// `check_url`, and the url rebuilt from its checked parts: `https://`, the host in lower case, `:port` as a number
/// when there is one, then the path as sent. openconnect takes the host up to the first `/` (and a trailing `:port`
/// of digits), so the host ends there here too: `?`, `#` or `@` before the path are not part of a host name, and the
/// url is refused. openconnect is given the rebuilt url, so it connects to exactly the host checked here.
pub fn gateway_url(url: &str, gateways: &[String]) -> Result<(String, String), String> {
    check_str("url", url)?;
    let rest = match url.get(..8) {
        Some(scheme) if scheme.eq_ignore_ascii_case("https://") => &url[8..],
        _ => return Err("The gateway url must start with https://".into()),
    };
    let end = rest.find('/').unwrap_or(rest.len());
    let (authority, tail) = rest.split_at(end);
    let (host, port) = match authority.split_once(':') {
        Some((h, p)) => (h, Some(p)),
        None => (authority, None),
    };
    let port = match port {
        None => None,
        Some(p) if !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()) => match p.parse::<u16>() {
            Ok(n @ 1..) => Some(n),
            _ => return Err("The gateway url has a bad port".into()),
        },
        Some(_) => return Err("The gateway url has a bad port".into()),
    };
    if !is_host(host) {
        return Err("The gateway url has no valid host".into());
    }
    if tail.bytes().any(|b| b <= b' ' || b == 0x7f || b == b'\\') {
        return Err("The gateway url has spaces or control characters".into());
    }
    let host = host.to_ascii_lowercase();
    if !gateways.iter().any(|g| g.eq_ignore_ascii_case(&host)) {
        return Err(format!("{host} is not a gateway this helper was set up for"));
    }
    let port = port.map(|p| format!(":{p}")).unwrap_or_default();
    let rebuilt = format!("https://{host}{port}{tail}");
    Ok((host, rebuilt))
}

/// A network in CIDR form, IPv4 or IPv6 ("10.0.0.0/8", "2001:db8::/32").
pub fn is_cidr(s: &str) -> bool {
    let Some((addr, len)) = s.split_once('/') else {
        return false;
    };
    if len.is_empty() || len.len() > 3 || !len.bytes().all(|b| b.is_ascii_digit()) {
        return false;
    }
    let Ok(len) = len.parse::<u8>() else { return false };
    match addr.parse::<IpAddr>() {
        Ok(IpAddr::V4(_)) => len <= 32,
        Ok(IpAddr::V6(_)) => len <= 128,
        Err(_) => false,
    }
}

/// A DNS domain for split DNS: two or more labels joined by dots, each 1 to 63 of `[A-Za-z0-9-]` not starting or
/// ending with `-`, at most 253 bytes in all. So no empty label (".", "..", "a..b", ".a", "a.") and no single label:
/// the wrapper writes /etc/resolver/<domain> (macOS) or an NRPT rule (Windows) for it, and "edu" would send every
/// .edu name on the computer to the VPN's DNS servers.
pub fn is_domain(s: &str) -> bool {
    s.len() <= 253
        && s.split('.').count() >= 2
        && s.split('.').all(|label| {
            (1..=63).contains(&label.len())
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
}

/// Is `domain` one of `suffixes`, or a name under one (any case)? `suffixes` are the ones recorded at install time
/// (config.json "domains").
pub fn domain_allowed(domain: &str, suffixes: &[String]) -> bool {
    let d = domain.to_ascii_lowercase();
    suffixes.iter().any(|s| {
        let s = s.to_ascii_lowercase();
        d == s || d.strip_suffix(&s).is_some_and(|head| head.ends_with('.'))
    })
}

/// A certificate pin as openconnect prints it: `pin-sha256:` and the base64 of 32 bytes (43 characters and `=`).
pub fn is_pin(s: &str) -> bool {
    s.strip_prefix("pin-sha256:").is_some_and(|b64| {
        b64.len() == 44
            && b64.ends_with('=')
            && b64
                .bytes()
                .take(43)
                .all(|b| b.is_ascii_alphanumeric() || b == b'+' || b == b'/')
    })
}

/// The IPv4 address an IPv6 one stands for: IPv4-mapped (::ffff:a.b.c.d), IPv4-compatible (::a.b.c.d, not :: or
/// ::1) and the NAT64 prefix (64:ff9b::a.b.c.d) all reach that IPv4 address.
fn embedded_v4(a: Ipv6Addr) -> Option<Ipv4Addr> {
    let s = a.segments();
    let tail = Ipv4Addr::from(((s[6] as u32) << 16) | s[7] as u32);
    let mapped = s[..6] == [0, 0, 0, 0, 0, 0xffff];
    let compat = s[..6] == [0; 6] && s[6] != 0;
    let nat64 = s[..6] == [0x64, 0xff9b, 0, 0, 0, 0];
    (mapped || compat || nat64).then_some(tail)
}

/// This computer (loopback, 0.0.0.0/8), link-local, broadcast or multicast: never a server out there.
fn is_local_or_group_v4(a: Ipv4Addr) -> bool {
    a.is_unspecified()
        || a.is_loopback()
        || a.is_link_local()
        || a.is_broadcast()
        || a.is_multicast()
        || a.octets()[0] == 0
}

/// An address a gateway can have: not this computer (loopback, 0.0.0.0/8, ::), not link-local, broadcast or
/// multicast, in any of its IPv6 spellings of an IPv4 address (embedded_v4).
fn is_gateway_address(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(a) => !is_local_or_group_v4(a),
        IpAddr::V6(a) => match embedded_v4(a) {
            Some(v4) => !is_local_or_group_v4(v4),
            None => !(a.is_unspecified() || a.is_loopback() || a.is_unicast_link_local() || a.is_multicast()),
        },
    }
}

/// A split route the tunnel may take (`is_cidr` first): a network out there. Not one that lies inside this
/// computer's own addresses (127.0.0.0/8, 0.0.0.0/8, ::1, ::), the multicast groups (224.0.0.0/4, ff00::/8) or the
/// broadcast address, in any IPv6 spelling of an IPv4 network (embedded_v4). A wider route that holds one of them
/// among the rest (0.0.0.0/1) is a part of the internet like any other.
pub fn is_split_route(cidr: &str) -> bool {
    let Some((addr, len)) = cidr.split_once('/') else {
        return false;
    };
    let (Ok(addr), Ok(len)) = (addr.parse::<IpAddr>(), len.parse::<u32>()) else {
        return false;
    };
    let inside_v4 = |a: Ipv4Addr, len: u32| {
        let first = a.octets()[0];
        (len >= 8 && (first == 127 || first == 0)) || (len >= 4 && first >> 4 == 0xe) || (len == 32 && a.is_broadcast())
    };
    match addr {
        IpAddr::V4(a) => !inside_v4(a, len),
        IpAddr::V6(a) => {
            if let Some(v4) = embedded_v4(a).filter(|_| len >= 96) {
                return !inside_v4(v4, len - 96);
            }
            let first = a.segments()[0];
            !((len == 128 && (a.is_loopback() || a.is_unspecified())) || (len >= 8 && first >> 8 == 0xff))
        }
    }
}

/// A tunnel's name (the app uses the cluster's id): 1 to 32 of `a-z 0-9 -`, starting with a letter or digit. It
/// goes into DNS rule names and file contents, so nothing else.
pub fn is_tunnel_name(s: &str) -> bool {
    (1..=32).contains(&s.len())
        && !s.starts_with('-')
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

pub fn is_protocol(s: &str) -> bool {
    PROTOCOLS.contains(&s)
}

/// `--resolve`: empty, or `host:ip` for the gateway's own host, with an address a gateway can have (never this
/// computer's). Which server it is doesn't rest on this: openconnect checks its certificate.
pub fn check_resolve(s: &str, host: &str) -> Result<(), String> {
    if s.is_empty() {
        return Ok(());
    }
    match s.split_once(':') {
        Some((h, ip)) if h.eq_ignore_ascii_case(host) => match ip.parse::<IpAddr>() {
            Ok(ip) if is_gateway_address(ip) => Ok(()),
            Ok(_) => Err(format!("{ip} can't be the gateway's address")),
            Err(_) => Err("resolve must be <gateway host>:<ip>".into()),
        },
        _ => Err("resolve must be <gateway host>:<ip>".into()),
    }
}

/// A route for all of IPv4 or IPv6 (prefix length 0). Split routes are parts of the internet; a full tunnel is asked
/// for by sending no routes, which leaves the gateway's own.
pub fn is_whole_internet(cidr: &str) -> bool {
    cidr.rsplit_once('/').is_some_and(|(_, len)| len.parse::<u8>() == Ok(0))
}

/// A macOS (or Linux) uid, as a string.
pub fn is_uid(s: &str) -> bool {
    !s.is_empty() && s.len() <= 10 && s.bytes().all(|b| b.is_ascii_digit())
}

/// A Windows SID in string form ("S-1-5-21-...").
pub fn is_sid(s: &str) -> bool {
    s.len() <= 200
        && s.strip_prefix("S-1-").is_some_and(|rest| {
            !rest.is_empty()
                && rest
                    .split('-')
                    .all(|part| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit()))
        })
}

/// Who may be in config `users` on this platform.
pub fn is_user_id(s: &str) -> bool {
    if cfg!(windows) { is_sid(s) } else { is_uid(s) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tunnel_names() {
        for good in ["wulver", "yale", "a", "my-cluster-2", &"x".repeat(32)] {
            assert!(is_tunnel_name(good), "{good}");
        }
        for bad in ["", "-x", "Wulver", "a b", "a/b", "a.b", "a'b", "é", &"x".repeat(33)] {
            assert!(!is_tunnel_name(bad), "{bad}");
        }
    }

    fn gws() -> Vec<String> {
        vec!["vpn.example.edu".into(), "access.example.org".into()]
    }

    #[test]
    fn strings() {
        assert!(check_str("x", "plain text").is_ok());
        assert!(check_str("x", "").is_ok());
        assert!(check_str("x", "a\nb").is_err());
        assert!(check_str("x", "a\rb").is_err());
        assert!(check_str("x", "a\0b").is_err());
        assert!(check_str("x", &"a".repeat(MAX_STR)).is_ok());
        assert!(check_str("x", &"a".repeat(MAX_STR + 1)).is_err());
    }

    #[test]
    fn url_allowlist() {
        assert_eq!(check_url("https://vpn.example.edu", &gws()).unwrap(), "vpn.example.edu");
        assert_eq!(
            check_url("https://VPN.Example.EDU/group", &gws()).unwrap(),
            "vpn.example.edu"
        );
        assert_eq!(
            check_url("HTTPS://access.example.org/", &gws()).unwrap(),
            "access.example.org"
        );
        assert_eq!(
            check_url("https://vpn.example.edu:443/x?y=1", &gws()).unwrap(),
            "vpn.example.edu"
        );
        assert!(check_url("https://evil.example.com", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu.evil.com", &gws()).is_err());
        assert!(check_url("https://evil.com@vpn.example.edu", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu@evil.com", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu.", &gws()).is_err());
        assert!(check_url("https://", &gws()).is_err());
    }

    #[test]
    fn url_https_only() {
        assert!(check_url("http://vpn.example.edu", &gws()).is_err());
        assert!(check_url("vpn.example.edu", &gws()).is_err());
        assert!(check_url("//vpn.example.edu", &gws()).is_err());
        assert!(check_url("ftp://vpn.example.edu", &gws()).is_err());
    }

    #[test]
    fn url_bad_parts() {
        assert!(check_url("https://vpn.example.edu:0", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu:99999", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu:", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu:+443", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu/a b", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu/a\\b", &gws()).is_err());
        assert!(check_url("https://vpn.example.edu/a\nb", &gws()).is_err());
        assert!(check_url("https://[::1]/", &gws()).is_err());
    }

    /// openconnect takes the host up to the first `/` (and a port of digits after it), so the helper reads the url the
    /// same way: `?`, `#` or `@` right after the host make it another host, not this gateway.
    #[test]
    fn url_host_ends_where_openconnects_does() {
        for bad in [
            "https://vpn.example.edu?x.other.example.com",
            "https://vpn.example.edu#x",
            "https://vpn.example.edu?x=1",
            "https://vpn.example.edu:443?x",
            "https://vpn.example.edu:443#x",
            "https://vpn.example.edu@other.example.com/",
        ] {
            assert!(check_url(bad, &gws()).is_err(), "{bad}");
        }
        assert_eq!(
            check_url("https://vpn.example.edu/?x=1#y", &gws()).unwrap(),
            "vpn.example.edu"
        );
    }

    /// What openconnect is given is the url rebuilt from the checked parts: the host in lower case, the port as a
    /// number, then the path as sent.
    #[test]
    fn the_url_openconnect_gets_is_rebuilt_from_its_checked_parts() {
        for (url, want) in [
            ("https://vpn.example.edu", "https://vpn.example.edu"),
            ("HTTPS://VPN.Example.EDU/group", "https://vpn.example.edu/group"),
            (
                "https://vpn.example.edu:0443/x?y=1",
                "https://vpn.example.edu:443/x?y=1",
            ),
            ("https://vpn.example.edu:8443", "https://vpn.example.edu:8443"),
            (
                "https://vpn.example.edu/@other.example.com",
                "https://vpn.example.edu/@other.example.com",
            ),
        ] {
            assert_eq!(
                gateway_url(url, &gws()),
                Ok(("vpn.example.edu".to_string(), want.to_string())),
                "{url}"
            );
        }
        assert!(gateway_url("https://vpn.example.edu?x", &gws()).is_err());
    }

    /// A split route is a network out there: never this computer's own (127.0.0.0/8, ::1, 0.0.0.0/8, ::), a
    /// multicast group (224.0.0.0/4, ff00::/8) or the broadcast address, in any spelling. A route that only holds
    /// such a range among others (0.0.0.0/1) is a part of the internet like any other.
    #[test]
    fn routes_to_this_computer_or_to_groups_are_refused() {
        for bad in [
            "127.0.0.0/8",
            "127.0.0.1/32",
            "127.1.0.0/16",
            "224.0.0.0/4",
            "239.1.2.0/24",
            "224.0.0.0/8",
            "0.0.0.0/8",
            "0.1.2.0/24",
            "255.255.255.255/32",
            "::1/128",
            "::/128",
            "ff00::/8",
            "ff02::/16",
            "::ffff:127.0.0.0/104",
            "::ffff:224.0.0.0/100",
            "::127.0.0.1/128",
            "64:ff9b::7f00:0/104",
        ] {
            assert!(is_cidr(bad), "{bad}");
            assert!(!is_split_route(bad), "{bad}");
        }
        for good in [
            "10.0.0.0/8",
            "128.235.0.0/16",
            "0.0.0.0/1",
            "128.0.0.0/1",
            "192.0.2.7/32",
            "2001:db8::/32",
            "::/1",
            "8000::/1",
            "224.0.0.0/3",
            "::ffff:10.0.0.0/104",
            "64:ff9b::/96",
        ] {
            assert!(is_split_route(good), "{good}");
        }
    }

    #[test]
    fn cidrs() {
        for ok in [
            "10.0.0.0/8",
            "128.235.0.0/16",
            "0.0.0.0/0",
            "1.2.3.4/32",
            "2001:db8::/32",
            "::/0",
            "::1/128",
        ] {
            assert!(is_cidr(ok), "{ok}");
        }
        for bad in [
            "10.0.0.0",
            "10.0.0.0/33",
            "10.0.0/8",
            "10.0.0.0/",
            "/8",
            "10.0.0.0/+8",
            "10.0.0.0/-1",
            "2001:db8::/129",
            "host/8",
            "10.0.0.0/8 ",
            " 10.0.0.0/8",
            "10.0.0.0/0008",
            "",
        ] {
            assert!(!is_cidr(bad), "{bad}");
        }
    }

    #[test]
    fn domains() {
        assert!(is_domain("njit.edu"));
        assert!(is_domain("cs.example-uni.org"));
        assert!(is_domain("A1.b2"));
        assert!(!is_domain(""));
        assert!(!is_domain("~njit.edu"));
        assert!(!is_domain("a b"));
        assert!(!is_domain("a;b"));
        assert!(!is_domain("a_b"));
        assert!(!is_domain("$(x)"));
    }

    /// "." and ".." (and any empty label) are not DNS domains, and neither is a single label: the helper writes
    /// /etc/resolver/<domain> (macOS) or an NRPT rule (Windows) for each one, so "edu" would send every .edu name
    /// on the computer to the VPN's DNS servers.
    #[test]
    fn domains_have_two_labels_or_more_and_none_empty() {
        for bad in [
            ".",
            "..",
            "...",
            "a..b",
            ".njit.edu",
            "njit.edu.",
            "edu",
            "localhost",
            "-a.edu",
            "a-.edu",
            "a.-b",
            &format!("{}.edu", "a".repeat(64)),
            &format!("{}edu", "a.".repeat(126)),
        ] {
            assert!(!is_domain(bad), "{bad}");
        }
        for good in [
            "njit.edu",
            "cs.example-uni.org",
            "A1.b2",
            "x.y",
            &format!("{}.edu", "a".repeat(63)),
        ] {
            assert!(is_domain(good), "{good}");
        }
    }

    /// The gateway's address (`--resolve`) is a server out there, never this computer, a broadcast or a
    /// multicast address.
    #[test]
    fn resolve_is_never_this_computer_or_a_group_address() {
        for ip in [
            "127.0.0.1",
            "127.1.2.3",
            "0.0.0.0",
            "255.255.255.255",
            "224.0.0.1",
            "169.254.1.1",
            "::1",
            "::",
            "ff02::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "::127.0.0.1",
            "64:ff9b::7f00:1",
            "64:ff9b::a9fe:a9fe",
            "0.1.2.3",
            "0.0.0.1",
        ] {
            assert!(
                check_resolve(&format!("vpn.example.edu:{ip}"), "vpn.example.edu").is_err(),
                "{ip}"
            );
        }
        for ip in [
            "192.0.2.7",
            "10.1.2.3",
            "2001:db8::7",
            "128.235.1.1",
            "64:ff9b::c000:207",
            "::ffff:192.0.2.7",
        ] {
            assert!(
                check_resolve(&format!("vpn.example.edu:{ip}"), "vpn.example.edu").is_ok(),
                "{ip}"
            );
        }
    }

    #[test]
    fn pins() {
        let b64 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";
        assert!(is_pin(&format!("pin-sha256:{b64}")));
        assert!(is_pin("pin-sha256:q+/9Zt0vY1x2abcDEFghijklMNOpqrsTUVwxyz01234="));
        for bad in [
            "",
            "pin-sha256:",
            "pin-sha256:abc=",
            "sha256:AAAA",
            &format!("PIN-SHA256:{b64}"),
            &format!("pin-sha256:{b64}x"),
            "pin-sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA==",
            "pin-sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA-=",
        ] {
            assert!(!is_pin(bad), "{bad}");
        }
    }

    #[test]
    fn domain_suffixes() {
        let suffixes = vec!["example.edu".to_string(), "Other.ORG".to_string()];
        for ok in [
            "example.edu",
            "EXAMPLE.edu",
            "cs.example.edu",
            "a.b.example.edu",
            "other.org",
            "x.other.org",
        ] {
            assert!(domain_allowed(ok, &suffixes), "{ok}");
        }
        for bad in [
            "edu",
            "notexample.edu",
            "example.edu.example.com",
            "example.org",
            "org",
            "",
        ] {
            assert!(!domain_allowed(bad, &suffixes), "{bad}");
        }
        assert!(!domain_allowed("example.edu", &[]));
    }

    #[test]
    fn protocols() {
        for p in PROTOCOLS {
            assert!(is_protocol(p));
        }
        assert!(!is_protocol("AnyConnect"));
        assert!(!is_protocol("openvpn"));
        assert!(!is_protocol(""));
    }

    #[test]
    fn resolve() {
        assert!(check_resolve("", "vpn.example.edu").is_ok());
        assert!(check_resolve("vpn.example.edu:192.0.2.7", "vpn.example.edu").is_ok());
        assert!(check_resolve("VPN.example.edu:2001:db8::7", "vpn.example.edu").is_ok());
        assert!(check_resolve("other.example.edu:192.0.2.7", "vpn.example.edu").is_err());
        assert!(check_resolve("vpn.example.edu:not-an-ip", "vpn.example.edu").is_err());
        assert!(check_resolve("vpn.example.edu", "vpn.example.edu").is_err());
    }

    #[test]
    fn user_ids() {
        assert!(is_uid("501"));
        assert!(is_uid("4242"));
        assert!(!is_uid(""));
        assert!(!is_uid("-1"));
        assert!(!is_uid("jdoe"));
        assert!(is_sid("S-1-5-21-1111111111-2222222222-3333333333-1001"));
        assert!(is_sid("S-1-5-18"));
        assert!(!is_sid("S-1-"));
        assert!(!is_sid("S-1-5--1"));
        assert!(!is_sid("S-1-5-21)(A;;GA;;;WD"));
        assert!(!is_sid("s-1-5-18"));
    }

    #[test]
    fn hosts() {
        assert!(is_host("vpn.example.edu"));
        assert!(!is_host("-vpn.example.edu"));
        assert!(!is_host(".example.edu"));
        assert!(!is_host("vpn example"));
        assert!(!is_host(""));
    }
}

/// Property tests (proptest, fixed seeds): the checks above against what their doc comments and
/// docs/design/vpn-helper.md ("Protocol") promise, on generated input. The helper runs as root (or SYSTEM), so a check
/// that lets a wrong value through is a way in.
#[cfg(test)]
mod props {
    use proptest::prelude::*;
    use proptest::test_runner::RngSeed;

    use super::*;

    fn settings(seed: u64) -> ProptestConfig {
        ProptestConfig {
            cases: 512,
            rng_seed: RngSeed::Fixed(seed),
            failure_persistence: None,
            ..ProptestConfig::default()
        }
    }

    fn gateways() -> Vec<String> {
        vec!["vpn.example.edu".into(), "access.example.org".into()]
    }

    /// host with each letter upper or lower case.
    fn any_case(host: &'static str) -> impl Strategy<Value = String> {
        proptest::collection::vec(any::<bool>(), host.len()).prop_map(move |up| {
            host.chars()
                .zip(up)
                .map(|(c, u)| if u { c.to_ascii_uppercase() } else { c })
                .collect()
        })
    }

    fn ip() -> impl Strategy<Value = String> {
        prop_oneof![
            any::<[u8; 4]>().prop_map(|a| Ipv4Addr::from(a).to_string()),
            any::<[u16; 8]>().prop_map(|a| Ipv6Addr::from(a).to_string()),
        ]
    }

    proptest! {
        #![proptest_config(settings(1101))]

        /// "https://host[:port][/path] with host in gateways (any case). Returns the host, lowercase."
        #[test]
        fn a_gateway_url_in_any_case_with_any_port_and_path_gives_its_host(
            host in prop_oneof![any_case("vpn.example.edu"), any_case("access.example.org")],
            upper in any::<bool>(),
            port in proptest::option::of(1u16..=u16::MAX),
            path in "((/[A-Za-z0-9._~%!$&'()*+,;=:@-]{0,12}){1,4}(\\?[A-Za-z0-9=&%-]{0,16})?)?"
        ) {
            let scheme = if upper { "HTTPS://" } else { "https://" };
            let port = port.map(|p| format!(":{p}")).unwrap_or_default();
            let url = format!("{scheme}{host}{port}{path}");
            prop_assert_eq!(check_url(&url, &gateways()), Ok(host.to_ascii_lowercase()));
        }

        /// No url names a gateway it doesn't go to: whatever is let through has a gateway right after https://, ended
        /// by the port, the path or nothing, and no spaces, backslashes or line breaks for openconnect's command line
        /// (user@host, host.evil, a gateway's name in the path or after #).
        #[test]
        fn a_url_is_let_through_only_for_the_gateway_it_goes_to(
            url in prop_oneof![
                any::<String>(),
                "[hH][tT][tT][pP][sS]://[ -~]{0,40}",
                (prop_oneof![Just("vpn.example.edu"), Just("evil.example.com"), Just("VPN.example.EDU")],
                    "[@:./?#\\\\ a-z0-9-]{0,12}",
                    prop_oneof![Just("vpn.example.edu"), Just("evil.example.com"), Just("")])
                    .prop_map(|(a, mid, b)| format!("https://{a}{mid}{b}")),
            ]
        ) {
            if let Ok(host) = check_url(&url, &gateways()) {
                prop_assert!(gateways().contains(&host), "{}", url);
                let rest = url[8..].to_ascii_lowercase();
                prop_assert!(rest.starts_with(&host), "{}", url);
                let after = rest[host.len()..].chars().next();
                prop_assert!(matches!(after, None | Some(':' | '/')), "{}", url);
                prop_assert!(!url.contains([' ', '\t', '\\', '\n', '\r', '\0']), "{}", url);
            }
        }

        /// "A network in CIDR form, IPv4 or IPv6": an address and a length up to 32 or 128, nothing else.
        #[test]
        fn a_network_is_an_address_and_a_length_that_fits_it(
            v4 in any::<[u8; 4]>(), v6 in any::<[u16; 8]>(), len in 0u16..1000, six in any::<bool>(),
            junk in any::<String>()
        ) {
            let (addr, most) =
                if six { (Ipv6Addr::from(v6).to_string(), 128) } else { (Ipv4Addr::from(v4).to_string(), 32) };
            prop_assert_eq!(is_cidr(&format!("{addr}/{len}")), len <= most);
            for bad in [addr.clone(), format!("{addr}/"), format!("{addr}/+{}", len % 10), format!("{addr}/{len} ")] {
                prop_assert!(!is_cidr(&bad), "{}", bad);
            }
            let _ = is_cidr(&junk); // never panics
        }

        /// "No newline, carriage return or NUL, and at most 8 KB" (bytes, so 8 KB of "é" is too long).
        #[test]
        fn a_string_passes_when_it_is_one_line_of_at_most_8_kb(
            s in prop_oneof![
                any::<String>(),
                "[a\\n\\r\\x00é]{0,8}",
                Just("a".repeat(MAX_STR)),
                Just("a".repeat(MAX_STR + 1)),
                Just(format!("{}é", "a".repeat(MAX_STR - 1))),
            ]
        ) {
            let ok = s.len() <= MAX_STR && !s.contains(['\n', '\r', '\0']);
            prop_assert_eq!(check_str("x", &s).is_ok(), ok);
        }

        /// "--resolve: empty, or host:ip for the gateway's own host" (any case), IPv4 or IPv6.
        #[test]
        fn resolve_is_the_gateways_own_host_and_an_address(
            host in any_case("vpn.example.edu"), ip in ip(), other in "[a-z]{1,8}\\.example\\.edu"
        ) {
            prop_assert!(check_resolve("", "vpn.example.edu").is_ok());
            let good = format!("{host}:{ip}");
            let addr: IpAddr = ip.parse().unwrap();
            let canon = addr.to_canonical();
            // an IPv4 address also in its IPv4-compatible (::a.b.c.d) and NAT64 (64:ff9b::a.b.c.d) spellings
            let v4 = match canon {
                IpAddr::V4(a) => Some(a),
                IpAddr::V6(a) => {
                    let s = a.segments();
                    let tail = Ipv4Addr::from(((s[6] as u32) << 16) | s[7] as u32);
                    let compat = s[..6] == [0; 6] && s[6] != 0;
                    let nat64 = s[..6] == [0x64, 0xff9b, 0, 0, 0, 0];
                    (compat || nat64).then_some(tail)
                }
            };
            let out_there = match v4 {
                Some(a) => !(a.is_unspecified() || a.is_loopback() || a.is_multicast() || a.is_broadcast()
                    || a.is_link_local() || a.octets()[0] == 0),
                None => !(canon.is_unspecified() || canon.is_loopback() || canon.is_multicast()
                    || matches!(canon, IpAddr::V6(a) if a.is_unicast_link_local())),
            };
            prop_assert_eq!(check_resolve(&good, "vpn.example.edu").is_ok(), out_there, "{}", good);
            for bad in [format!("{host}:{ip}x"), format!("{host}:")] {
                prop_assert!(check_resolve(&bad, "vpn.example.edu").is_err(), "{}", bad);
            }
            if other != "vpn.example.edu" {
                let bad = format!("{other}:{ip}");
                prop_assert!(check_resolve(&bad, "vpn.example.edu").is_err(), "{}", bad);
            }
        }
    }
}
