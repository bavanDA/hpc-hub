//! The part of a host name one owner holds (its registrable domain, "site"), by the Public Suffix List:
//! vpn.njit.edu -> njit.edu, vpn.ox.ac.uk -> ox.ac.uk, vpn.uni.k12.tx.us -> uni.k12.tx.us, jdoe.github.io ->
//! jdoe.github.io.
//!
//! The list is hpc_hub/connect/public_suffix_list.dat, https://publicsuffix.org/list/public_suffix_list.dat unchanged
//! (MPL-2.0, its header says so), built in. A copy of hpc_hub/connect/psl.py; the phone app (mobile/src-tauri) uses
//! this very file. tests/connect/psl_cases.json holds the cases all of them must answer alike.
//!
//! A host name is read first as the address bar reads it: the url crate's host parser (UTS-46), so full-width and
//! ideographic dots are dots, case and compatibility forms fold, ignored code points go, and a name it refuses is no
//! host name (no site). psl.py does the same by hand.

use std::collections::HashSet;
use std::sync::OnceLock;
use tauri::Url;

const LIST: &str = include_str!("../../../hpc_hub/connect/public_suffix_list.dat");

/// Sign-in services where anyone can make a tenant (uni.okta.com, other.okta.com) that the list doesn't name:
/// each tenant is a site of its own (psl.py TENANTS).
const TENANTS: [&str; 3] = ["okta.com", "okta-emea.com", "oktapreview.com"];

fn rules() -> &'static HashSet<String> {
    static RULES: OnceLock<HashSet<String>> = OnceLock::new();
    RULES.get_or_init(|| parse(LIST))
}

fn parse(text: &str) -> HashSet<String> {
    let mut found: HashSet<String> = TENANTS.iter().map(|t| t.to_string()).collect();
    for rule in text.lines().filter_map(|line| line.split_whitespace().next()) {
        if !rule.starts_with("//") {
            found.insert(
                rule.to_lowercase()
                    .split('.')
                    .map(ascii_label)
                    .collect::<Vec<_>>()
                    .join("."),
            );
        }
    }
    found
}

/// A label as the address bar sends it: non-ASCII as punycode (xn--), the way the list's rules are matched.
fn ascii_label(label: &str) -> String {
    if label.is_ascii() {
        label.to_string()
    } else {
        format!("xn--{}", punycode(label))
    }
}

/// RFC 3492's encoding, as Python's "punycode" codec does it (psl.py).
fn punycode(input: &str) -> String {
    const BASE: u64 = 36;
    const TMIN: u64 = 1;
    const TMAX: u64 = 26;
    fn digit(d: u64) -> char {
        (if d < 26 { b'a' + d as u8 } else { b'0' + (d - 26) as u8 }) as char
    }
    fn adapt(delta: u64, points: u64, first: bool) -> u64 {
        let mut delta = if first { delta / 700 } else { delta / 2 };
        delta += delta / points;
        let mut k = 0;
        while delta > ((BASE - TMIN) * TMAX) / 2 {
            delta /= BASE - TMIN;
            k += BASE;
        }
        k + (BASE - TMIN + 1) * delta / (delta + 38)
    }
    let points: Vec<u64> = input.chars().map(|c| c as u64).collect();
    let mut out: String = input.chars().filter(char::is_ascii).collect();
    let basic = out.len() as u64;
    if basic > 0 {
        out.push('-');
    }
    let (mut n, mut delta, mut bias, mut done) = (128u64, 0u64, 72u64, basic);
    while (done as usize) < points.len() {
        let Some(&m) = points.iter().filter(|&&c| c >= n).min() else {
            break;
        };
        delta += (m - n) * (done + 1);
        n = m;
        for &c in &points {
            if c < n {
                delta += 1;
            }
            if c == n {
                let (mut q, mut k) = (delta, BASE);
                loop {
                    let t = if k <= bias {
                        TMIN
                    } else if k >= bias + TMAX {
                        TMAX
                    } else {
                        k - bias
                    };
                    if q < t {
                        break;
                    }
                    out.push(digit(t + (q - t) % (BASE - t)));
                    q = (q - t) / (BASE - t);
                    k += BASE;
                }
                out.push(digit(q));
                bias = adapt(delta, done + 1, done == basic);
                delta = 0;
                done += 1;
            }
        }
        delta += 1;
        n += 1;
    }
    out
}

