"""What a command run over plain ssh prints comes back as it printed it: a carriage return in a file name (git's -z
output has names unquoted) stays a carriage return, as on the fast shell."""
import sys

from hpc_hub.core import config, ssh


def _printing(monkeypatch, data: bytes):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    code = f"import sys; sys.stdout.buffer.write({data!r}); sys.stderr.buffer.write({data!r})"
    monkeypatch.setattr(m, "argv", lambda command=None, tty=False: [sys.executable, "-c", code])
    return m


def test_a_carriage_return_in_the_output_comes_back_as_it_is(monkeypatch):
    data = b"cr\rname.tex\0crlf\r\nname.tex\0"
    res = _printing(monkeypatch, data)._run_plain("git status --porcelain -z", 30)
    assert res.returncode == 0 and res.stdout == data.decode() and res.stderr == data.decode()


def test_bytes_that_are_not_utf8_come_back_replaced_not_failing(monkeypatch):
    res = _printing(monkeypatch, b"caf\xe9\r\n")._run_plain("ls", 30)
    assert res.stdout == "caf\ufffd\r\n"
