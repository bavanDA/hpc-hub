"""Small real servers on this computer, for tests of the checks that decide who answered: an SSH server, one that
says nothing, hangs up or resets, a VPN server with a certificate, a Wi-Fi's sign-in page."""

import datetime
import socket
import ssl
import struct
import sys
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

LINGER_NONE = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)  # close() then resets the connection


def _pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


class Authority:
    """A made-up certificate authority. A test trusts it with SSL_CERT_FILE. folder: where its files go."""

    def __init__(self, folder: Path) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "made-up authority")])
        self.folder = folder
        folder.mkdir(exist_ok=True)
        self.cert = self._sign(self.name, self.key, x509.BasicConstraints(ca=True, path_length=None))

    def _sign(self, name: x509.Name, key: ec.EllipticCurvePrivateKey, basic: x509.BasicConstraints,
              host: str = "") -> x509.Certificate:
        now = datetime.datetime.now(datetime.timezone.utc)
        ours = self.key.public_key()
        usage = x509.KeyUsage(digital_signature=True, key_cert_sign=basic.ca, crl_sign=basic.ca,
                              content_commitment=False, key_encipherment=False, data_encipherment=False,
                              key_agreement=False, encipher_only=False, decipher_only=False)
        b = (x509.CertificateBuilder().subject_name(name).issuer_name(self.name).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=2)).add_extension(basic, critical=True)
             .add_extension(usage, critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ours), critical=False))
        if host:
            b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        return b.sign(self.key, hashes.SHA256())

    def file(self) -> Path:
        path = self.folder / "ca.pem"
        path.write_bytes(self.cert.public_bytes(serialization.Encoding.PEM))
        return path

    def context(self, host: str) -> ssl.SSLContext:
        """A server's TLS, with a certificate of this authority for `host`."""
        key = ec.generate_private_key(ec.SECP256R1())
        cert = self._sign(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]), key,
                          x509.BasicConstraints(ca=False, path_length=None), host)
        path = self.folder / f"{host}.pem"
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + _pem(key))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(path)
        return ctx


class Server:
    """Listens on 127.0.0.1. `does`, which can change at any time: greet (an SSH server's hello), http, close, reset,
    hold (takes the connection and says nothing), tls (with the context `tls`)."""

    def __init__(self, does: str, tls: ssl.SSLContext | None = None) -> None:
        self.does, self.tls = does, tls
        self._held: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:  # closed
                return
            threading.Thread(target=self._serve, args=(conn, self.does), daemon=True).start()

    def _serve(self, conn: socket.socket, does: str) -> None:
        try:
            if does == "hold":
                self._held.append(conn)
                return
            if does == "tls":
                conn.settimeout(5)
                with self.tls.wrap_socket(conn, server_side=True) as s:
                    s.recv(1)
                return
            if does == "greet":
                conn.sendall(b"SSH-2.0-made-up\r\n")
            elif does == "http":
                conn.sendall(b"HTTP/1.1 302 Found\r\nLocation: http://wifi.example.net/\r\n\r\n")
            elif does == "reset":
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, LINGER_NONE)
            conn.close()
        except OSError:  # the other side hung up first
            conn.close()

    def close(self) -> None:
        try:
            self._listener.shutdown(socket.SHUT_RDWR)  # wakes accept() on Linux
        except OSError:
            pass
        self._listener.close()
        for conn in self._held:
            conn.close()