/// How many labels at the end are a public suffix: an exception rule (!) wins, then the longest rule, a wildcard
/// (*) standing for any one label; the default rule "*" is one label.
fn suffix_len(labels: &[String], known: &HashSet<String>) -> usize {
    let (n, mut best) = (labels.len(), 1);
    for i in 0..n {
        let name = labels[i..].join(".");
        if known.contains(&format!("!{name}")) {
            return n - i - 1;
        }
        if known.contains(&name) || (i + 1 < n && known.contains(&format!("*.{}", labels[i + 1..].join(".")))) {
            best = best.max(n - i);
        }
    }
    best
}

/// A host name as the address bar sends it (UTS-46, the url crate's host parser): vpn。njit。edu and
/// ｖｐｎ．ｎｊｉｔ．ｅｄｕ -> vpn.njit.edu, BÜCHER.de -> xn--bcher-kva.de. "" when it refuses it, or when it is no
/// name alone (a path, user, port or percent sign in it, or whitespace, which the parser would drop). A final dot
/// stays; an address comes back as the parser writes it (127.1 -> 127.0.0.1).
fn ascii_host(host: &str) -> String {
    let host = host.trim();
    if host.is_empty() || host.chars().any(|c| c.is_whitespace() || "/?#@:\\%".contains(c)) {
        return String::new();
    }
    Url::parse(&format!("https://{host}/"))
        .ok()
        .and_then(|url| url.host_str().map(str::to_string))
        .unwrap_or_default()
}

/// The last label is one the URL parser reads as part of an IPv4 address (digits, or 0x and hex digits).
fn ends_in_number(name: &str) -> bool {
    let last = name.rsplit('.').next().unwrap_or("");
    !last.is_empty()
        && (last.bytes().all(|b| b.is_ascii_digit())
            || last
                .strip_prefix("0x")
                .is_some_and(|hex| hex.bytes().all(|b| b.is_ascii_hexdigit())))
}

/// The host's registrable domain, lowercase and in ASCII (read as ascii_host reads it). "" when the host is itself a
/// public suffix (com, co.uk, github.io) or not a host name. An IP address stands for itself; one written in another
/// way (127.1, full-width digits) is neither.
pub fn registrable(host: &str) -> String {
    let literal = host.trim().to_lowercase();
    let literal = literal.trim_end_matches('.');
    if literal.is_empty() {
        return String::new();
    }
    if literal
        .trim_start_matches('[')
        .trim_end_matches(']')
        .parse::<std::net::IpAddr>()
        .is_ok()
    {
        return literal.to_string();
    }
    let name = ascii_host(host);
    let name = name.trim_end_matches('.');
    if name.is_empty() || ends_in_number(name) {
        return String::new();
    }
    let labels: Vec<String> = name.split('.').map(ascii_label).collect();
    if labels.iter().any(String::is_empty) {
        return String::new();
    }
    let keep = suffix_len(&labels, rules()) + 1;
    if labels.len() < keep {
        String::new()
    } else {
        labels[labels.len() - keep..].join(".")
    }
}

