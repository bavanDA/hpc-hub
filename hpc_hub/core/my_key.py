"""This computer's SSH key: find it, make one without ssh-keygen (Windows too), and check that a cluster takes it.
A key is never overwritten. No passphrase: the file is 0600, the cluster still asks for Duo, and a passphrase
would need an agent on every login."""

import getpass
import os
import re
import socket
import subprocess
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import applog, ssh_bridge
from .paths import no_window
from .text import t

NAMES = ("id_ed25519", "id_ecdsa", "id_rsa")  # the ones ssh tries by itself, best first
# a public key line: its type, its base64, and a comment kept only when it is plain (Add a server, People)
KEY_LINE = re.compile(r"(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|"
                      r"sk-ecdsa-sha2-nistp256@openssh\.com) ([A-Za-z0-9+/]+={0,3})(?: (.*))?")
PLAIN_COMMENT = re.compile(r"[A-Za-z0-9_.@()+:,/ -]{1,100}")


def public_line(text: str) -> str:
    """text as one checked public key line (KEY_LINE): its type, its base64, and its comment only when that is
    plain. "" when it isn't one key line (two keys, a private key, anything else)."""
    text = text.strip() if isinstance(text, str) else ""
    if not text or "\n" in text or "\r" in text or len(text) > 16_000:
        return ""
    m = KEY_LINE.fullmatch(" ".join(text.split()))
    if not m:
        return ""
    kind, body, comment = m.group(1), m.group(2), (m.group(3) or "").strip()
    return f"{kind} {body}" + (f" {comment}" if PLAIN_COMMENT.fullmatch(comment) else "")


@dataclass
class MyKey:
    path: str  # the private key
    kind: str  # ed25519, ecdsa, rsa
    public: str  # the line to paste on the key page
    made: float  # unix time of the file

    @property
    def file(self) -> str:
        """"id_ed25519"."""
        return Path(self.path).name

    def json(self) -> dict:
        return {**asdict(self), "file": self.file,
                "made_on": time.strftime("%b %Y", time.localtime(self.made))}  # "Oct 2026"


def ssh_dir() -> Path:
    return Path.home() / ".ssh"


NOT_KEYS = {"known_hosts", "known_hosts.old", "authorized_keys", "config", "environment"}


def _kind(public: str) -> str:
    """"ed25519" for "ssh-ed25519 AAAA...", "ecdsa" for "ecdsa-sha2-nistp256 ...", "rsa" for "ssh-rsa ..."."""
    kind = public.split(" ", 1)[0]
    return "ed25519" if "ed25519" in kind else "ecdsa" if kind.startswith("ecdsa") else "rsa" if "rsa" in kind else kind


def load(path: str | Path) -> MyKey:
    """A private key you picked yourself. Its public half comes from the .pub next to it, or from the key itself
    when it has no passphrase. ValueError with a plain reason otherwise, and when the .pub isn't one public key
    line (public is only ever a checked line, public_line)."""
    key = Path(path).expanduser()
    if key.suffix == ".pub":  # picked the public half: the private one sits next to it
        key = key.with_suffix("")
    if not key.is_file():
        raise ValueError(t("backend.keys.noPrivateKey", file=key.name))
    pub = key.with_name(key.name + ".pub")
    line = pub.read_text(errors="replace").strip() if pub.is_file() else ""
    if not line:
        from cryptography.hazmat.primitives import serialization as s
        try:
            private = s.load_ssh_private_key(key.read_bytes(), password=None)
        except TypeError as e:
            raise ValueError(t("backend.keys.hasPassphrase", file=key.name)) from e
        except ValueError as e:
            raise ValueError(t("backend.keys.notPrivateKey", file=key.name)) from e
        line = private.public_key().public_bytes(s.Encoding.OpenSSH, s.PublicFormat.OpenSSH).decode()
    checked = public_line(line)
    if not checked:
        raise ValueError(t("backend.servers.badPublicKey", file=pub.name))
    return MyKey(str(key), _kind(checked), checked, key.stat().st_mtime)


def all_keys() -> list[MyKey]:
    """Every key in ~/.ssh with both halves, by file name. Only the .pub files are read: a private key is never
    opened here. A .pub that isn't one public key line is left out."""
    try:
        pubs = sorted(ssh_dir().glob("*.pub"))
    except OSError as e:
        applog.note(f"keys: {ssh_dir()} can't be listed: {type(e).__name__}: {e}")
        return []
    out = []
    for pub in pubs:
        key = pub.with_suffix("")
        if key.name in NOT_KEYS or not key.is_file():
            continue
        try:
            line = pub.read_text(errors="replace").strip()
        except OSError as e:
            applog.note(f"keys: {pub.name} can't be read: {type(e).__name__}: {e}")
            continue
        checked = public_line(line)
        if checked:
            out.append(MyKey(str(key), _kind(checked), checked, key.stat().st_mtime))
        elif line:
            applog.note(f"keys: {pub.name} isn't one public key line: left out")
    return out


