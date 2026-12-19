"""The nginx site for hpchub.staylazy.app: the public bugs page and its files must not share the key check's
strict limit (6 a minute), or a visitor who reloads twice gets a page without its script and style."""
import re
from pathlib import Path

CONF = (Path(__file__).parents[2] / "server" / "report" / "nginx-hpchub.conf").read_text()


def block(path: str) -> str:
    """The body of `location = <path> { ... }` (blocks here never nest)."""
    m = re.search(r"location = " + re.escape(path) + r" \{(.*?)\n    \}", CONF, re.S)
    assert m, f"no exact location for {path}"
    return m.group(1)


def test_the_public_page_and_its_files_use_the_community_limit():
    for name in ("bugs", "board.js", "board.css"):
        body = block(f"/report/{name}")
        assert "zone=hpchub_community" in body and "zone=hpchub_report" not in body
        assert f"proxy_pass http://127.0.0.1:8098/v1/{name};" in body


def test_the_key_check_keeps_the_strict_limit_and_stays_out_of_the_log():
    body = block("/report/board")
    assert "zone=hpchub_report" in body and "access_log off;" in body
    assert "proxy_pass http://127.0.0.1:8098/v1/board;" in body


def test_every_report_location_passes_the_real_address():
    """The lockout counts wrong keys per address, so each one must forward it."""
    for path in ("/report/bugs", "/report/board.js", "/report/board.css", "/report/board"):
        assert "proxy_set_header X-Real-IP $remote_addr;" in block(path)



REALIP = Path(__file__).parents[2] / "server" / "report" / "cloudflare-realip.conf"
# Cloudflare's published ranges (https://www.cloudflare.com/ips-v4 and ips-v6, read 2026-12-19)
CLOUDFLARE = {"173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
              "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
              "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
              "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
              "2a06:98c0::/29", "2c0f:f248::/32"}


def test_the_real_address_comes_only_from_cloudflare_and_the_config_is_kept_here():
    """TM-T14: the lockout and the per-visitor limits key on $remote_addr, which is the visitor only when nginx
    takes CF-Connecting-IP from Cloudflare's own addresses. That file lived only on the server."""
    conf = REALIP.read_text()
    trusted = set(re.findall(r"^set_real_ip_from\s+(\S+);", conf, re.M))
    assert trusted == CLOUDFLARE
    assert re.search(r"^real_ip_header\s+CF-Connecting-IP;", conf, re.M)
    assert "real_ip_recursive on" not in conf  # only Cloudflare's own hop is believed


def test_plain_http_is_sent_to_https_but_cloudflares_own_requests_and_certificates_still_work():
    """TM-T14 "HTTPS only": a visitor on http:// is sent to https://. Cloudflare's own fetch from the server over
    port 80 (its Flexible mode) says X-Forwarded-Proto: https and is served, and Let's Encrypt's challenge stays on
    port 80, so no SSL mode loops."""
    m = re.search(r'map "\$scheme:\$http_x_forwarded_proto:\$request_uri" \$hpchub_to_https \{(.*?)\n\}', CONF, re.S)
    assert m, "no map for the redirect"
    rules = re.findall(r'"~([^"]+)"\s+(\d);', m.group(1))
    assert "default 0;" in m.group(1)

    def to_https(scheme, proto, uri):
        key = f"{scheme}:{proto}:{uri}"
        return next((int(v) for rx, v in rules if re.search(rx, key)), 0)

    assert to_https("http", "", "/report") == 1 and to_https("http", "http", "/community") == 1
    assert to_https("http", "https", "/report") == 0  # Cloudflare's Flexible mode
    assert to_https("https", "", "/report") == 0 and to_https("https", "https", "/") == 0
    assert to_https("http", "", "/.well-known/acme-challenge/abc") == 0
    assert re.search(r"if \(\$hpchub_to_https\) \{ return 301 https://hpchub\.staylazy\.app\$request_uri; \}", CONF)