/// The list's rules under a site, where hosts belong to other owners: git-pages.rit.edu under rit.edu, and a
/// wildcard's own part (elb.amazonaws.com for *.elb.amazonaws.com). For a check that can't read the list itself:
/// the phone's WebSignInPlugin.kt refuses a host equal to or under each one.
#[allow(dead_code)] // the phone app's websignin.rs uses it, the desktop doesn't
pub fn suffixes_under(site: &str) -> Vec<String> {
    let tail = format!(".{site}");
    let mut found: Vec<String> = rules()
        .iter()
        .filter(|rule| !site.is_empty() && !rule.starts_with('!'))
        .map(|rule| rule.trim_start_matches("*.").to_string())
        .filter(|rule| rule.ends_with(&tail))
        .collect();
    found.sort();
    found.dedup();
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn punycode_as_rfc_3492_and_python() {
        // RFC 3492 7.1's samples (lowercase) and others, as Python's "punycode" codec encodes them (psl.py)
        for (label, want) in [
            ("ليهمابتكلموشعربي؟", "egbpdaj6bu4bxfgehfvwxn"),
            ("他们为什么不说中文", "ihqwcrb4cv8a8dqg056pqjye"),
            ("他們爲什麽不說中文", "ihqwctvzc91f659drss3x8bo0yb"),
            ("počemuzhe", "poemuzhe-lbb"),
            ("почемужеонинеговорятпорусски", "b1abfaaepdrnnbgefbadotcwatmq2g4l"),
            (
                "porquénopuedensimplementehablarenespañol",
                "porqunopuedensimplementehablarenespaol-fmd56a",
            ),
            (
                "tạisaohọkhôngthểchỉnóitiếngviệt",
                "tisaohkhngthchnitingvit-kjcr8268qyxafd2f1b9g",
            ),
            ("3年b組金八先生", "3b-ww4c5e180e575a65lsy2b"),
            (
                "安室奈美恵-with-super-monkeys",
                "-with-super-monkeys-pc58ag80a8qai00g7n9n",
            ),
            (
                "なぜみんな日本語を話してくれないのか",
                "n8jok5ay5dzabd5bym9f0cm5685rrjetr6pdxa",
            ),
            ("pročprostěnemluvíčesky", "proprostnemluvesky-uyb24dma41a"),
            ("ü", "tda"),
            ("münchen", "mnchen-3ya"),
            ("ελληνικά", "hxargifdar"),
            ("한국어", "3e0bk47br7k"),
            ("ไทย", "o3cw4h"),
        ] {
            assert_eq!(punycode(label), want, "{label}");
        }
        assert_eq!(punycode("公司"), "55qx5d");
        assert_eq!(punycode("рф"), "p1ai");
        assert_eq!(punycode("bücher"), "bcher-kva");
        assert_eq!(punycode("食狮"), "85x722f");
        assert_eq!(ascii_label("中国"), "xn--fiqs8s");
        assert_eq!(ascii_label("njit"), "njit");
    }

    /// UTS-46 through the url crate, as the address bar reads a host: the same answers as psl.py's ascii_host.
    #[test]
    fn host_names_are_read_as_the_address_bar_reads_them() {
        assert_eq!(ascii_host("ｖｐｎ．ｎｊｉｔ．ｅｄｕ"), "vpn.njit.edu");
        assert_eq!(ascii_host("vpn\u{3002}njit\u{ff61}edu\u{3002}"), "vpn.njit.edu.");
        assert_eq!(ascii_host("vpn.git-pages.r\u{ad}it.edu"), "vpn.git-pages.rit.edu");
        assert_eq!(ascii_host("Stra\u{df}e.de"), "xn--strae-oqa.de");
        assert_eq!(ascii_host("STRASSE.de"), "strasse.de");
        assert_eq!(ascii_host("\u{3a3}\u{391}\u{3a3}.gr"), "xn--mxa9ab.gr");
        assert_eq!(ascii_host("\u{13e3}.com"), "xn--2be.com");
        assert_eq!(ascii_host("\u{abb3}.com"), "xn--2be.com");
        assert_eq!(ascii_host("a.\u{5d0}\u{5d1}"), "a.xn--4dbc");
        for refused in [
            "vpn.njit.edu/x",
            "a\u{200d}b.com",
            "\u{5d0}a.com",
            "\u{301}a.com",
            "xn--zz.com",
            "a b.com",
            "a\u{3000}b.com",
            "a\u{fffd}b.com",
            "a\u{fe12}b.com",
            "a\u{2488}b.com",
            "jdoe@vpn.njit.edu",
            "vpn.njit.edu:443",
            "vpn.nj%69t.edu",
            "vpn.nj\tit.edu",
        ] {
            assert_eq!(ascii_host(refused), "", "{refused}");
        }
        // an address in another spelling is not a name, and not the address either (psl.py the same)
        for host in ["127.1", "0x7f.0.0.1", "１０.０.０.１", "1.2.3.999", "vpn.njit.123"] {
            assert_eq!(registrable(host), "", "{host}");
        }
        assert_eq!(registrable("10.0.0.1"), "10.0.0.1");
        assert_eq!(registrable("[::1]"), "[::1]");
    }

    #[test]
    fn suffixes_under_a_site() {
        assert_eq!(suffixes_under("rit.edu"), ["git-pages.rit.edu"]);
        assert!(suffixes_under("amazonaws.com").contains(&"elb.amazonaws.com".to_string()));
        assert!(suffixes_under("uni.edu").is_empty() && suffixes_under("").is_empty());
    }

    #[test]
    fn the_list_is_built_in() {
        let known = rules();
        assert!(known.len() > 9000, "{}", known.len());
        for rule in [
            "com",
            "co.uk",
            "github.io",
            "k12.tx.us",
            "*.ck",
            "!www.ck",
            "xn--55qx5d.cn",
            "okta.com",
        ] {
            assert!(known.contains(rule), "{rule}");
        }
    }
}
