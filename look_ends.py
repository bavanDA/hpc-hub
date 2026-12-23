"""What ends a wait on a socket of this process, on this system. Prints only."""
import socket
import sys
import threading
import time


def pair():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        a = socket.create_connection(srv.getsockname())
        return a, srv.accept()[0]


def look(name, wait, *steps):
    """wait in a thread; then each (what it is, do it), and whether the wait has ended 2 s later."""
    said = []

    def run():
        try:
            got = repr(wait())
        except OSError as e:
            got = repr(e)
        said.append((time.monotonic(), got))
    threading.Thread(target=run, daemon=True).start()
    time.sleep(0.5)
    print(name, flush=True)
    for what, act in steps:
        began, error = time.monotonic(), "ok"
        try:
            act()
        except OSError as e:
            error = repr(e)
        end = began + 2
        while not said and time.monotonic() < end:
            time.sleep(0.01)
        print(f"    {what} -> {error}; "
              + (f"ended after {said[0][0] - began:.2f} s: {said[0][1]}" if said else "still waits 2 s later"), flush=True)
        if said:
            return


print(sys.version, sys.platform, flush=True)
RDWR, RD, WR = socket.SHUT_RDWR, socket.SHUT_RD, socket.SHUT_WR

srv = socket.create_server(("127.0.0.1", 0))
look("accept", srv.accept, ("shutdown", lambda: srv.shutdown(RDWR)), ("close", srv.close))

for last, act in (("the other side closes", lambda s: s.close()),
                  ("the other side ends its sending", lambda s: s.shutdown(WR)),
                  ("the other side sends", lambda s: s.sendall(b"more"))):
    ours, theirs = pair()
    look("recv, as the desktop's viewer", lambda s=ours: s.recv(10),
         ("shutdown", lambda s=ours: s.shutdown(RDWR)), (last, lambda s=theirs, act=act: act(s)))
    ours, theirs = pair()
    look("recv, as the VPN helper", lambda s=ours: s.recv(10),
         ("shutdown of sending, then of reading", lambda s=ours: (s.shutdown(WR), s.shutdown(RD))),
         (last, lambda s=theirs, act=act: act(s)))
    ours, theirs = pair()
    reader = ours.makefile("rb")
    look("a reader made from the socket, as a terminal", lambda r=reader: r.read(5),
         ("shutdown, then close of the socket", lambda s=ours: (s.shutdown(RDWR), s.close())),
         (last, lambda s=theirs, act=act: act(s)))
