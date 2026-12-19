"""A compute profile as Slurm options, and the checks before it is sent."""

import re
import shlex

from ..core.config import ComputeProfile
from ..core.text import t
from . import gpus
from .job_text import joined
from .slurm import SlurmError

SAFE = re.compile(r"^[A-Za-z0-9_.,:=+-]*$")
CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # a newline would end the #SBATCH line it is on (L10); a tab is a space
PLAIN = re.compile(r"[^\s'\"\\#]*")
TIME = re.compile(r"^(\d+-)?\d{1,2}(:\d{2}){0,2}$")


def validate(p: ComputeProfile) -> list[str]:
    errors = []
    if p.cpus < 1:
        errors.append(t("backend.compute.coresAtLeast1"))
    if p.mem_gb < 1:
        errors.append(t("backend.compute.memoryAtLeast1"))
    if not TIME.fullmatch(p.time):
        errors.append(t("backend.compute.timeFormat"))
    for label, value in (("queue", p.partition), ("account", p.account), ("billing", p.qos),
                         ("gpuType", p.gpu_type)):
        if not SAFE.fullmatch(value):
            errors.append(t(f"backend.compute.invalidChars.{label}"))
    if CONTROL.search(p.extra_args):  # clusters.toml written by hand, or a settings backup restored (L10)
        errors.append(t("backend.compute.extraOneLine"))
    else:
        try:
            shlex.split(p.extra_args)
        except ValueError:
            errors.append(t("backend.compute.unbalancedQuotes"))
    return errors


def resource_args(p: ComputeProfile) -> list[str]:
    # one task on one node, said out loud: Expanse refuses jobs that leave them to the defaults
    args = ["--nodes=1", "--ntasks=1", f"--cpus-per-task={p.cpus}", f"--mem={p.mem_gb}G", f"--time={p.time}"]
    if p.partition:
        args.append(f"--partition={p.partition}")
    if p.account:
        args.append(f"--account={p.account}")
    if p.qos:
        args.append(f"--qos={p.qos}")
    if p.gpus:
        args.append(gpus.gres_arg(p.gpu_type, p.gpus))
    return args + shlex.split(p.extra_args)


def directive(arg: str) -> str:
    """One option as an #SBATCH line has it. sbatch splits the line at spaces, takes quotes and a backslash before
    any character, and a # starts a comment (get_argument in Slurm's src/sbatch/opt.c), so an option with any of
    those goes in double quotes, with a backslash before each " and \\ in it. A line break or another control
    character can't be said on one line: SlurmError (L10: a newline started a line of its own, run by bash, and
    sbatch stopped reading #SBATCH options there)."""
    if CONTROL.search(arg):
        raise SlurmError(t("backend.compute.extraOneLine"))
    if PLAIN.fullmatch(arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def sbatch_lines(p: ComputeProfile) -> list[str]:
    return [f"#SBATCH {directive(a)}" for a in resource_args(p)]


def checked(p: ComputeProfile) -> None:
    """Raise SlurmError with every problem of the profile."""
    errors = validate(p)
    if errors:
        raise SlurmError(joined("backend.compute.joinSemicolon", errors))