def find(chosen: str = "") -> MyKey | None:
    """The key to use: the one you picked, else the first one ssh tries by itself, else any other key in ~/.ssh
    with both halves (Ed25519 first)."""
    if chosen:
        try:
            return load(chosen)
        except (ValueError, OSError) as e:  # moved, deleted, or locked with a passphrase since it was picked
            applog.note(f"keys: the key you picked, {chosen}, can't be used ({type(e).__name__}: {e}): "
                        "looking for another")
    keys = all_keys()
    by_name = {k.file: k for k in keys}
    for name in NAMES:
        if name in by_name:
            return replace(by_name[name], kind=name.removeprefix("id_"))
    others = sorted(keys, key=lambda k: k.kind != "ed25519")
    return others[0] if others else None


def comment() -> str:
    try:
        user = getpass.getuser()
    except (KeyError, OSError):  # quiet: only the key's comment, where a stand-in name does as well
        user = "me"
    return f"{user}@{socket.gethostname().split('.')[0]} (HPC Hub)"


def _write_new(path: Path, data: bytes, mode: int = 0o600) -> None:
    """data as a new file, whole or not at all: a full disk left an empty key, which was then taken for yours.
    FileExistsError when something is there already, which stays as it is (an empty file isn't a key: it goes)."""
    if path.is_file() and not path.is_symlink() and path.stat().st_size == 0:
        path.unlink()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        path.unlink()  # O_EXCL: made here
        raise


def create(name: str = "id_ed25519") -> MyKey:
    """An Ed25519 key in ~/.ssh/<name>. FileExistsError if one is there: yours is never replaced."""
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name.startswith("."):
        raise ValueError(t("backend.keys.notPrivateKey", file=name))
    folder = ssh_dir()
    folder.mkdir(mode=0o700, exist_ok=True)
    key, pub = folder / name, folder / f"{name}.pub"
    if pub.exists() and pub.stat().st_size:
        raise FileExistsError(t("backend.keys.thereAlready", file=str(pub)))
    made = Ed25519PrivateKey.generate()
    line = made.public_key().public_bytes(s.Encoding.OpenSSH, s.PublicFormat.OpenSSH).decode() + " " + comment()
    _write_new(key, made.private_bytes(s.Encoding.PEM, s.PrivateFormat.OpenSSH, s.NoEncryption()))
    try:
        _write_new(pub, f"{line}\n".encode(), 0o644)
    except OSError:
        key.unlink()  # made just above, and nobody has it: the next try makes a whole pair
        raise
    return MyKey(str(key), "ed25519", line, key.stat().st_mtime)


def adopt(path: str | Path) -> Path:
    """A private key picked from a temporary copy (the phone's file picker), kept in ~/.ssh: only a real key, 0600,
    never over another file. The temporary copy goes."""
    source = Path(path).expanduser()
    load(source)  # not a key: ValueError with the reason
    folder = ssh_dir()
    folder.mkdir(mode=0o700, exist_ok=True)
    target, n = folder / source.name, 1
    while target.exists() or target.with_name(target.name + ".pub").exists():
        target, n = folder / f"{source.name}-{n}", n + 1
    _write_new(target, source.read_bytes())
    source.unlink(missing_ok=True)
    return target


def test_argv(key: MyKey, user: str, host: str, port: int = 22, command: str = "true") -> list[str]:
    """ssh with only this key and no prompts, verbose so the answer says how far the login got. command: what runs
    once it is in (a server's Check reads the machine with machine.PROBE). A supported cluster's host keys are the
    ones HPC Hub came with, as when it connects."""
    from .ssh import known_hosts_option
    return ["ssh", "-v", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-i", key.path,
            "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=yes", *known_hosts_option(host, port),
            "-o", "PreferredAuthentications=publickey",
            "-p", str(port), "-l", user, "--", host, command]


def probe_argv(key: MyKey, user: str, host: str, port: int = 22) -> list[str]:
    """test_argv that reads the machine (its system, cores, memory, GPUs, Slurm) once the key is in."""
    from .machine import PROBE
    return test_argv(key, user, host, port, PROBE)


# what the sign-in test found, by reason: its words in hpc_hub/locales/en.json (the app shows them by reason too)
TEST = {"ok": "clusters.login.test.ok", "not_yet": "clusters.login.test.notYet", "no_vpn": "clusters.login.test.noVpn",
        "unreachable": "clusters.login.test.unreachable", "host_key": "clusters.login.test.hostKey",
        "new_key": "clusters.login.test.newKey",
        "unfinished": "clusters.login.test.unfinished", "no_ssh": "clusters.login.test.noSsh"}


