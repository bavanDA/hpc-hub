//! config.json in the install folder: who may ask, for which gateways, which DNS suffixes split DNS may name, and
//! which certificate pins an administrator accepted. All of it is written at install time, as admin.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::validate::{domain_allowed, is_domain, is_host, is_pin, is_user_id};

#[derive(Serialize, Deserialize, Debug, PartialEq, Default)]
pub struct Config {
    pub version: u32,
    pub users: Vec<String>,
    pub gateways: Vec<String>,
    /// DNS suffixes split DNS may name (each one and the names under it), lower case. A config.json without them
    /// (an older helper's) allows no split DNS.
    #[serde(default)]
    pub domains: Vec<String>,
    /// gateway -> the certificate pins an administrator accepted for it (`install --pin host=pin`). The pin a caller
    /// sends goes to openconnect only when it is one of these; otherwise openconnect checks the certificate itself.
    #[serde(default)]
    pub pins: BTreeMap<String, Vec<String>>,
}

impl Config {
    pub fn new(
        users: Vec<String>,
        gateways: Vec<String>,
        domains: Vec<String>,
        pins: Vec<(String, String)>,
    ) -> Result<Self, String> {
        let gateways = gateways.into_iter().map(|g| g.to_ascii_lowercase()).collect();
        let domains = domains.into_iter().map(|d| d.to_ascii_lowercase()).collect();
        let mut by_host: BTreeMap<String, Vec<String>> = BTreeMap::new();
        for (host, pin) in pins {
            by_host.entry(host.to_ascii_lowercase()).or_default().push(pin);
        }
        let c = Config {
            version: 1,
            users,
            gateways,
            domains,
            pins: by_host,
        };
        c.check()?;
        Ok(c)
    }

    pub fn load(path: &Path) -> Result<Self, String> {
        let text = std::fs::read_to_string(path).map_err(|e| format!("Can't read {}: {e}", path.display()))?;
        let c: Config = serde_json::from_str(&text).map_err(|e| format!("Bad {}: {e}", path.display()))?;
        c.check()?;
        Ok(c)
    }

    pub fn check(&self) -> Result<(), String> {
        if self.version != 1 {
            return Err(format!("config version {} is not supported", self.version));
        }
        if self.users.is_empty() {
            return Err("config has no users".into());
        }
        if let Some(u) = self.users.iter().find(|u| !is_user_id(u)) {
            return Err(format!("Not a user id: {u}"));
        }
        if self.gateways.is_empty() {
            return Err("config has no gateways".into());
        }
        if let Some(g) = self.gateways.iter().find(|g| !is_host(g)) {
            return Err(format!("Not a gateway host: {g}"));
        }
        if let Some(d) = self.domains.iter().find(|d| !is_domain(d)) {
            return Err(format!("Not a DNS domain: {d}"));
        }
        for (host, pins) in &self.pins {
            if !self.gateways.iter().any(|g| g.eq_ignore_ascii_case(host)) {
                return Err(format!("A pin for {host}, which is not one of the gateways"));
            }
            if let Some(p) = pins.iter().find(|p| !is_pin(p)) {
                return Err(format!("Not a pin-sha256 certificate pin: {p}"));
            }
        }
        Ok(())
    }

    /// May split DNS name `domain` (one of `domains` or under one)?
    pub fn allows_domain(&self, domain: &str) -> bool {
        domain_allowed(domain, &self.domains)
    }

    /// Did an administrator accept `pin` for gateway `host`?
    pub fn trusts_pin(&self, host: &str, pin: &str) -> bool {
        !pin.is_empty()
            && self
                .pins
                .iter()
                .any(|(h, pins)| h.eq_ignore_ascii_case(host) && pins.iter().any(|p| p == pin))
    }

    /// Is `who` (a uid or a SID) one of the users?
    pub fn allows(&self, who: &str) -> bool {
        self.users.iter().any(|u| u.eq_ignore_ascii_case(who))
    }

    pub fn to_json(&self) -> String {
        serde_json::to_string_pretty(self).unwrap_or_default() + "\n"
    }

