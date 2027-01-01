"""known_hosts read as OpenSSH reads it (its hostfile.c and match.c), for the logins that go through asyncssh.

asyncssh has a reader of its own, with other rules: a name with a "/" is a network or an error, one line it can't read
fails the whole file, and lines end at more than a newline. The same file must mean the same in both, so here the lines
are matched for the name that is looked up, byte by byte as in OpenSSH, and asyncssh only gets the keys that came out.
Where OpenSSH skips a line, it is skipped here too."""

import base64
import binascii
import functools
import hashlib
import hmac
import os

import asyncssh

REVOKED, AUTHORITY = b"@revoked", b"@cert-authority"
LONGEST = 1023  # bytes: OpenSSH takes a list with a longer name in it as matching nothing
SPACES = b" \t"


def wildcard(name: bytes, pattern: bytes) -> bool:
    """Whether pattern stands for name. "*" and "?" are the only signs in it. Never slow, whatever is in the file."""
    at = p = 0
    star, began = -1, 0
    while at < len(name):
        if p < len(pattern) and pattern[p:p + 1] == b"*":
            star, began, p = p, at, p + 1
        elif p < len(pattern) and pattern[p:p + 1] in (b"?", name[at:at + 1]):
            at, p = at + 1, p + 1
        elif star >= 0:  # the last "*" takes one more
            began += 1
            at, p = began, star + 1
        else:
            return False
    return not pattern[p:].strip(b"*")


def listed(name: bytes, names: bytes) -> bool:
    """Whether a line's list of names, in lower case, stands for name: one "!" name that fits ends it with no."""
    found = False
    for pattern in names.split(b","):
        no = pattern.startswith(b"!")
        pattern = pattern[no:]
        if len(pattern) >= LONGEST:
            return False
        if wildcard(name, pattern):
            if no:
                return False
            found = True
    return found


def _decoded(text: bytes) -> bytes | None:
    try:
        return base64.b64decode(text.translate(None, b"\r\n\v\f"), validate=True)
    except binascii.Error:  # quiet: the caller skips such a line
        return None


def _hash(salt: bytes, digest: bytes) -> bytes:
    return b"|1|" + base64.b64encode(salt) + b"|" + base64.b64encode(digest)


def hashed(name: bytes, salt: bytes) -> bytes:
    """name as ssh-keygen -H writes it."""
    return _hash(salt, hmac.digest(salt, name, "sha1"))


def _key(text: bytes) -> asyncssh.SSHKey | None:
    """The key that stands behind a line's names, None when it is no key OpenSSH would take."""
    kind, _, rest = text.partition(b" ")
    blob = _decoded(rest.lstrip(b" ").partition(b" ")[0])
    if not blob:
        return None
    try:
        key = asyncssh.import_public_key(kind + b" " + base64.b64encode(blob))
    except (asyncssh.KeyImportError, ValueError):  # quiet: skipped, as in OpenSSH
        return None
    return key if key.algorithm == kind and key.public_data == blob else None


