"""A compute profile on its way to Slurm, over many random profiles (fixed seeds): the checks refuse every value that
could change the command, and what passes reaches salloc and sbatch as the same arguments, through a real bash. No
character of a profile ever runs as a command."""

import random
import shlex
import string
import subprocess

import pytest

from hpc_hub.compute import salloc, sbatch, slurm, slurm_args
from hpc_hub.core.config import ComputeProfile
from tests.helpers import CASES, SHELL_CHARS, LocalShell, random_text

SAFE_CHARS = string.ascii_letters + string.digits + "_.,:=+-"
FIELDS = ("partition", "account", "qos", "gpu_type")


def _profile(rng, extra: str = "") -> ComputeProfile:
    return ComputeProfile(cpus=rng.randint(1, 256), mem_gb=rng.randint(1, 2000),
                          time=rng.choice(["30", "4:00:00", "1-00:00:00", "12:30", "7-0", "2-12:00"]),
                          partition=random_text(rng, 10, SAFE_CHARS, 0), account=random_text(rng, 10, SAFE_CHARS, 0),
                          qos=random_text(rng, 8, SAFE_CHARS, 0), gpus=rng.choice([0, 0, 1, 4]),
                          gpu_type=random_text(rng, 8, SAFE_CHARS, 0), extra_args=extra)


def _tokens(rng) -> list[str]:
    return [f"--{rng.choice(['comment', 'constraint', 'mail-type', 'x'])}={random_text(rng, 12)}"
            for _ in range(rng.randint(0, 3))]


def test_a_profile_of_safe_values_passes_the_checks():
    rng = random.Random(20)
    for _ in range(CASES):
        p = _profile(rng, shlex.join(_tokens(rng)))
        assert slurm_args.validate(p) == [], p


def test_any_unsafe_character_in_a_name_is_refused():
    rng = random.Random(21)
    unsafe = "".join(c for c in SHELL_CHARS if c not in SAFE_CHARS + "\n")  # a newline: the test below
    for _ in range(CASES):
        field = rng.choice(FIELDS)
        value = random_text(rng, 6, SAFE_CHARS, 0) + rng.choice(unsafe) + random_text(rng, 6, SAFE_CHARS, 0)
        p = _profile(rng)
        setattr(p, field, value)
        assert len(slurm_args.validate(p)) == 1, (field, value)
        with pytest.raises(slurm.SlurmError):
            slurm_args.checked(p)


@pytest.mark.xfail(strict=True, reason="SAFE and TIME end in $, which also matches before a final newline, so "
                                       "'general\\n' or '4:00:00\\n' pass the checks and reach salloc and sbatch")
@pytest.mark.parametrize("field", [*FIELDS, "time"])
def test_a_name_or_time_ending_in_a_newline_is_refused(field):
    p = ComputeProfile(partition="general", account="jdoe_lab", qos="standard", gpu_type="a100", time="4:00:00")
    setattr(p, field, getattr(p, field) + "\n")
    assert len(slurm_args.validate(p)) == 1


@pytest.mark.parametrize("time", ["", "soon", "4h", "1:2:3:4", "-1", "1-", "4:00:00 ", "4:00:00;id", "1-2-3", "::"])
def test_a_time_slurm_wouldnt_take_is_refused(time):
    assert len(slurm_args.validate(ComputeProfile(time=time))) == 1


def test_extra_options_with_an_open_quote_are_refused():
    rng = random.Random(22)
    for _ in range(CASES):
        extra = shlex.join(_tokens(rng)) + " " + rng.choice(["'", '"', "'a", 'x="b', "\\'c'"])
        try:
            shlex.split(extra)
        except ValueError:
            assert len(slurm_args.validate(ComputeProfile(extra_args=extra))) == 1, extra


def _argv_bash_sees(command: str, tmp_path) -> list[str]:
    """Run command in bash with salloc a function that prints the arguments it got, one per NUL."""
    shell = f"salloc() {{ printf '%s\\0' \"$@\"; }}; cd {shlex.quote(str(tmp_path))} && {command}"
    out = subprocess.run(["bash", "-c", shell], capture_output=True, timeout=10, check=True).stdout
    return out.decode().split("\0")[:-1]


