"""What Add a server's Check reads on a server: its system, cores, memory, GPUs and Slurm (core/machine.py)."""

import os
import shutil
import subprocess

import pytest

from hpc_hub.core import machine

GPU_BOX = """Welcome to the lab server. Be nice.
@os Ubuntu 24.04.1 LTS
@cores 32
@mem 131595532
@gpu NVIDIA A100-SXM4-80GB
@gpu NVIDIA A100-SXM4-80GB
@host n0042
@slurm no
"""

SLURM_BOX = """@os Rocky Linux 9.4 (Blue Onyx)
@cores 64
@mem 263862148
@host login.example.edu
@slurm yes
"""


def test_a_gpu_server_without_slurm():
    m, slurm = machine.parse(GPU_BOX)
    assert (m.os, m.cores, m.mem_gb, m.hostname) == ("Ubuntu 24.04.1 LTS", 32, 125, "n0042")
    assert m.gpus == ["A100-SXM4-80GB", "A100-SXM4-80GB"]  # each one by name, without the maker
    assert slurm is False


def test_a_server_with_slurm_and_no_gpus():
    m, slurm = machine.parse(SLURM_BOX)
    assert (m.cores, m.mem_gb, m.gpus, m.hostname) == (64, 252, [], "login.example.edu") and slurm is True


def test_nothing_said_is_none_and_odd_lines_are_left_out():
    m, slurm = machine.parse("Last login: Mon\nbash: nvidia-smi: command not found\n@cores lots\n@host -oProxy x\n")
    assert slurm is None and m.cores == 0 and m.hostname == "" and m.gpus == []


def test_a_long_or_controlled_line_is_cut():
    m, _ = machine.parse("@os " + "x" * 500 + "\x1b[31m\n@gpu Tesla V100-PCIE-32GB\n@slurm yes")
    assert len(m.os) <= machine.MAX_TEXT and "\x1b" not in m.os and m.gpus == ["V100-PCIE-32GB"]


def test_what_the_app_sends_back_is_kept_only_when_it_fits():
    m = machine.from_json({"os": "Debian 12", "cores": 8, "mem_gb": 31, "gpus": ["L40S", 3, ""],
                           "hostname": "n0042", "extra": "x"})
    assert (m.os, m.cores, m.mem_gb, m.gpus, m.hostname) == ("Debian 12", 8, 31, ["L40S"], "n0042")
    bad = machine.from_json({"cores": True, "mem_gb": -1, "gpus": "A100", "hostname": "a b; rm -rf"})
    assert (bad.cores, bad.mem_gb, bad.gpus, bad.hostname) == (0, 0, [], "")
    assert machine.from_json(None) == machine.Machine()


@pytest.mark.skipif(os.name != "posix" or not shutil.which("sh") or not shutil.which("bash"),
                    reason="runs the probe in sh, as on a server (Windows' bash is WSL's, with no output here)")
def test_the_probe_runs_in_sh_and_says_every_line():
    out = subprocess.run(["bash", "-c", machine.PROBE], capture_output=True, text=True, timeout=60).stdout
    m, slurm = machine.parse(out)
    names = {line.split(" ", 1)[0] for line in out.splitlines() if line.startswith("@")}
    assert {"@os", "@cores", "@mem", "@host", "@slurm"} <= names
    assert m.cores > 0 and slurm in (True, False)