class File:
    """One known_hosts file's lines."""

    def __init__(self, data: bytes):
        self.bad = 0  # lines that say nothing
        self._plain: dict[bytes, list] = {}  # name -> its lines, for the lines without wildcards
        self._lists: list[tuple] = []  # (names, line)
        self._hashes: list[tuple] = []  # (salt, hash, line)
        self._found: dict[bytes, list] = {}
        self._keys: dict[bytes, asyncssh.SSHKey | None] = {}
        for raw in data.split(b"\n"):
            line = raw.partition(b"\0")[0].lstrip(SPACES)
            # an empty line that Windows wrote says nothing, and nothing is wrong with it
            if line.rstrip(b"\r") and not line.startswith(b"#") and not self._add(line):
                self.bad += 1

    def _add(self, line: bytes) -> bool:
        marker = b""
        if line.startswith(b"@"):
            # OpenSSH ends a marker at the line's first space, at a tab only when there is none. A revoked key counts
            # here either way
            marker, _, line = line.partition(b" " if b" " in line and not line.startswith(REVOKED + b"\t") else b"\t")
            line = line.lstrip(SPACES)
            if marker not in (REVOKED, AUTHORITY) or line.startswith(b"@"):
                return False
        names, _, key = line.replace(b"\t", b" ").partition(b" ")
        key = key.lstrip(b" ")
        if not key or key.startswith(b"#"):
            return False
        entry = (marker, key)
        if names.startswith(b"|"):  # one name, hashed; it never stands in a list
            parts = names.split(b"|")
            salt = _decoded(parts[2]) if len(parts) > 3 and parts[1] == b"1" else None
            if salt is None or len(salt) != hashlib.sha1().digest_size:
                return False
            digest = _decoded(parts[3])
            if digest and _hash(salt, digest) == names:  # written any other way it stands for no name, as in OpenSSH
                self._hashes.append((salt, digest, entry))
        elif any(sign in names for sign in (b"*", b"?", b"!")) or len(names) >= LONGEST:
            self._lists.append((names.lower(), entry))
        else:
            for name in set(names.lower().split(b",")):
                self._plain.setdefault(name, []).append(entry)
        return True

    def lines(self, name: bytes) -> list[tuple[bytes, asyncssh.SSHKey]]:
        """(marker, key) of each line that stands for name."""
        if name not in self._found:
            entries = [*self._plain.get(name, ()), *(entry for names, entry in self._lists if listed(name, names)),
                       *(entry for salt, digest, entry in self._hashes
                         if hmac.digest(salt, name, "sha1") == digest)]
            for _, text in entries:
                if text not in self._keys:
                    self._keys[text] = _key(text)
            self._found[name] = [(marker, self._keys[text]) for marker, text in entries if self._keys[text]]
        return self._found[name]


# the same bytes are taken apart once: a login looks them up twice or more, and once on the loop of all connections
read = functools.lru_cache(maxsize=8)(File)


def form(host: str, port: int | None) -> bytes:
    """host as a line names it. bytes.lower() leaves everything but A to Z alone, as OpenSSH does."""
    return (f"[{host}]:{port}" if port and port != 22 else host).encode("utf-8", "surrogateescape").lower()


class Known:
    """What these files know. match is what asyncssh asks (its known_hosts option takes such a function)."""

    def __init__(self, files: list[File]):
        self.files = files

    def _lines(self, *names: bytes) -> tuple[list, list, list]:
        found = [line for file in self.files for name in names if name for line in file.lines(name)]
        return tuple([key for marker, key in found if marker == wanted] for wanted in (b"", AUTHORITY, REVOKED))

    def match(self, host: str, addr: str = "", port: int | None = None) -> tuple[list, list, list]:
        """The host's keys, its certificate authorities, and the revoked keys. OpenSSH doesn't look the address up
        unless told to; here it can only make a host known that by its name isn't, and more keys revoked. What is known
        without a port counts for another port when nothing is known for that one, as in asyncssh."""
        ports = [port, None] if port and port != 22 else [None]
        revoked = []
        for each in ports:
            keys, authorities, no = self._lines(form(host, each) if host else b"")
            by_address = self._lines(form(addr, each) if addr else b"")
            revoked += [*no, *by_address[2]]
            if not (keys or authorities):
                keys, authorities, _ = by_address
            if keys or authorities:
                break
        return keys, authorities, revoked

    def exactly(self, host: str, port: int | None) -> tuple[list, list, list]:
        """As match, from the lines for this name on this port alone."""
        return self._lines(form(host, port))

    def only(self, host: str, port: int | None) -> bytes:
        """known_hosts lines with what is known of this host and nothing else: hashed, so they stand for exactly this
        name, whatever is in it."""
        name = hashed(form(host, port), os.urandom(hashlib.sha1().digest_size))
        keys = self.match(host, "", port)
        return b"".join(b" ".join(filter(None, (marker, name, b" ".join(key.export_public_key().split()[:2])))) + b"\n"
                        for marker, found in zip((b"", AUTHORITY, REVOKED), keys, strict=True) for key in found)