@dataclass
class Result:
    reason: str  # a key of TEST: ok, not_yet, no_vpn, unreachable, host_key, new_key, unfinished, no_ssh
    who: str = ""  # "Yale", for the sentence
    last: str = ""  # ssh's last words, for "unfinished"
    output: str = ""  # what the command printed (test's command), never in json()
    code: int | None = None  # the command's exit code, when it ran

    @property
    def ok(self) -> bool:
        return self.reason == "ok"

    @property
    def kind(self) -> str:
        """"ok", "wait" (the key isn't known yet) or "error": the banner's color."""
        return "ok" if self.ok else "wait" if self.reason == "not_yet" else "error"

    @property
    def text(self) -> str:
        said = t(TEST[self.reason], who=self.who, last=self.last)
        return said if said == said.strip() else said.strip()  # "That didn't finish:" with nothing after it

    def json(self) -> dict:
        return {"ok": self.ok, "text": self.text, "kind": self.kind, "reason": self.reason, "last": self.last}


UNREACHABLE = re.compile(r"Could not resolve hostname|Connection timed out|No route to host|Network is unreachable|"
                         r"Connection refused|Operation timed out|connect to host .* port \d+:")


def verdict(output: str, code: int, who: str, vpn: bool = False) -> Result:
    """What ssh -v said, as a reason. who: "Yale"; vpn: the cluster sits behind a VPN."""
    if code == 0 or re.search(r'Authenticated using "publickey" with partial success|Partial publickey|'
                              r'Authenticated to .* using "publickey"|Authentication succeeded \(publickey\)', output):
        return Result("ok", who)  # partial success: the key is in, Duo comes next
    if UNREACHABLE.search(output):
        return Result("no_vpn" if vpn else "unreachable", who)
    if re.search(r"No \S+ host key is known for ", output):  # OpenSSH, told to take known keys only
        return Result("new_key", who)
    if "Host key verification failed" in output or "REMOTE HOST IDENTIFICATION HAS CHANGED" in output:
        return Result("host_key", who)
    if "Permission denied" in output:
        return Result("not_yet", who)
    last = next((line for line in reversed(output.splitlines()) if line and not line.startswith("debug")), "")
    return Result("unfinished", who, last)


def ssh_takes(user: str, host: str) -> bool:
    """Whether this computer's ssh takes the user name: since October 2026 OpenSSH refuses CAMPUS\\jdoe ("remote
    username contains invalid characters"), and Ubuntu's older versions do too. ssh -G connects nowhere."""
    if "\\" not in user:
        return True
    try:
        p = subprocess.run(["ssh", "-G", "-F", "none", "-l", user, "--", host], capture_output=True, text=True,
                           errors="replace", timeout=10, stdin=subprocess.DEVNULL, env=ssh_bridge.clean_env(),
                           **no_window())
    except (OSError, subprocess.TimeoutExpired):  # quiet: no ssh here, which starting it says better
        return True
    return p.returncode == 0


def test(key: MyKey, user: str, host: str, port: int, who: str, vpn: bool = False, command: str = "true") -> Result:
    if not ssh_takes(user, host):
        return Result("no_ssh", who)  # none that can do it: the caller goes on with asyncssh, as Connect does
    try:
        p = subprocess.run(test_argv(key, user, host, port, command), capture_output=True, text=True,
                           errors="replace", timeout=40, stdin=subprocess.DEVNULL, env=ssh_bridge.clean_env(),
                           **no_window())
    except FileNotFoundError:
        return Result("no_ssh", who)
    except subprocess.TimeoutExpired:
        return verdict("Connection timed out", 255, who, vpn)
    return replace(verdict(p.stderr, p.returncode, who, vpn), output=p.stdout, code=p.returncode)


SECOND_STEP = re.compile(r"duo|passcode|one[- ]?time|verification code", re.I)  # asked after the key is taken


def test_asyncssh(key: MyKey, user: str, cfg, command: str = "") -> Result:
    """The same check where there is no ssh program (the phone), through asyncssh. Nothing asked is answered: a
    cluster that goes on to its second step (Duo) has taken the key. command: run once it is in (a server's Check),
    its output and exit code in the result."""
    try:
        from . import ssh_async
    except ImportError:
        return Result("no_ssh", cfg.who)
    asked: list[str] = []

    def ask(prompt: str) -> None:
        asked.append(prompt)
    master = ssh_async.AsyncSshMaster(replace(cfg, ssh_key=key.path), user, {}, lambda _: None, ask)
    try:
        master.start(timeout=30)
    except ssh_async.SshError as e:
        if SECOND_STEP.search(" ".join(asked)):
            return Result("ok", cfg.who)
        if master._unknown:
            return Result("new_key", cfg.who)
        if "Host key verification failed" in str(e) and not master._reached:  # a jump host's key, not the cluster's
            return Result("unfinished", cfg.who, str(e))
        return verdict(str(e).replace("SSH login timed out", "Connection timed out"), 255, cfg.who, cfg.vpn.enabled)
    try:
        if not command:
            return Result("ok", cfg.who)
        try:
            res = master.on_login(command, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            return Result("unfinished", cfg.who, f"{type(e).__name__}: {e}")
        return Result("ok", cfg.who, output=res.stdout or "", code=res.returncode)
    finally:
        master.stop()
