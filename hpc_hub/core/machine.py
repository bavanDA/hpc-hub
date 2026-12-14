"""What a server is: its system, cores, memory, GPUs and whether it runs Slurm, read once its key is in (Add a
server's Check). PROBE prints one "@name value" line for each, so a banner or a ~/.bashrc that prints something
around them changes nothing."""

import re
import shlex

from .cluster_settings import Machine

# sh, whatever your login shell is (fish and csh can't read this). Every line answers, even when a tool is missing.
_SCRIPT = "; ".join([
    'if [ -r /etc/os-release ]; then (. /etc/os-release; echo "@os ${PRETTY_NAME:-$NAME $VERSION_ID}"); '
    'else echo "@os $(uname -sr)"; fi',
    'echo "@cores $(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null)"',
    'if [ -r /proc/meminfo ]; then awk \'/^MemTotal:/ {print "@mem " $2}\' /proc/meminfo; '
    'else echo "@mem $(($(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1024))"; fi',
    "if command -v nvidia-smi >/dev/null 2>&1; then "
    "nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | sed 's/^/@gpu /'; fi",
    'echo "@host $(hostname -s 2>/dev/null || hostname)"',
    # Slurm on the PATH commands get, or only on a login shell's (as core/ssh.py FIND_SLURM looks for it)
    "if command -v sinfo >/dev/null 2>&1 || bash -lc 'command -v sinfo' >/dev/null 2>&1 </dev/null; "
    'then echo "@slurm yes"; else echo "@slurm no"; fi',
])
PROBE = f"sh -c {shlex.quote(_SCRIPT)}"

MAX_GPUS = 64
MAX_TEXT = 120
_VENDOR = re.compile(r"^(?:NVIDIA\s+|Tesla\s+)+", re.I)
_HOST = re.compile(r"[A-Za-z0-9.-]+")


def _clean(text: str) -> str:
    """One line of printable text, not too long."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()[:MAX_TEXT]


def _number(text: str) -> int:
    text = text.strip()
    return int(text) if text.isdigit() else 0


def gpu_name(raw: str) -> str:
    """"A100-SXM4-80GB" for nvidia-smi's "NVIDIA A100-SXM4-80GB": the maker's name is on every one of them."""
    return _VENDOR.sub("", _clean(raw)) or _clean(raw)


def parse(output: str) -> tuple[Machine, bool | None]:
    """PROBE's output as a Machine, and whether Slurm is there (None: it didn't say)."""
    m, slurm = Machine(), None
    for line in output.splitlines():
        if not line.startswith("@"):
            continue
        name, _, value = line[1:].partition(" ")
        if name == "os":
            m.os = _clean(value)
        elif name == "cores":
            m.cores = _number(value)
        elif name == "mem":
            m.mem_gb = round(_number(value) / 1024 / 1024)  # MemTotal is in kB
        elif name == "gpu" and _clean(value) and len(m.gpus) < MAX_GPUS:
            m.gpus.append(gpu_name(value))
        elif name == "host" and _HOST.fullmatch(value.strip()):
            m.hostname = value.strip()[:MAX_TEXT]
        elif name == "slurm":
            slurm = value.strip() == "yes"
    return m, slurm


def from_json(data) -> Machine:
    """A Machine from what the app sends back (Check's answer): only what fits, everything else empty."""
    if not isinstance(data, dict):
        return Machine()

    def number(key: str) -> int:
        v = data.get(key)
        return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10_000_000 else 0

    gpus = data.get("gpus")
    host = data.get("hostname")
    return Machine(
        os=_clean(data["os"]) if isinstance(data.get("os"), str) else "",
        cores=number("cores"), mem_gb=number("mem_gb"),
        gpus=[_clean(g) for g in gpus if isinstance(g, str) and _clean(g)][:MAX_GPUS] if isinstance(gpus, list)
        else [],
        hostname=host.strip()[:MAX_TEXT] if isinstance(host, str) and _HOST.fullmatch(host.strip()) else "")