    /// The named pipe's security descriptor: SYSTEM and Administrators, plus read/write for each user (SIDs,
    /// checked by `check`, so nothing else gets into the SDDL).
    #[cfg_attr(not(windows), allow(dead_code))]
    pub fn pipe_sddl(&self) -> String {
        let users: String = self.users.iter().map(|sid| format!("(A;;GRGW;;;{sid})")).collect();
        format!("D:P(A;;GA;;;SY)(A;;GA;;;BA){users}")
    }
}

#[cfg(test)]
mod sddl_tests {
    use super::*;

    #[test]
    fn pipe_sddl() {
        let c = Config {
            version: 1,
            users: vec!["S-1-5-21-1-2-3-1001".into()],
            gateways: vec!["g.example".into()],
            ..Config::default()
        };
        assert_eq!(
            c.pipe_sddl(),
            "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;S-1-5-21-1-2-3-1001)"
        );
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    const PIN: &str = "pin-sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";

    fn new(users: &[&str], gateways: &[&str]) -> Result<Config, String> {
        let v = |x: &[&str]| x.iter().map(|s| s.to_string()).collect();
        Config::new(v(users), v(gateways), vec![], vec![])
    }

    #[test]
    fn round_trip() {
        let c = Config::new(
            vec!["4242".into()],
            vec!["VPN.Example.edu".into()],
            vec!["Example.EDU".into()],
            vec![("VPN.example.edu".into(), PIN.into())],
        )
        .unwrap();
        assert_eq!(c.gateways, ["vpn.example.edu"]);
        assert_eq!(c.domains, ["example.edu"]);
        assert_eq!(c.pins["vpn.example.edu"], [PIN]);
        assert!(c.trusts_pin("vpn.example.edu", PIN));
        assert!(!c.trusts_pin("vpn.example.edu", ""));
        assert!(!c.trusts_pin("other.example.edu", PIN));
        let back: Config = serde_json::from_str(&c.to_json()).unwrap();
        assert_eq!(back, c);
        assert!(c.allows("4242"));
        assert!(!c.allows("4243"));
        assert!(!c.allows(""));
    }

    #[test]
    fn refuses_bad() {
        assert!(new(&[], &["vpn.example.edu"]).is_err());
        assert!(new(&["jdoe"], &["vpn.example.edu"]).is_err());
        assert!(new(&["4242"], &[]).is_err());
        assert!(new(&["4242"], &["https://vpn.example.edu"]).is_err());
        let v2 = r#"{"version": 2, "users": ["4242"], "gateways": ["vpn.example.edu"]}"#;
        assert!(serde_json::from_str::<Config>(v2).unwrap().check().is_err());
    }

    /// What install records is checked like a request: DNS suffixes are real domains (no "edu", no "."),
    /// and a pin is a pin-sha256 for one of the gateways.
    #[test]
    fn refuses_bad_domains_and_pins() {
        let users = || vec!["4242".to_string()];
        let gws = || vec!["vpn.example.edu".to_string()];
        for d in ["edu", ".", "..", "a..b", "example.edu;x", ""] {
            assert!(Config::new(users(), gws(), vec![d.into()], vec![]).is_err(), "{d}");
        }
        for (host, pin) in [
            ("other.example.edu", PIN),
            ("vpn.example.edu", "pin-sha256:abc="),
            ("vpn.example.edu", ""),
        ] {
            assert!(
                Config::new(users(), gws(), vec![], vec![(host.into(), pin.into())]).is_err(),
                "{host} {pin}"
            );
        }
    }

    /// A config.json written by an older helper has no domains and no pins: nothing more is allowed (no split DNS,
    /// no pins), never everything. (The app installs the helper again anyway: the protocol version changed.)
    #[test]
    fn an_older_config_allows_no_domains_and_no_pins() {
        let old = r#"{"version": 1, "users": ["4242"], "gateways": ["vpn.example.edu"]}"#;
        let c: Config = serde_json::from_str(old).unwrap();
        c.check().unwrap();
        assert!(c.domains.is_empty() && c.pins.is_empty());
        assert!(!c.trusts_pin("vpn.example.edu", PIN));
    }
}
