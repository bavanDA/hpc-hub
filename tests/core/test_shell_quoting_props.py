"""Folder names, paths and program names put into the cluster's shell, over many random names (fixed seeds), run for
real in the local bash: each lands where it names and nothing in a name ever runs."""

import random
import shlex
import subprocess

import pytest

from hpc_hub.core import config, remote
from hpc_hub.core.ssh import SshMaster, scp_path
from tests.helpers import SHELL_CHARS, LocalShell, random_text

NAME_CHARS = SHELL_CHARS.replace("\t", "")


def _bash(script: str, home, timeout: float = 10) -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=timeout, env=env,
                          stdin=subprocess.DEVNULL)


def _names(seed: int, count: int, folder: bool = False) -> list[str]:
    """folder: a working folder as typed, whose spaces at either end cd_part takes off."""
    rng = random.Random(seed)
    names = ["-", "~", "~jdoe", "..x", " lead", "trail ", "a\nb", "$HOME", "$(touch ran)", "`touch ran`", "*", "?"]
    names += [random_text(rng, 16, NAME_CHARS) for _ in range(count)]
    return [n for n in dict.fromkeys(names) if n not in (".", "..") and not n.startswith("-")
            and not (folder and n != n.strip())]


def test_cd_part_goes_into_any_folder_by_its_full_path(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for i, name in enumerate(_names(30, 80, folder=True)):
        folder = tmp_path / f"d{i}" / name
        folder.mkdir(parents=True)
        res = _bash(f"{remote.cd_part(str(folder))} && pwd -P", home)
        assert res.returncode == 0 and res.stdout[:-1] == str(folder.resolve()), (name, res.stderr)
    assert not (home / "ran").exists() and not (tmp_path / "ran").exists()


def test_cd_part_goes_into_any_folder_under_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for i, name in enumerate(_names(31, 80, folder=True)):
        (home / f"d{i}" / name).mkdir(parents=True)
        res = _bash(f"{remote.cd_part(f'~/d{i}/{name}')} && pwd -P", home)
        assert res.returncode == 0 and res.stdout[:-1] == str((home / f"d{i}" / name).resolve()), (name, res.stderr)
    for blank in ("", " ", "~", "\t"):
        assert _bash(f"{remote.cd_part(blank)} && pwd -P", home).stdout[:-1] == str(home.resolve())
    assert not (home / "ran").exists()


def test_a_node_shell_starts_its_command_in_the_folder(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for i, name in enumerate(_names(32, 10, folder=True)):
        folder = home / f"d{i}" / name
        folder.mkdir(parents=True)
        res = _bash(remote.node_shell(f"~/d{i}/{name}", f"pwd -P > {shlex.quote(str(tmp_path / 'where'))}; exit 0"),
                    home)
        assert (tmp_path / "where").read_text()[:-1] == str(folder.resolve()), (name, res.stderr)
    assert not (home / "ran").exists()


def test_a_path_given_to_old_scp_is_read_back_by_the_shell_as_it_was(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    for name in _names(33, 120):
        for path in (f"/data/{name}", f"~/{name}"):
            res = _bash(f"printf %s {scp_path(path, sftp=False)}", home)
            want = f"{home}/{name}" if path.startswith("~/") else path
            assert res.stdout == want, (path, res.stdout)
    assert _bash(f"printf %s {scp_path('~', sftp=False)}", home).stdout == str(home)
    assert scp_path("/data/a b", sftp=True) == "/data/a b" and not (home / "ran").exists()


def test_the_login_path_with_slurm_reaches_the_command_as_it_was(tmp_path):
    m = SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    for name in _names(34, 60):
        m.slurm_path = f"/opt/slurm/{name}/bin:/usr/bin:/bin"
        res = _bash(m.wrap('printf %s "$PATH"'), tmp_path)
        assert res.stdout == m.slurm_path, name
        assert m.wrap(m.wrap("squeue")) == m.wrap("squeue")
    assert not (tmp_path / "ran").exists()


class Shell(LocalShell):
    """LocalShell reading output as SshMaster does: a program's first bytes (look's @l line) need not be UTF-8."""

    def run(self, command, timeout=60, fast=None):
        return subprocess.run(self.argv(command), capture_output=True, text=True, errors="replace", timeout=timeout)


def test_a_program_name_is_only_looked_up_never_run(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    marks = [f"$(touch {home}/ran)", f"`touch {home}/ran`", f"x; touch {home}/ran", f"x && touch {home}/ran",
             f"x | touch {home}/ran", f"x\ntouch {home}/ran", f"'; touch {home}/ran; '", f"\"; touch {home}/ran; \""]
    for name in marks:
        assert remote.look(Shell(), name) == remote.Command(""), name
        assert remote.command_type(Shell(), name) == "", name
    assert not (home / "ran").exists()
    assert remote.look(Shell(), "bash").kind == "file"


def test_what_a_look_answers_is_read_whatever_else_the_shell_printed():
    """A login banner or a ~/.bashrc that prints things comes with the answer: only the @ lines count."""
    rng = random.Random(35)
    noise_chars = NAME_CHARS.replace("\n", "").replace("@", "")
    for _ in range(300):
        lines = [random_text(rng, 30, noise_chars) for _ in range(rng.randint(0, 6))]
        assert remote.parse_look("\n".join(lines)) == remote.Command(""), lines
        for answer in ("@t=file", "@l=#!/usr/bin/env node", "@node="):
            lines.insert(rng.randrange(len(lines) + 1), answer)
        assert remote.parse_look("\n".join(lines)) == remote.Command("file", "node"), lines


H33 = pytest.mark.xfail(strict=True, reason="H33: cd_part strips the spaces at either end of the folder, so a folder "
                        "whose name ends in a space can't be the working folder (cd goes to 'trail' or fails)")


@pytest.mark.parametrize("typed, there", [pytest.param("~/trail ", "trail ", marks=H33), ("~/ lead", " lead"),
                                          ("~/both ", "both"), pytest.param("{tmp}/abs ", "abs ", marks=H33),
                                          (" {tmp}/spaced", "spaced")])
def test_cd_part_goes_into_a_folder_whose_name_ends_in_a_space(tmp_path, typed, there):
    """H33: a folder named with a space at its end is gone into as it is; a space typed by mistake around a folder
    that has none still lands in that folder."""
    home = tmp_path / "home"
    (home / there).mkdir(parents=True)
    (tmp_path / there).mkdir()
    (home / "trail").mkdir()
    typed = typed.replace("{tmp}", str(tmp_path))
    want = (tmp_path if "{tmp}" in typed or str(tmp_path) in typed else home) / there
    res = _bash(f"{remote.cd_part(typed)} && pwd -P", home)
    assert res.returncode == 0 and res.stdout[:-1] == str(want.resolve()), (typed, res.stdout, res.stderr)
