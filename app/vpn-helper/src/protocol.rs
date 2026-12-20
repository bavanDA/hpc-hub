//! The requests: one JSON line in, one JSON line out (docs/design/vpn-helper.md, "Protocol").

use serde::Deserialize;
use serde_json::{Value, json};

use crate::config::Config;
use crate::validate::{
    check_resolve, check_str, check_url, gateway_url, is_cidr, is_domain, is_protocol, is_split_route, is_tunnel_name,
    is_whole_internet,
};

/// The protocol version `{"op": "version"}` answers; the app installs the helper again when it differs.
/// 2: several tunnels side by side, each with a name (up, status and down carry it).
/// 3: DNS suffixes and certificate pins come from config.json, written at install time; a helper set up
///    by an older app has neither, so the app sets it up again.
pub const VERSION: &str = "3";

/// Longest request line the helper reads, in bytes.
pub const MAX_LINE: u64 = 256 * 1024;

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "lowercase")]
pub enum Request {
    Version,
    Status(Named),
    Up(Up),
    Down(Named),
}

/// `status` and `down`: which tunnel.
#[derive(Deserialize)]
pub struct Named {
    pub name: String,
}

/// The tunnel's name, checked.
pub fn check_name(name: &str) -> Result<(), String> {
    if is_tunnel_name(name) {
        Ok(())
    } else {
        Err("Not a tunnel name".into())
    }
}

/// What `up` carries. No Debug: it holds the cookie.
#[derive(Deserialize, Clone, PartialEq)]
pub struct Up {
    pub name: String,
    pub url: String,
    pub cookie: String,
    pub servercert: String,
    pub useragent: String,
    pub protocol: String,
    #[serde(default)]
    pub resolve: String,
    #[serde(default)]
    pub routes: Vec<String>,
    #[serde(default)]
    pub domains: Vec<String>,
}

pub fn parse(line: &str) -> Result<Request, String> {
    serde_json::from_str(line.trim_end()).map_err(|_| "Bad request".to_string())
}

/// Everything `up` carries checked against the spec and against what the helper was set up for. Returns the gateway
/// host.
pub fn check_up(up: &Up, config: &Config) -> Result<String, String> {
    check_name(&up.name)?;
    for (name, s) in [
        ("cookie", &up.cookie),
        ("servercert", &up.servercert),
        ("useragent", &up.useragent),
        ("protocol", &up.protocol),
        ("resolve", &up.resolve),
    ] {
        check_str(name, s)?;
    }
    let host = check_url(&up.url, &config.gateways)?;
    if up.cookie.is_empty() {
        return Err("No cookie".into());
    }
    if !is_protocol(&up.protocol) {
        return Err(format!("Unknown protocol {}", up.protocol));
    }
    check_resolve(&up.resolve, &host)?;
    for r in &up.routes {
        check_str("route", r)?;
        if !is_cidr(r) {
            return Err(format!("Not a network: {r}"));
        }
        if is_whole_internet(r) {
            return Err(format!(
                "{r} is the whole internet, not a split route (send no routes for a full tunnel)"
            ));
        }
        if !is_split_route(r) {
            return Err(format!(
                "{r} is this computer's own or a multicast network, not a route through the tunnel"
            ));
        }
    }
    for d in &up.domains {
        check_str("domain", d)?;
        if !is_domain(d) {
            return Err(format!("Not a domain: {d}"));
        }
        if !config.allows_domain(d) {
            return Err(format!("{d} is not a DNS domain this helper was set up for"));
        }
    }
    Ok(host)
}

/// `up` as the helper runs it: checked (`check_up`), and with the caller's certificate pin kept only when an
/// administrator recorded it for this gateway. Without one openconnect checks the server's certificate itself.
pub fn admit(mut up: Up, config: &Config) -> Result<(Up, String), String> {
    let host = check_up(&up, config)?;
    // openconnect gets the url rebuilt from what check_up checked (validate::gateway_url)
    up.url = gateway_url(&up.url, &config.gateways)?.1;
    if !config.trusts_pin(&host, &up.servercert) {
        up.servercert.clear();
    }
    Ok((up, host))
}

