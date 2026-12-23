"""What wakes a thread that waits in recv on a socket of its own process, on this system. Prints only."""
import itertools
import socket
import sys
import threading
import time


def pair():
    srv = socket.create_server(("127.0.0.1", 0))
    a = socket.create_connection(srv.getsockname())
    b = srv.accept()[0]
    srv.close()
    return a, b


print(sys.version, sys.platform, flush=True)
for timeout, before, act in itertools.product((6, None), ("nothing", "we ended our side"),
                                              ("shutdown", "close")):
    ours, theirs = pair()
    ours.settimeout(timeout)
    if before == "we ended our side":
        ours.shutdown(socket.SHUT_WR)
    said = []

    def wait(ours=ours, said=said):
        try:
            got = ours.recv(10)
            said.append((time.monotonic(), repr(got)))
        except OSError as e:
            said.append((time.monotonic(), repr(e)))
    t = threading.Thread(target=wait, daemon=True)
    t.start()
    time.sleep(0.5)
    began, error = time.monotonic(), "ok"
    try:
        ours.shutdown(socket.SHUT_RDWR) if act == "shutdown" else ours.close()
    except OSError as e:
        error = repr(e)
    t.join(8)
    print(f"timeout={timeout!s:5} before: {before:18} {act:8} -> {error}; woke: "
          + (f"after {said[0][0] - began:.2f} s, {said[0][1]}" if said else "NOT within 8 s"), flush=True)
    theirs.close()
