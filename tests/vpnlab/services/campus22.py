"""login.example.edu as the world outside campus sees it (offcampus22): the campus firewall takes the connection on
port 22 and nothing answers (the campus-check-open-port bug). On the campus DNS the same name is the real sshd.

Modes (POST /ctl/mode on port 8080): silent (accept, never a byte), close (accept, then hang up), late-greet:N (an
SSH greeting after N s, then hang up), junk (a line that isn't SSH), campus (forward to the real login node, as if
the laptop were on campus)."""

import socket
import threading
import time

from common import Handler, env, forever, log, serve

NAME = "campus22"
LOGIN = (env("LAB_LOGIN_IP", "10.20.0.11"), 22)
MODE = {"mode": "silent"}


def pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:  # quiet: either side hung up
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:  # quiet: already closed
                pass


def client(conn: socket.socket) -> None:
    mode = MODE["mode"]
    log(NAME, f"connection ({mode})")
    try:
        if mode == "close":
            return
        if mode == "junk":
            conn.sendall(b"220 campus firewall ready\r\n")
            time.sleep(1)
            return
        if mode.startswith("late-greet:"):
            time.sleep(float(mode.split(":", 1)[1]))
            conn.sendall(b"SSH-2.0-OpenSSH_9.9 late\r\n")
            time.sleep(1)
            return
        if mode == "campus":
            far = socket.create_connection(LOGIN, timeout=10)
            far.settimeout(None)
            threading.Thread(target=pipe, args=(far, conn), daemon=True).start()
            pipe(conn, far)
            return
        conn.settimeout(600)  # silent: hold it open, say nothing
        while conn.recv(4096):
            pass
    except OSError:  # quiet: the client gave up, which is the point
        pass
    finally:
        conn.close()


def listen(port: int = 22) -> None:
    srv = socket.create_server(("0.0.0.0", port), backlog=64)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=client, args=(conn,), daemon=True).start()


class Control(Handler):
    NAME = NAME

    def do_GET(self):
        if self.path_only == "/health":
            return self.send(200, "ok")
        self.send_json({"mode": MODE["mode"]})

    def do_POST(self):
        data = self.json_in()
        if self.path_only == "/ctl/mode":
            MODE["mode"] = str(data.get("mode") or "silent")
        elif self.path_only == "/ctl/reset":
            MODE["mode"] = "silent"
        self.send_json({"ok": True, "mode": MODE["mode"]})


def main() -> None:
    serve(Control, int(env("LAB_CTL_PORT", "8080")))
    threading.Thread(target=listen, daemon=True).start()
    forever()


if __name__ == "__main__":
    main()