pub fn ok() -> Value {
    json!({"ok": true})
}

pub fn refuse(error: impl Into<String>) -> Value {
    json!({"ok": false, "error": error.into()})
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::Config;

    const PIN: &str = "pin-sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";
    const OTHER_PIN: &str = "pin-sha256:BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=";

    /// What an administrator set the helper up for: one gateway and the DNS suffix example.edu, no pins.
    fn gws() -> Config {
        Config {
            version: 1,
            users: vec!["4242".into()],
            gateways: vec!["vpn.example.edu".into()],
            domains: vec!["example.edu".into()],
            ..Config::default()
        }
    }

    fn up_line() -> &'static str {
        r#"{"op": "up", "name": "wulver", "url": "https://vpn.example.edu", "cookie": "webvpn=abc", "servercert": "pin-sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            "useragent": "AnyConnect Linux_64 4.10", "protocol": "anyconnect", "resolve": "vpn.example.edu:192.0.2.7",
            "routes": ["10.0.0.0/8"], "domains": ["example.edu"]}"#
    }

    fn up() -> Up {
        match parse(&up_line().replace('\n', " ")).unwrap() {
            Request::Up(u) => u,
            _ => panic!("not up"),
        }
    }

    #[test]
    fn parses_simple_ops() {
        assert!(matches!(parse(r#"{"op": "version"}"#), Ok(Request::Version)));
        assert!(
            matches!(parse("{\"op\": \"status\", \"name\": \"yale\"}\n"), Ok(Request::Status(n)) if n.name == "yale")
        );
        assert!(
            matches!(parse(r#"{"op": "down", "name": "wulver", "extra": 1}"#), Ok(Request::Down(n)) if n.name == "wulver")
        );
        assert!(parse(r#"{"op": "status"}"#).is_err(), "a name is needed");
        assert!(parse(r#"{"op": "down"}"#).is_err(), "a name is needed");
        assert!(check_name("wulver").is_ok() && check_name("../x").is_err());
    }

    #[test]
    fn parses_up() {
        let u = up();
        assert_eq!(u.name, "wulver");
        assert_eq!(u.url, "https://vpn.example.edu");
        assert_eq!(u.cookie, "webvpn=abc");
        assert_eq!(u.protocol, "anyconnect");
        assert_eq!(u.routes, ["10.0.0.0/8"]);
        assert_eq!(u.domains, ["example.edu"]);
        assert_eq!(check_up(&u, &gws()).unwrap(), "vpn.example.edu");
    }

    #[test]
    fn up_defaults() {
        let line = r#"{"op":"up","name":"x","url":"https://vpn.example.edu","cookie":"c","servercert":"","useragent":"","protocol":"gp"}"#;
        let Ok(Request::Up(u)) = parse(line) else {
            panic!("not up")
        };
        assert!(u.resolve.is_empty() && u.routes.is_empty() && u.domains.is_empty());
        assert!(check_up(&u, &gws()).is_ok());
    }

    /// The caller's certificate pin is used only when an administrator recorded it for that gateway at
    /// install time (config.json "pins"). Otherwise openconnect checks the server's certificate itself.
    #[test]
    fn only_pins_an_administrator_recorded_are_used() {
        let (u, host) = admit(up(), &gws()).unwrap();
        assert_eq!(host, "vpn.example.edu");
        assert_eq!(
            u.servercert, "",
            "no pins recorded: openconnect checks the certificate itself"
        );
        assert_eq!(u.cookie, "webvpn=abc", "the rest is as sent");

        let mut cfg = gws();
        cfg.pins
            .insert("vpn.example.edu".into(), vec![OTHER_PIN.into(), PIN.into()]);
        assert_eq!(admit(up(), &cfg).unwrap().0.servercert, PIN);

        let mut cfg = gws();
        cfg.pins.insert("vpn.example.edu".into(), vec![OTHER_PIN.into()]);
        assert_eq!(
            admit(up(), &cfg).unwrap().0.servercert,
            "",
            "another pin for the gateway"
        );

        let mut cfg = gws();
        cfg.gateways.push("access.example.org".into());
        cfg.pins.insert("access.example.org".into(), vec![PIN.into()]);
        assert_eq!(
            admit(up(), &cfg).unwrap().0.servercert,
            "",
            "that pin is another gateway's"
        );
    }

    /// Split DNS only for the DNS suffixes recorded at install time (and the names under them).
    #[test]
    fn domains_must_be_ones_the_helper_was_set_up_for() {
        for ok in [vec![], vec!["example.edu"], vec!["cs.example.edu", "EXAMPLE.edu"]] {
            let mut u = up();
            u.domains = ok.iter().map(|d| d.to_string()).collect();
            assert!(check_up(&u, &gws()).is_ok(), "{ok:?}");
        }
        for bad in [
            "example.org",
            "edu",
            "notexample.edu",
            "example.edu.example.com",
            ".",
            "..",
            "com",
        ] {
            let mut u = up();
            u.domains = vec!["example.edu".into(), bad.into()];
            assert!(check_up(&u, &gws()).is_err(), "{bad}");
        }
        let mut u = up();
        u.domains = vec!["example.org".into()];
        assert_eq!(
            check_up(&u, &gws()).unwrap_err(),
            "example.org is not a DNS domain this helper was set up for"
        );
        let mut cfg = gws();
        cfg.domains.clear();
        assert!(
            check_up(&up(), &cfg).is_err(),
            "a config without domains allows no split DNS"
        );
    }

    /// Split routes are parts of the internet; a route for all of it is a full tunnel, which is asked for by
    /// sending no routes (then the gateway's own routes apply).
    #[test]
    fn a_route_for_the_whole_internet_is_refused() {
        for bad in ["0.0.0.0/0", "::/0", "10.0.0.0/0", "0.0.0.0/00"] {
            let mut u = up();
            u.routes = vec!["10.0.0.0/8".into(), bad.into()];
            assert!(check_up(&u, &gws()).is_err(), "{bad}");
        }
        let mut u = up();
        u.routes = vec!["0.0.0.0/1".into(), "128.0.0.0/1".into(), "2001:db8::/32".into()];
        assert!(check_up(&u, &gws()).is_ok());
    }

    /// A split route never points this computer's own addresses or multicast groups into the tunnel.
    #[test]
    fn a_route_to_this_computer_or_a_group_is_refused() {
        for bad in ["127.0.0.0/8", "224.0.0.0/4", "0.0.0.0/8", "::1/128", "ff00::/8"] {
            let mut u = up();
            u.routes = vec!["10.0.0.0/8".into(), bad.into()];
            assert!(check_up(&u, &gws()).is_err(), "{bad}");
        }
    }

    /// openconnect runs the url rebuilt from what was checked, not the text as sent.
    #[test]
    fn the_url_is_run_as_checked() {
        let mut u = up();
        u.url = "HTTPS://VPN.Example.EDU:0443/group".into();
        let (u, host) = admit(u, &gws()).unwrap();
        assert_eq!(
            (u.url.as_str(), host.as_str()),
            ("https://vpn.example.edu:443/group", "vpn.example.edu")
        );
        let mut u = up();
        u.url = "https://vpn.example.edu?x.other.example.com".into();
        assert!(admit(u, &gws()).is_err());
    }

    #[test]
    fn rejects_bad_json() {
        for bad in [
            "",
            "nope",
            "{}",
            r#"{"op": "reboot"}"#,
            r#"{"op": "up"}"#,
            r#"{"op": "up", "url": 1}"#,
            "[]",
        ] {
            assert!(parse(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn up_refusals() {
        let gw = gws();
        let mut u = up();
        u.url = "https://other.example.com".into();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.url = "http://vpn.example.edu".into();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.cookie = "a\nb".into();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.cookie = String::new();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.useragent = "x".repeat(9000);
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.servercert = "pin\0".into();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.protocol = "openvpn".into();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.routes = vec!["10.0.0.0/8".into(), "10.0.0.1".into()];
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.domains = vec!["example.edu; rm -rf /".into()];
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.resolve = "evil.example.com:192.0.2.7".into();
        assert!(check_up(&u, &gw).is_err());
        let mut u = up();
        u.name = "Bad Name".into();
        assert!(check_up(&u, &gw).is_err());
    }
}
