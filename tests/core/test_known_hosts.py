"""known_hosts means the same here as to OpenSSH (hpc_hub/core/known_hosts.py)."""

import base64
import os
import random
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import asyncssh
import pytest

from hpc_hub.core import known_hosts, ssh_async
from tests import fake_sshd

KEYS = [b" ".join(asyncssh.generate_private_key("ssh-ed25519").export_public_key().split()[:2]) for _ in range(3)]
SALT = b"0123456789" * 2


def _match(text: bytes, host: str, addr: str = "", port: int | None = None) -> tuple:
    return known_hosts.Known([known_hosts.File(text)]).match(host, addr, port)


@pytest.mark.parametrize("name,pattern,fits", [
    ("login3", "login3", True), ("login3", "login", False), ("login3", "l*3", True), ("login3", "login?", True),
    ("login3", "login3?", False), ("login3", "*", True), ("", "*", True), ("", "", True), ("a", "", False),
    ("aab", "*ab", True), ("abcabd", "*abd", True), ("abc", "a**c", True), ("login3", "login[3]", False),
    ("rack/3", "rack?3", True), ("rack-3", "rack/3", False), ("a" * 200, "*a" * 100 + "b", False),
])
def test_a_wildcard_stands_for_what_it_does_in_openssh(name, pattern, fits):
    assert known_hosts.wildcard(name.encode(), pattern.encode()) is fits


def test_a_hashed_name_is_the_one_in_lower_case():
    line = known_hosts.hashed(b"login3.example.org", SALT) + b" " + KEYS[0]
    assert _match(line, "Login3.Example.org")[0] and _match(line, "login3.example.org")[0]
    assert not _match(line, "login3.example.or")[0]
    assert not _match(known_hosts.hashed(b"Login3", SALT) + b" " + KEYS[0], "login3")[0]  # as in OpenSSH