def test_salloc_gets_exactly_the_profiles_arguments_and_runs_nothing_else(tmp_path):
    rng = random.Random(23)
    for _ in range(60):
        tokens = _tokens(rng) + [f"$(touch {tmp_path}/ran)", f"`touch {tmp_path}/ran`", "; touch ran", "|", "&"]
        rng.shuffle(tokens)
        p = _profile(rng, shlex.join(tokens))
        got = _argv_bash_sees(salloc.salloc_command(p), tmp_path)
        assert got == ["--no-shell", "--job-name=hpc-hub", *slurm_args.resource_args(p)], p
        assert got[-len(tokens):] == tokens
    assert list(tmp_path.iterdir()) == []


def test_extra_options_typed_with_shell_words_stay_words(tmp_path):
    rng = random.Random(24)
    for _ in range(CASES):
        extra = random_text(rng, 30)
        try:
            words = shlex.split(extra)
        except ValueError:
            continue
        got = _argv_bash_sees(salloc.salloc_command(ComputeProfile(extra_args=extra)), tmp_path)
        assert got[len(got) - len(words):] == words, extra
    assert list(tmp_path.iterdir()) == []


def test_a_batch_job_reaches_sbatch_as_the_script_it_was(tmp_path, monkeypatch):
    """submit sends the script on stdin through printf %s: every byte of the body arrives, % and \\ included."""
    bin_dir, home = tmp_path / "bin", tmp_path / "home"
    bin_dir.mkdir()
    home.mkdir()
    fake = bin_dir / "sbatch"
    fake.write_text('#!/bin/bash\ncat > "$HOME/got"; echo "4242;cluster"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(home))
    rng = random.Random(25)
    for _ in range(40):
        p = _profile(rng, shlex.join([t for t in _tokens(rng) if not any(c.isspace() for c in t)]))
        body = random_text(rng, 200, SHELL_CHARS + "%\\n")
        assert sbatch.submit(LocalShell(), p, "hpc-hub-x", body) == "4242"
        assert (home / "got").read_text() == sbatch.batch_script(p, "hpc-hub-x", body)


def _sbatch_words(line: str) -> list[str]:
    """What sbatch reads from one #SBATCH line: it takes quotes as a shell does (sbatch --test-only on a real cluster:
    '#SBATCH --comment=my run' is "Invalid directive found in batch script: run", quoted it is one option)."""
    assert line.startswith("#SBATCH ")
    return shlex.split(line[len("#SBATCH "):])


def test_each_sbatch_line_holds_one_option_when_none_has_a_space():
    rng = random.Random(26)
    for _ in range(CASES):
        tokens = [t for t in _tokens(rng) if not any(c.isspace() or c in "'\"\\#" for c in t)]
        p = _profile(rng, shlex.join(tokens))
        lines = [x for x in sbatch.batch_script(p, "hpc-hub-x", "true").splitlines() if x.startswith("#SBATCH ")]
        options = [x for x in lines if "--job-name" not in x and "--output" not in x]
        assert [_sbatch_words(x) for x in options] == [[a] for a in slurm_args.resource_args(p)], p


def test_an_extra_option_with_a_space_is_still_one_sbatch_option():
    p = ComputeProfile(extra_args="--comment='my run'")
    last = sbatch.batch_script(p, "hpc-hub-x", "true").splitlines()[-3]
    assert _sbatch_words(last) == ["--comment=my run"]


def _as_sbatch_reads(line: str) -> list[str]:
    """Slurm's get_argument (src/sbatch/opt.c), which shlex doesn't match: a backslash escapes inside '...' too."""
    words, i, rest = [], 0, line[len("#SBATCH "):]
    while i < len(rest):
        while i < len(rest) and rest[i].isspace():
            i += 1
        word, quote, started = "", "", False
        while i < len(rest) and (quote or not rest[i].isspace()):
            c, started = rest[i], True
            if c == "\\":
                word, i = word + rest[i + 1], i + 2
                continue
            if quote and c == quote:
                quote = ""
            elif not quote and c in "'\"":
                quote = c
            elif not quote and c == "#":
                return words + [word] if word else words
            else:
                word += c
            i += 1
        assert not quote, line
        if started:
            words.append(word)
    return words


@pytest.mark.parametrize("option", ["--comment=my run", "--comment=it's", '--comment=say "hi"', "--comment=a\\b",
                                    "--comment=#7", "--constraint=a&b|c", "--comment=\\'x\\'"])
def test_sbatch_reads_each_extra_option_as_it_was_given(option):
    p = ComputeProfile(extra_args=shlex.quote(option))
    last = sbatch.batch_script(p, "hpc-hub-x", "true").splitlines()[-3]
    assert _as_sbatch_reads(last) == [option] and _sbatch_words(last) == [option]
