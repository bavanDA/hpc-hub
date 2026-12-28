"""Stands in for `ssh host command` and `scp` when the login is an asyncssh connection (every system): it runs the
command on that connection through a loopback socket. Stdlib only, since it runs as its own process.

Wire: a JSON line {"token", "op", "args"}, then frames of a kind byte, a 4-byte big-endian length and the data:
i (stdin), c (stdin ended) one way; o (stdout), e (stderr), x (exit code) the other. The token comes through the
environment, never the command line, and is one of its own (one_time): it works for one connection within
ONE_TIME_S.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import struct
import sys
import threading
import time
from pathlib import Path

TOKEN_ENV = "HPC_HUB_SSH_BRIDGE"
KEEPER_TOKEN_ENV = "HPC_HUB_SSH_KEEPER_TOKEN"
_SECRET_ENVS = (TOKEN_ENV, KEEPER_TOKEN_ENV)
FLAG = "--ssh-bridge"
HEAD = struct.Struct(">cI")
CHUNK = 65536


_tokens: dict[int, str] = {}  # bridge port -> its token; never in os.environ, so no other child inherits one
_one_time: set[int] = set()  # ports whose bridge takes one-time tokens (an older keeper's takes only its own)
ONE_TIME_S = 120  # a bridge process connects as it starts; its token is no good after this


def one_time(token: str, now: float | None = None) -> str:
    """A token for one bridge process: "<nonce>.<until>.<mac>", the mac keyed with the bridge's own token."""
    nonce, until = secrets.token_hex(16), int((time.time() if now is None else now) + ONE_TIME_S)
    mac = hmac.new(token.encode(), f"{nonce}.{until}".encode(), hashlib.sha256).hexdigest()
    return f"{nonce}.{until}.{mac}"


_HEX32, _HEX64 = re.compile(r"[0-9a-f]{32}"), re.compile(r"[0-9a-f]{64}")


class OneTime:
    """The bridge's check of the tokens bridge processes bring: made with its token, not used before, in time."""

    def __init__(self, token: str):
        self.token = token
        self._used: dict[str, int] = {}  # nonce -> until, kept until then
        self._lock = threading.Lock()

    def __call__(self, got: bytes) -> bool:
        try:
            nonce, until_s, mac = got.decode("ascii").split(".")
        except ValueError:  # quiet: not one of ours (UnicodeDecodeError is one): refused
            return False
        if not (_HEX32.fullmatch(nonce) and until_s.isdigit() and until_s.isascii() and _HEX64.fullmatch(mac)):
            return False  # only the form one_time() makes: no spaces, signs or underscores int() would take
        until = int(until_s)
        want = hmac.new(self.token.encode(), f"{nonce}.{until}".encode(), hashlib.sha256).hexdigest()
        now = time.time()
        if not hmac.compare_digest(mac.encode(), want.encode()) or not now <= until <= now + ONE_TIME_S + 5:
            return False
        with self._lock:
            self._used = {n: u for n, u in self._used.items() if u >= now}
            if nonce in self._used:
                return False
            self._used[nonce] = until
        return True


def clean_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for any child process that is NOT ssh_bridge: strips SSH bridge and keeper tokens so spawned apps
    (VS Code, browsers, VPN helpers, openers, the keeper itself) can never inherit them. HPC_HUB_QUICKFIX_PY stays:
    the keeper and the bridge run the same quick fix as the backend, and it only says where the fix is kept; each
    process checks the signed zip there itself (core/fixload.py)."""
    src = os.environ if base is None else base
    return {k: v for k, v in src.items() if k not in _SECRET_ENVS}


def register(port: int, token: str, takes_one_time: bool = True) -> None:
    """The token of the bridge listening on port (ssh_async in this process, or the SSH keeper's). takes_one_time:
    that bridge takes one_time tokens (an SSH keeper from before them says so by not saying it)."""
    if port and token:
        _tokens[int(port)] = token
        (_one_time.add if takes_one_time else _one_time.discard)(int(port))


def forget(port: int) -> None:
    _tokens.pop(int(port or 0), None)
    _one_time.discard(int(port or 0))


def bridge_port(argv: list[str]) -> int | None:
    """The port an argv() command line goes to; None for any other program (OpenSSH's ssh or scp)."""
    if len(argv) > 2 and argv[1] == FLAG:
        rest = argv[2:]
    elif len(argv) > 3 and argv[1] == "-I" and Path(argv[2]).name == "ssh_bridge.py":
        rest = argv[3:]
    else:
        return None
    return int(rest[0]) if rest and rest[0].isdigit() else None


def env_for(argv: list[str], base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment to start argv with: clean_env(), plus the bridge's token when argv is the bridge. The token
    goes only to the bridge process that needs it (2026-12-17 review: in os.environ every program HPC Hub started,
    an AI agent's tools included, could read it and run commands on the cluster)."""
    env = clean_env(base)
    port = bridge_port(argv)
    if port is not None and (token := _tokens.get(port)):
        env[TOKEN_ENV] = one_time(token) if port in _one_time else token
    return env


def frame(kind: bytes, data: bytes = b"") -> bytes:
    return HEAD.pack(kind, len(data)) + data


def argv(port: int, *args: str) -> list[str]:
    """Command line that runs args ("exec", command / "copy", src, dst) through the backend on port."""
    if getattr(sys, "frozen", False):
        return [sys.executable, FLAG, str(port), *args]
    return [sys.executable, "-I", str(Path(__file__).resolve()), str(port), *args]


def _pump_stdin(sock: socket.socket) -> None:
    try:
        while chunk := os.read(0, CHUNK):
            sock.sendall(frame(b"i", chunk))
    except OSError:  # quiet: our input or the backend went away; the end below still goes if it can
        pass
    try:
        sock.sendall(frame(b"c"))
    except OSError:  # quiet: the backend went away, and the main loop says so
        pass


def main(args: list[str]) -> int:
    err = sys.stderr.buffer
    if len(args) < 2 or not args[0].isdigit():
        err.write(b"usage: ssh_bridge.py PORT exec COMMAND | PORT copy SRC DST\n")
        return 2
    port, op, rest = int(args[0]), args[1], args[2:]
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    except OSError as e:  # said to the program that ran us (this file runs alone: no HPC Hub log here)
        err.write(f"Not connected to the cluster ({type(e).__name__}: {e})\n".encode())
        return 255
    with sock:
        sock.settimeout(None)
        header = {"token": os.environ.get(TOKEN_ENV, ""), "op": op, "args": rest}
        try:
            sock.sendall(json.dumps(header).encode() + b"\n")
        except OSError:  # quiet: the backend closed already; what it said, or that it broke, is said below
            pass
        if op in ("exec", "get"):  # get: anything there stops it
            threading.Thread(target=_pump_stdin, args=(sock,), daemon=True).start()
        out, reader = sys.stdout.buffer, sock.makefile("rb")
        while True:
            try:
                if len(head := reader.read(HEAD.size)) < HEAD.size:
                    break
                kind, size = HEAD.unpack(head)
                data = reader.read(size)
            except OSError:  # quiet: the backend went away: said below
                break
            try:
                if kind == b"o":
                    out.write(data)
                    out.flush()
                elif kind == b"e":
                    err.write(data)
                    err.flush()
                elif kind == b"x":
                    return int(data or b"255")
            except OSError:  # quiet: our reader went away (a closed pipe); 255 says so
                return 255
    err.write(b"connection to the cluster broke\n")
    return 255


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