def test_ssh_keygens_hashes_are_read(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("no ssh-keygen here")
    file = tmp_path / "known"
    file.write_bytes(b"Rack/3,login3 %s\n@revoked login3 %s\n" % (KEYS[0], KEYS[1]))
    subprocess.run(["ssh-keygen", "-H", "-f", str(file)], check=True, capture_output=True)
    text = file.read_bytes()
    assert b"|1|" in text
    keys, _, revoked = _match(text, "login3")
    assert [k.export_public_key().split()[1] for k in keys] == [KEYS[0].split()[1]] and len(revoked) == 1


def test_the_name_counts_before_the_address():
    """An address is only asked when the name isn't known, except that a key revoked for it stays revoked."""
    text = b"login3 %s\n10.0.0.1 %s\n@revoked 10.0.0.1 %s\n" % tuple(KEYS)
    keys, _, revoked = _match(text, "login3", "10.0.0.1")
    assert len(keys) == len(revoked) == 1 and keys[0].export_public_key().split()[1] == KEYS[0].split()[1]
    assert _match(text, "login4", "10.0.0.1")[0]


def test_lines_for_one_host_stand_for_that_host_only():
    text = b"*,!other/x %s\n@revoked [login/3]:2222 %s\n@cert-authority * %s" % tuple(KEYS)
    known = known_hosts.Known([known_hosts.File(text)])
    copy = asyncssh.import_known_hosts(known.only("login/3", 2222).decode())
    assert [len(found) for found in copy.match("login/3", "", 2222)[:3]] == [1, 1, 1]
    assert not any(copy.match("login/3", "", None)) and not any(copy.match("login4", "10.0.0.1", 2222))


@pytest.mark.parametrize("line,bad", [
    (b"", 0), (b"  # a comment", 0), (b"login3 KEY a comment", 0), (b"\tlogin3\tKEY", 0),
    (b"rack/3,10.0.0.0/33 KEY", 0),
    (b"junk", 1), (b"@odd login3 KEY", 1), (b"@revoked", 1), (b"|1|no/hash KEY", 1), (b"login3 # KEY", 1),
])
def test_only_a_line_that_says_nothing_is_counted_as_skipped(line, bad):
    assert known_hosts.File(line.replace(b"KEY", KEYS[0])).bad == bad


@pytest.mark.parametrize("sign", [b"\r", b"\x0b", b"\x0c", b"\xc2\x85", b"\xe2\x80\xa8"])
def test_only_a_newline_ends_a_line(sign):
    text = b"other " + KEYS[0] + b" a comment" + sign + b"login3 " + KEYS[1]
    assert _match(text, "other")[0] and not _match(text, "login3")[0]


# -- beside the real ssh -----------------------------------------------------------------------------------------------

HOSTS = ["login3", "login3.example.org", "rack/3", "rack1.example.org", "10.1.2.3", "rack/login", "@x", "é/x", ""]


def _line(rnd: random.Random, address: bytes, shown: bytes) -> bytes:
    names = [b"login3", b"login3.example.org", b"*.example.org", b"*", b"rack/3", b"rack/login", b"rack/*", b"*/3",
             b"r?ck/3", b"10.0.0.0/33", b"10.0.0.1/8", b"10.0.0.0/8", b"10.1.2.3", b"10.1.*", b"RACK/3", b"other", b"",
             b"Login3.example.org", b"[rack/3]:22", b"@x", b"#x", b"|1|no/hash", "é/x".encode(), b"\xe9", b"l?gin3*",
             b"login[3]", address, b"[127.0.0.1]:*", b"127.0.0.1", b"!login3", b"a" * 1023]
    listed = [rnd.choice([b"", b"", b"", b"!"]) + rnd.choice(names) for _ in range(rnd.randint(1, 4))]
    one = known_hosts.hashed(rnd.choice([h.encode() for h in HOSTS[:-1]] + [address]), rnd.randbytes(20))
    listed = rnd.choice([listed] * 8 + [[*listed, one], [one]])
    key = rnd.choice([shown, *KEYS[:2]])
    if rnd.random() < 0.06:
        key = rnd.choice([key.replace(b"ssh-ed25519", b"ssh-rsa"), key[:-3], key + b"!", b"#" + key, b"",
                          key.replace(b" ", b"\t"), key + b" a comment", key + b"\r"])
    marker = rnd.choice([b""] * 5 + [b"@revoked ", b"@revoked ", b"@cert-authority ", b"@odd ", b"@revoked\t"])
    line = marker + b",".join(listed) + rnd.choice([b" "] * 8 + [b"\t", b"  "]) + key
    if rnd.random() < 0.05:
        at = rnd.randrange(len(line))
        line = line[:at] + rnd.choice([b"\0", b"\r", b"\x0b", b"\x0c", b"\xc2\x85", b"\n"]) + line[at:]
    return line


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("ssh"), reason="compares with OpenSSH's ssh")
def test_no_key_is_taken_that_the_real_ssh_refuses(tmp_path):
    """Random files, the same each time: a key ssh refuses is refused here, and one it calls new isn't known here.
    Refusing more than ssh is allowed (a host known by its certificate authority only)."""
    server = fake_sshd.FakeSshd(tmp_path / "server")
    server.start()
    shown = b" ".join(server.key.export_public_key().split()[:2])
    rnd = random.Random(142)
    cases = [(n, b"\n".join(_line(rnd, f"[127.0.0.1]:{server.port}".encode(), shown) for _ in range(rnd.randint(1, 3))),
              rnd.choice(HOSTS)) for n in range(200)]

    def both(case) -> tuple[str, str, str]:
        n, text, host = case
        file = tmp_path / f"known{n}"
        file.write_bytes(text)
        r = subprocess.run(
            ["ssh", "-F", "none", "-o", "BatchMode=yes", "-o", "PubkeyAuthentication=no", "-o",
             "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={file}", "-o",
             "GlobalKnownHostsFile=/dev/null", *(["-o", f"HostKeyAlias={host}"] if host else []),
             "-p", str(server.port), "u@127.0.0.1", "true"], capture_output=True, text=True, errors="replace",
            timeout=120, env={**os.environ, "SSH_AUTH_SOCK": ""})
        ssh = ("refused" if "HAS CHANGED" in r.stderr or "REVOKED HOST KEY" in r.stderr
               or "verification failed" in r.stderr else "new" if "Permanently added" in r.stderr
               else "known" if "Permission denied" in r.stderr else r.stderr)
        known = known_hosts.Known([known_hosts.File(text)])
        name, port = host or "127.0.0.1", None if host else server.port
        key = server.key.convert_to_public()
        keys, authorities, revoked = known.match(name, "", port)
        ours = ("refused" if key in revoked or (keys or authorities) and key not in keys
                else "known" if keys else "new")
        copy = asyncssh.import_known_hosts(known.only(name, port).decode()).match(name, "", port)
        return ssh, ours, "known" if key in copy[0] and key not in copy[2] else "refused"
    try:
        with ThreadPoolExecutor(4) as pool:
            found = list(zip(cases, pool.map(both, cases), strict=True))
    finally:
        server.stop()
    assert {"refused", "new", "known"} == {ssh for _, (ssh, _, _) in found}, {ssh for _, (ssh, _, _) in found}
    wrong = [(case, said) for case, said in found if said[0] == "refused" and said[1] != "refused"
             or "known" in said[1:] and said[0] != "known"]
    assert not wrong, wrong[:3]


def test_a_key_that_isnt_what_its_line_calls_it_is_no_key():
    kind, data = KEYS[0].split()
    other = asyncssh.generate_private_key("ssh-rsa").export_public_key().split()[1]
    more = base64.b64encode(base64.b64decode(data) + b"x")
    for key in (b"ssh-rsa " + data, kind + b" " + other, kind + b" " + more, kind + b" " + data[:-4], kind + b" !"):
        assert not _match(b"login3 " + key, "login3")[0], key
    assert ssh_async.pinned_keys("wulver.njit.edu", 22)  # and the keys that come with HPC Hub are all read
    assert len(ssh_async.pinned_keys("wulver.njit.edu", 22)) == 3
