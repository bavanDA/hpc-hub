import io
import json
import os
import socket
import struct
import sys
import threading

from hpc_hub.core import ssh_bridge


class Std:
    def __init__(self):
        self.buffer = io.BytesIO()


def _streams(monkeypatch):
    out, err = Std(), Std()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    return out.buffer, err.buffer


def _backend(frames: list[bytes]) -> tuple[int, dict]:
    """A one-shot backend on a free port: reads the header, sends frames, closes."""
    server = socket.create_server(("127.0.0.1", 0))
    got = {}

    def serve():
        conn, _ = server.accept()
        with conn, server:
            got["header"] = json.loads(conn.makefile("rb").readline())
            conn.sendall(b"".join(frames))

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1], got


def test_copy_passes_output_and_the_exit_code(monkeypatch):
    out, err = _streams(monkeypatch)
    monkeypatch.setenv(ssh_bridge.TOKEN_ENV, "s3cret")
    port, got = _backend([ssh_bridge.frame(b"o", b"done\n"), ssh_bridge.frame(b"e", b"warn\n"),
                          ssh_bridge.frame(b"x", b"3")])
    assert ssh_bridge.main([str(port), "copy", "a", ":b"]) == 3
    assert got["header"] == {"token": "s3cret", "op": "copy", "args": ["a", ":b"]}
    assert out.getvalue() == b"done\n" and err.getvalue() == b"warn\n"


def test_a_backend_that_hangs_up_is_a_broken_connection(monkeypatch):
    _, err = _streams(monkeypatch)
    port, _ = _backend([ssh_bridge.frame(b"o", b"partial")])
    assert ssh_bridge.main([str(port), "copy", "a", "b"]) == 255
    assert b"broke" in err.getvalue()


def test_a_backend_that_resets_the_connection_is_a_broken_connection_too(monkeypatch):
    """It ended with 255 and not a word before."""
    _, err = _streams(monkeypatch)
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = server.accept()
        with conn, server:
            conn.makefile("rb").readline()
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
    threading.Thread(target=serve, daemon=True).start()
    assert ssh_bridge.main([str(server.getsockname()[1]), "copy", "a", "b"]) == 255
    assert b"broke" in err.getvalue()


def test_what_the_backend_said_is_shown_though_the_request_could_not_be_sent(monkeypatch):
    _, err = _streams(monkeypatch)

    class Closed(socket.socket):
        def sendall(self, *_a):
            raise ConnectionResetError("closed at the other end")
    mine, theirs = socket.socketpair()
    with theirs:
        theirs.sendall(ssh_bridge.frame(b"e", b"open it again\n") + ssh_bridge.frame(b"x", b"7"))
        monkeypatch.setattr(ssh_bridge.socket, "create_connection",
                            lambda *_a, **_k: Closed(mine.family, mine.type, mine.proto, fileno=mine.detach()))
        assert ssh_bridge.main(["1", "copy", "a", "b"]) == 7
    assert err.getvalue() == b"open it again\n"


def test_usage_and_no_backend(monkeypatch):
    _, err = _streams(monkeypatch)
    assert ssh_bridge.main(["exec"]) == 2 and b"usage" in err.getvalue()
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    assert ssh_bridge.main([str(port), "exec", "true"]) == 255 and b"Not connected" in err.getvalue()


def test_argv_runs_this_file_alone():
    argv = ssh_bridge.argv(4000, "exec", "ls")
    assert argv[1] == "-I" and argv[2].endswith("ssh_bridge.py") and argv[3:] == ["4000", "exec", "ls"]


def test_a_one_time_token_is_taken_only_in_the_form_it_is_made():
    token = "b" * 64
    check = ssh_bridge.OneTime(token)
    good = ssh_bridge.one_time(token)
    nonce, until, mac = good.split(".")
    for bad in (f"{nonce}. {until}.{mac}", f"{nonce}.{until} .{mac}", f"{nonce}.+{until}.{mac}",
                f"{nonce}.{until}_0.{mac}", f"{nonce}.{until}.{mac.upper()}", f"x{nonce}.{until}.{mac}"):
        assert not check(bad.encode()), bad
    assert check(good.encode()) and not check(good.encode())
