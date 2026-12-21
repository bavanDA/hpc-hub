"""The phone's SSH key: made on the desktop, saved on the phone, added once to the cluster."""

import os
import shutil
import stat
import subprocess

from hpc_hub.core import ssh_keys


def test_saved_key_matches_its_public_line(monkeypatch, tmp_path):
    monkeypatch.setattr(ssh_keys.Path, "home", lambda: tmp_path)
    seed = ssh_keys.new()
    line = ssh_keys.public_line(seed)
    assert line.startswith("ssh-ed25519 ") and line.endswith(" " + ssh_keys.COMMENT)
    ssh_keys.save(seed)
    key = ssh_keys.key_path()
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert key.read_text().startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert key.with_name("id_ed25519.pub").read_text().strip() == line
    ssh_keys.save(ssh_keys.new())  # a new code replaces it
    assert key.with_name("id_ed25519.pub").read_text().strip() != line


def test_authorize_replaces_the_last_phone_key(tmp_path):
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAmine jdoe@laptop\nssh-ed25519 AAAAold hpc-hub-phone")  # no last newline

    def run(line):
        subprocess.run(["sh", "-c", ssh_keys.authorize_command(line)], env={"HOME": str(tmp_path)}, check=True)

    run("ssh-ed25519 AAAAnew hpc-hub-phone")
    assert keys.read_text() == ("ssh-ed25519 AAAAmine jdoe@laptop\n"
                                f"{ssh_keys.OPTIONS} ssh-ed25519 AAAAnew hpc-hub-phone\n")
    run("ssh-ed25519 AAAAnew hpc-hub-phone")
    assert keys.read_text().count("hpc-hub-phone") == 1
    assert not (tmp_path / ".ssh" / "authorized_keys.hpchub").exists()


def test_the_phone_key_gets_only_what_the_phone_uses(tmp_path):
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAmine jdoe@laptop\nrestrict,pty ssh-ed25519 AAAAold hpc-hub-phone\n")
    line = ssh_keys.public_line(ssh_keys.new())
    subprocess.run(["sh", "-c", ssh_keys.authorize_command(line)], env={"HOME": str(tmp_path)}, check=True)
    lines = keys.read_text().splitlines()
    assert lines == ["ssh-ed25519 AAAAmine jdoe@laptop", f"{ssh_keys.OPTIONS} {line}"]
    assert ssh_keys.OPTIONS == "restrict,pty,port-forwarding"  # terminals, commands, VS Code's and links' forwards
    if shutil.which("ssh-keygen"):  # OpenSSH reads the line, options and all
        only = tmp_path / "phone"
        only.write_text(lines[1] + "\n")
        out = subprocess.run(["ssh-keygen", "-lf", str(only)], capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout.rstrip().endswith("hpc-hub-phone (ED25519)"), out


def test_a_phone_key_added_without_its_limits_gets_them_and_nothing_else_changes(tmp_path):
    keys = tmp_path / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text("ssh-ed25519 AAAAmine jdoe@laptop\nssh-ed25519 AAAA/old+key= hpc-hub-phone\n"
                    "ssh-rsa AAAAother jdoe@desk")
    keys.chmod(0o600)

    def run():
        subprocess.run(["sh", "-c", ssh_keys.restrict_command()], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                       check=True)
    run()
    assert keys.read_text().splitlines() == ["ssh-ed25519 AAAAmine jdoe@laptop",
                                             f"{ssh_keys.OPTIONS} ssh-ed25519 AAAA/old+key= hpc-hub-phone",
                                             "ssh-rsa AAAAother jdoe@desk"]
    if os.name != "nt":  # the file keeps its own mode (Windows: no such modes)
        assert stat.S_IMODE(keys.stat().st_mode) == 0o600
    before = keys.read_text()
    run()  # already limited: the same file
    assert keys.read_text() == before and not (tmp_path / ".ssh" / "authorized_keys.hpchub").exists()


def test_limiting_the_phone_key_leaves_a_file_without_one_alone(tmp_path):
    subprocess.run(["sh", "-c", ssh_keys.restrict_command()], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                   check=True)
    assert not (tmp_path / ".ssh").exists()
