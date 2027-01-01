"""SshMaster: the SSH login for one cluster, signed in once so Duo is asked once.

Every desktop (Windows, macOS, Linux) and the phone use the closed login, ssh_async.py's AsyncSshMaster (in the SSH
keeper, ssh_keeper.py, on a desktop): no other program can ride it. This module's own SshMaster is the OpenSSH
ControlMaster that Linux and macOS used until 2026-12-19: its socket (cm-<cluster> in runtime_dir()) let any program
running as you run commands on the cluster with your login, no password or Duo asked. It is used now only when
HPC_HUB_SSH=openssh asks for it (tests/connect/fake_bin/ssh stands in for OpenSSH in the tests), and
close_old_masters() ends one an older HPC Hub left running.
"""

import bisect
import functools
import os
import re
import shlex
import socket
import stat
import subprocess
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from . import applog, ssh_bridge, tunnels
from .config import ClusterConfig
from .fastshell import NODE_SLOTS, FastShell, FastShellError
from .paths import WINDOWS, no_window, runtime_dir
from .text import t

COMMON = [
    "-o", "StrictHostKeyChecking=yes",  # a new key is shown to you before the sign-in (new_host_key.py)
    # a login that doesn't answer for 3 minutes is closed: long enough for the Wi-Fi and the VPN to come back after
    # the laptop wakes, so the same login goes on and Duo isn't asked again (session.py _login_still_open)
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=12",
]


def _ssh_g_known(host: str, port: int) -> tuple[list[str], list[str]]:
    """The known_hosts files OpenSSH reads for host, the computer's and yours: your ssh_config's GlobalKnownHostsFile
    and UserKnownHostsFile, or OpenSSH's defaults, as ssh -G says them. [] where your config says none."""
    from .ssh_async import KNOWN_HOSTS, SYSTEM_KNOWN_HOSTS
    found = {"globalknownhostsfile": [str(SYSTEM_KNOWN_HOSTS), str(SYSTEM_KNOWN_HOSTS) + "2"],
             "userknownhostsfile": [str(KNOWN_HOSTS), str(KNOWN_HOSTS) + "2"]}
    try:
        res = subprocess.run(["ssh", "-G", "-p", str(port), "--", host], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL, **no_window())
        for line in res.stdout.splitlines() if res.returncode == 0 else []:
            name, _, value = line.partition(" ")
            if name.lower() in found and value.split():
                # ssh takes "none" only alone
                found[name.lower()] = [f for f in value.split() if f.lower() != "none"]
    except (OSError, subprocess.SubprocessError) as e:
        applog.note(f"ssh: ssh -G couldn't say the known_hosts files ({type(e).__name__}); OpenSSH's defaults are used")
    return found["globalknownhostsfile"], found["userknownhostsfile"]


_known_files = functools.lru_cache(maxsize=32)(_ssh_g_known)  # asked once per cluster, not per command


def known_hosts_option(host: str, port: int = 22) -> list[str]:
    """OpenSSH's own settings for the known_hosts files, where its usual ones miss a key. Each setting replaces a whole
    list, so the files OpenSSH would read are named too.
    UserKnownHostsFile: your ssh_config names other files than the one where HPC Hub saves a key you trust.
    GlobalKnownHostsFile: for a cluster HPC Hub has keys for (clusters/host_keys.py, written to a file of yours)."""
    from ..clusters import host_keys
    from .ssh_async import KNOWN_HOSTS, pinned_keys
    computer, yours = _known_files(host, port)
    option = []
    if os.path.normcase(KNOWN_HOSTS) not in [os.path.normcase(os.path.expanduser(f)) for f in yours]:
        option = ["-o", "UserKnownHostsFile=" + " ".join(f'"{f}"' for f in (*yours, KNOWN_HOSTS))]
    if not pinned_keys(host, port):
        return option
    shipped = runtime_dir() / "known_hosts.hpc-hub"
    try:
        if not shipped.is_file() or shipped.read_text() != host_keys.KNOWN:
            tmp = shipped.with_name(shipped.name + ".tmp")
            tmp.write_text(host_keys.KNOWN)
            os.replace(tmp, shipped)
    except OSError as e:
        applog.note(f"ssh: HPC Hub's known hosts couldn't be written ({e}); the computer's are still read")
        return option
    return [*option, "-o", "GlobalKnownHostsFile=" + " ".join(f'"{f}"' for f in (shipped, *computer))]


FAST_SHELLS = 3  # quick commands share these; more at once (or long ones) use plain ssh
NODE_SHELLS = 2  # shells kept open on compute nodes: each holds a session under the server's MaxSessions
NODE_SSH = "ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR"
# Told every terminal argv made here (hpc_hub/api/hub.py sends it to the window as "pty-argv"): the window's
# pty_open starts only an argv the backend made, never one the page puts together (app/src-tauri/src/pty.rs).
ON_TERMINAL: list[Callable[[list[str]], None]] = []
CHANNEL = "hpc-hub-channel"  # argv(tty=True) of a login no local ssh can ride: [CHANNEL, cluster id, command]


REFUSED = "Session open refused by peer"
REFUSED_WAITS = (0.5, 1.5, 3)
CHECK = ": the connection check"  # does nothing: ClusterSession.healthy and network.link_works send it to on_login
EXCUSED = "no answer yet, but data moves"  # its stderr when a big transfer holds it up (ssh_async._check)
PLACE_WAIT = 15.0  # seconds a command of up to a minute waits for a place to start in (place_wait)
NO_SHELL_WAIT = 45.0  # the same while no quick shell is open: then PLAIN_SESSIONS commands run at once, not 12 more
PLAIN_SESSIONS = 4  # plain ssh commands at once: with the fast shells and terminals, under the server's MaxSessions
STREAM_SESSIONS = 2  # of those, how many open_stream may hold: each lasts as long as its viewer, and commands need some
STREAM_WAIT = 2.0  # seconds open_stream waits for a free one, then says REFUSED
STREAM_ENDS = 15.0  # seconds a stream's command has to end once its input ended; then it is closed (a node that hangs)
BASH = "exec bash --norc --noprofile"  # a kept shell's launcher
# Commands over ssh run without a login shell, so they find Slurm only if your ~/.bashrc puts it on the PATH (a new or
# edited one may not: every squeue failed with 127, and the node form fell back to text boxes). Then a login shell's
# PATH, which has it, is used for HPC Hub's commands. Its output is marked: a login shell may print a banner first.
FIND_WAITS = (1.0, 3.0)  # asked again after these when the check gets no answer
SLURM_RECHECK = 60.0
CONTROL_WAIT = 15  # seconds for ssh -O (check, forward, exit) to answer: a stuck master must not hold anything up
SLURM_TOOLS = "squeue|salloc|sbatch|srun|scontrol|sinfo|sacct|scancel|sacctmgr|sshare|sprio|seff"
SLURM_MISSING = re.compile(rf"\b(?:{SLURM_TOOLS}): (?:command )?not found")
# a server you added signs in with its key and nothing else: never a password or a code, never a question
KEY_ONLY = ["-o", "PreferredAuthentications=publickey", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", "NumberOfPasswordPrompts=0"]
FIND_SLURM = ("command -v sinfo >/dev/null 2>&1 && echo @ok || "
              "bash -lc 'if command -v sinfo >/dev/null 2>&1; then printf \"@path=%s\\n\" \"$PATH\"; "
              "else echo @none; fi' </dev/null 2>/dev/null")
FOUND_SLURM = re.compile(r"^@(?:ok|none|path=.*\S.*)$", re.M)  # an answer; anything else is a check that failed


class SshError(Exception):
    pass


OPENSSH_VERSION = re.compile(r"OpenSSH_(?:for_Windows_)?(\d+)\.(\d+)")
_scp_sftp: bool | None = None  # scp_sftp's answer, asked once


def scp_sftp() -> bool:
    """Whether this computer's scp takes a cluster path as it is: OpenSSH 9.0 and later copy over SFTP. Before that
    (Ubuntu 22.04's 8.9) scp hands the path to the cluster's shell, which runs what is in it: a file named
    "$(...)" in a shared folder ran its command as you when you downloaded it. Not known: taken as the old kind."""
    global _scp_sftp
    if _scp_sftp is None:
        try:
            res = subprocess.run(["ssh", "-V"], capture_output=True, text=True, errors="replace", timeout=10,
                                 stdin=subprocess.DEVNULL, **no_window())
            said = res.stderr + res.stdout
        except (OSError, subprocess.SubprocessError) as e:  # no ssh: no scp either, which its own start says
            said = f"{type(e).__name__}: {e}"
        m = OPENSSH_VERSION.search(said)
        _scp_sftp = bool(m) and (int(m.group(1)), int(m.group(2))) >= (9, 0)
    return _scp_sftp


def scp_path(path: str, sftp: bool | None = None) -> str:
    """A path on the cluster as scp must be given it: as it is over SFTP, else quoted for the cluster's shell (~/
    still names your home folder)."""
    if not path or (scp_sftp() if sftp is None else sftp):  # "": the home folder either way
        return path
    if path == "~" or path.startswith("~/"):
        rest = path[2:]
        return "~/" + shlex.quote(rest) if rest else path
    return shlex.quote(path)


# OpenSSH's debug lines that carry what the server said in keyboard-interactive (its name and instruction)
SERVER_SAID = re.compile(r"^debug\d: (?:\w+: )?kbd int (?:name|inst): (.*)$")
PHONE_TAIL = re.compile(r"(x{3}-x{3}-)\d{4}", re.I)  # Duo's menu names the phone by its last 4 digits


def said_by_server(line: str) -> str:
    """A line of ssh -v's messages as HPC Hub logs it: the server's keyboard-interactive words kept, without
    OpenSSH's debug prefix; any other debug line dropped ("")."""
    if not line.startswith("debug"):
        return line
    m = SERVER_SAID.match(line)
    return PHONE_TAIL.sub(r"\1****", m.group(1).strip().strip('"')) if m else ""


def _text(out: bytes | str | None) -> str:
    """A command's output as text, every byte as it came (bytes that aren't UTF-8 replaced)."""
    return out.decode(errors="replace") if isinstance(out, bytes) else out or ""


def feed(argv: list[str], data: str, timeout: float) -> subprocess.CompletedProcess:
    """argv (node_argv's or argv's) with data on its stdin, byte for byte: on Windows, text mode would send each \\n as
    \\r\\n, and a shell on the cluster keeps the \\r."""
    res = subprocess.run(argv, input=data.encode(), capture_output=True, timeout=timeout,
                         env=ssh_bridge.env_for(argv), **no_window())
    return subprocess.CompletedProcess(argv, res.returncode, _text(res.stdout), _text(res.stderr))


class NoPlace(FastShellError):
    """A shell had no free place for a command in place_wait's time: it never ran."""


def place_wait(timeout: float) -> float:
    """Seconds a command may wait to start; its timeout counts from its start. A page or an sbatch waits for one of up
    to a minute, so that one says soon that it never ran. A longer one (a fetch, a folder's size) is worth a longer
    wait, and those before it are often long too: as long as its own timeout. That is the wait for our own commands to
    end; where terminals and copies hold every session, a refused one says so after REFUSED_WAITS."""
    return timeout if timeout > 60 else PLACE_WAIT


def longest_wait(timeout: float) -> float:
    """place_wait's time while no quick shell is open: a page that comes late is better than one that is refused."""
    return max(place_wait(timeout), NO_SHELL_WAIT)


class SshMaster:
    def __init__(self, cfg: ClusterConfig, username: str, env: dict, log: Callable[[str], None]):
        self.cfg = cfg
        self.username = username
        self.env = env
        self.log = log
        self.control_path = runtime_dir() / f"cm-{cfg.id}"
        self.proc: subprocess.Popen | None = None
        self._errors: deque[str] = deque(maxlen=8)
        self._idle: list[FastShell] = []  # one entry per free slot
        self._open: set[FastShell] = set()
        self._shells = 0
        self._using: Counter[FastShell] = Counter()  # commands that each has now
        self._short = 0  # how many wait for a session that the server refused: no shell opens beside an open one then
        self._shell_lock = threading.Lock()
        self._turn = threading.Condition(self._shell_lock)  # a place in a shell may be free
        self._plain_open = 0  # how many commands run in a session of their own (ssh_async)
        self._plain_moves = 0  # how often one of them got its session or gave it back
        self._queue: list[tuple[float, int]] = []  # who waits for one: since when, and its thread; the first is next
        self._plain = threading.BoundedSemaphore(PLAIN_SESSIONS)
        self._streams = threading.BoundedSemaphore(STREAM_SESSIONS)
        self._fast_off_until = 0.0  # after a failed start, use plain ssh for a while
        self.work_node = ""  # the running job's node: read() prefers it
        self._node_off: dict[str, float] = {}  # node -> no shell there until then
        self._node_shells: dict[str, tuple[FastShell | None, threading.Lock]] = {}  # job id or node -> shell
        self.slurm_path = ""  # find_slurm: a login shell's PATH, when the plain one has no Slurm
        self.has_slurm: bool | None = None  # find_slurm: whether Slurm is there at all (None: not known yet)
        self._slurm_lock = threading.Lock()
        self._slurm_next = 0.0  # a Slurm command not found looks for Slurm again from then on
        self._plain_said = ""  # _said_plain: the last failure logged

    def find_slurm(self, waits: tuple[float, ...] = FIND_WAITS) -> bool:
        """After signing in: is Slurm on the PATH commands get? If only a login shell has it, use that PATH.
        Asked again after waits when the cluster gives no answer; False when it never did (a check that failed
        then had every Slurm command fail with 127 until you signed in again: 2026-11-23 report from Windows)."""
        self.slurm_path = ""
        why = ""
        for wait in (*waits, None):
            try:
                res = self._run_plain(FIND_SLURM, 30)
            except (subprocess.SubprocessError, OSError) as e:
                res, why = None, f"{type(e).__name__}: {e}"
            if res is not None and FOUND_SLURM.search(res.stdout):
                self.has_slurm = "@none" not in res.stdout.splitlines()
                for line in res.stdout.splitlines():
                    if line.startswith("@path=") and line[len("@path="):].strip():
                        self.slurm_path = line[len("@path="):].strip()
                if self.slurm_path:
                    self.log("Slurm is on a login shell's PATH only (not your ~/.bashrc's): HPC Hub uses that PATH")
                return True
            if res is not None:
                why = f"exit code {res.returncode}: {res.stderr.strip()[:200]}"
            if wait is not None:
                time.sleep(wait)
        self.log(f"Couldn't check where Slurm is ({why}): HPC Hub looks again when a Slurm command isn't found")
        return False

    def slurm_found_late(self, ran: str, res: subprocess.CompletedProcess) -> bool:
        """A Slurm command wasn't found: look for Slurm again (at most every SLURM_RECHECK seconds). True when
        the command ran without a PATH there now is, so it can run again: what wasn't found never ran."""
        if res.returncode == 0 or not SLURM_MISSING.search(res.stderr + res.stdout):
            return False
        with self._slurm_lock:
            if not self.slurm_path and time.monotonic() >= self._slurm_next:
                self._slurm_next = time.monotonic() + SLURM_RECHECK
                self.find_slurm(waits=())
        return bool(self.slurm_path) and not ran.startswith(f"export PATH={shlex.quote(self.slurm_path)}; ")

    def wrap(self, command: str) -> str:
        """command with the PATH that has Slurm, when find_slurm found one (never twice)."""
        if not self.slurm_path:
            return command
        prefix = f"export PATH={shlex.quote(self.slurm_path)}; "
        return command if command.startswith(prefix) else prefix + command

    def _target(self) -> list[str]:
        """Through HPC Hub's own VPN the cluster is a local port (core/tunnels.py, as for asyncssh): ssh dials it
        and checks the cluster's own host key. Before 2026-12-01 OpenSSH dialed the cluster directly, so on macOS
        and Linux the own VPN carried nothing."""
        local = tunnels.local_port(self.cfg.host, self.cfg.port)
        via = (["-o", "HostName=127.0.0.1", "-o", f"HostKeyAlias={self.cfg.host}", "-p", str(local)] if local
               else ["-p", str(self.cfg.port)])
        return [*via, "-l", self.username, "-S", str(self.control_path), "--", self.cfg.host]

    def argv(self, command: str | None = None, tty: bool = False) -> list[str]:
        """ssh argv that rides the existing master (never prompts)."""
        argv = ["ssh", "-o", "ControlMaster=no", "-o", "BatchMode=yes", *COMMON,
                *known_hosts_option(self.cfg.host, self.cfg.port)]
        if tty:
            argv.append("-tt")
        argv += self._target()
        if command:
            argv.append(self.wrap(command))
        if tty:
            for told in ON_TERMINAL:
                told(argv)
        return argv

    def start(self, timeout: float = 180, cancelled: Callable[[], bool] = lambda: False) -> None:
        if self.alive():
            return
        self.control_path.unlink(missing_ok=True)
        key = ["-i", self.cfg.ssh_key] if self.cfg.ssh_key else []  # the key you picked, besides ssh's own
        # -v: OpenSSH 9.6 (Ubuntu 24.04's) shows the cluster's keyboard-interactive text that asks nothing (Duo's
        # "Your account is disabled", "Login request denied.") only at debug1, and the card then blamed the password.
        # _read_errors keeps those lines and drops the rest of the debug output.
        argv = ["ssh", "-M", "-N", "-v", "-o", "ControlMaster=yes", "-o", "ControlPersist=no", *COMMON,
                *known_hosts_option(self.cfg.host, self.cfg.port), *key,
                *(KEY_ONLY if getattr(self.cfg, "is_server", False) else []), *self._target()]
        # errors="replace": a banner byte that isn't UTF-8 ended the thread reading ssh's messages (2026-12-06),
        # and then nothing more the login said was ever logged
        try:
            self.proc = subprocess.Popen(
                argv, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True, **no_window(),
            )
        except OSError as e:  # no ssh program on this computer (or it can't be run)
            self.log(f"ssh: couldn't start ssh: {type(e).__name__}: {e}")
            raise SshError(t("backend.ssh.noSsh", error=str(e.strerror or e))) from e
        threading.Thread(target=self._read_errors, args=(self.proc,), daemon=True).start()

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise SshError(self._last_error() or t("backend.ssh.loginFailed"))
            if self.alive():
                from .ssh_async import warn_unpinned
                warn_unpinned(self.cfg.host, self.cfg.port, self.log)
                return
            if cancelled():
                self.stop()
                raise SshError(t("backend.ssh.cancelled"))
            time.sleep(0.5)
        self.stop()
        raise SshError(t("backend.ssh.loginTimedOut"))

    def _read_errors(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stderr:
                line = said_by_server(line.rstrip())
                if line:
                    self._errors.append(line)
                    self.log(f"ssh: {line}")
        except (OSError, ValueError) as e:  # the pipe broke: say so, as the login's end below still is
            self.log(f"ssh: reading the SSH login's messages failed: {type(e).__name__}: {e}")
        # the login's end, which its last message alone didn't always say (2026-12-06): 255 is ssh's own error
        try:
            self.log(f"ssh: the SSH login ended (exit code {proc.wait(timeout=30)})")
        except subprocess.TimeoutExpired:
            self.log("ssh: the SSH login closed its messages but is still running")

    def _last_error(self) -> str:
        time.sleep(0.2)
        return self._errors[-1] if self._errors else ""

    def alive(self) -> bool:
        if not self.control_path.exists():
            return False
        check = ["ssh", "-O", "check", *self._target()]
        try:
            return subprocess.run(check, capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=CONTROL_WAIT, **no_window()).returncode == 0
        except subprocess.TimeoutExpired:  # 2026-12-06: had no limit, so a stuck master held up every caller
            self.log(f"ssh: the SSH login didn't answer a check in {CONTROL_WAIT} s: counted as gone")
            return False
        except OSError as e:
            self.log(f"ssh: couldn't check the SSH login: {type(e).__name__}: {e}")
            return False

    def run(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        """On the running job's node, with no job on the login node. A command that may have run isn't run twice."""
        for again in (True, False):
            ran = self.wrap(command)
            shell = self._shell_on(self.work_node) if self.work_node else None
            if not shell:
                break
            try:
                res = shell.run(ran, timeout)
            except NoPlace as e:  # not on the login node instead: what is meant for the node could be heavy
                return subprocess.CompletedProcess(ran, 255, "", str(e))
            except FastShellError as e:
                if e.sent:
                    return subprocess.CompletedProcess(ran, 255, "", f"connection to the node broke: {e}")
                self.log(f"ssh: the shell on {self.work_node} broke before the command was sent ({e}): "
                         "running it on the login node")
                break
            if not (again and self.slurm_found_late(ran, res)):
                return res
        return self.on_login(command, timeout, fast)  # it looks for Slurm again itself

    def on_login(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        """For what lives on the login node or must outlast the job. Quick commands (or fast=True) go through a
        shell kept open there; the rest through plain ssh."""
        ran = self.wrap(command)
        res = self._on_login(command, timeout, fast)
        return self._on_login(command, timeout, fast) if self.slurm_found_late(ran, res) else res

    def _on_login(self, command: str, timeout: float, fast: bool | None) -> subprocess.CompletedProcess:
        command = self.wrap(command)
        quick = timeout <= 60 if fast is None else fast
        shell = self._take_shell() if quick else None
        if shell:
            try:
                return shell.run(command, timeout)
            except FastShellError as e:
                if e.sent:  # it may have run: don't run it twice (think sbatch)
                    return subprocess.CompletedProcess(command, 255, "", f"connection to the cluster broke: {e}")
                self.log(f"ssh: a quick shell broke before the command was sent ({e}): running it with plain ssh")
            finally:
                self._return_shell(shell)
        return self._run_quick(command, timeout) if quick else self._run_plain(command, timeout)

    def read(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        """A read-only command, safe to repeat: on the running job's node, else on the login node."""
        if self.work_node:
            res = self.run_on_host(self.work_node, command, timeout)
            if res is not None and res.returncode != 127:  # 127: that node lacks the tool
                return res
        return self.on_login(command, timeout, fast)

    def fed(self, command: str, data: str, timeout: float = 30) -> subprocess.CompletedProcess:
        """command on the login node with data on its stdin (a line that holds what you typed): never in a command
        line there, which ps shows to every user of the node."""
        argv = self.argv(command)
        try:
            return feed(argv, data, timeout)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(argv, 255, "", f"no answer from the cluster in {timeout:g} s")

    def node_argv(self, command: str) -> list[str]:
        """argv for a command fed on stdin (a kept shell can't): on the running job's node when there is one."""
        if self.work_node and self._shell_on(self.work_node):
            command = f"{NODE_SSH} {shlex.quote(self.work_node)} {shlex.quote(command)}"
        return self.argv(command)

    def _run_plain(self, command: str, timeout: float) -> subprocess.CompletedProcess:
        for wait in (*REFUSED_WAITS, None):
            with self._plain:  # a burst (History opening) waits here instead of being refused by the server
                argv = self.argv(command)
                # bytes, decoded as the fast shell does: text mode would turn a \r (a file name's, in git's -z
                # output) into \n
                raw = subprocess.run(
                    argv, capture_output=True, timeout=timeout,
                    stdin=subprocess.DEVNULL, env=ssh_bridge.env_for(argv), **no_window(),
                )
                res = subprocess.CompletedProcess(raw.args, raw.returncode, _text(raw.stdout), _text(raw.stderr))
            # the server's limit of sessions on one connection (MaxSessions): nothing ran, so wait for a free one
            if wait is None or REFUSED not in res.stderr:
                self._said_plain(res)
                return res
            time.sleep(wait)
        return res

    def _run_quick(self, command: str, timeout: float) -> subprocess.CompletedProcess:
        """_run_plain for a quick command that found no place in a shell."""
        return self._run_plain(command, timeout)

    def _said_plain(self, res: subprocess.CompletedProcess) -> None:
        """255 is ssh's own failure (the connection, not the command): logged, once until what it says changes, so
        a poll every few seconds while the cluster is away doesn't fill the log. 2026-12-06: it said nothing."""
        why = (res.stderr or "").strip().splitlines()[-1:] if res.returncode == 255 else []
        said = why[0][:300] if why else ("(no message)" if res.returncode == 255 else "")
        if said and said != self._plain_said:
            self.log(f"ssh: a command couldn't reach the cluster (exit code 255): {said}")
        self._plain_said = said

    def _new_shell(self, **kwargs) -> FastShell:
        return FastShell(self.argv(), **self._launch(kwargs))

    def _launch(self, kwargs: dict) -> dict:
        """A kept shell's launcher (bash, or srun / ssh to a node) with the PATH that has Slurm."""
        return {**kwargs, "launcher": self.wrap(kwargs.get("launcher", BASH))}

    def _place(self) -> FastShell | None:
        """A free place in a shell that is open (under _shell_lock): what gets it starts at once."""
        if not self._idle:
            return None
        shell = self._idle.pop()
        self._using[shell] += 1
        return shell

    def _shell_open(self) -> bool:
        return any(s.alive for s in list(self._open))

    def _next_is_kept(self) -> bool:
        """Whether the next free session is for what waits for one: quick commands go on in the shell that is open."""
        return bool(self._short) and self._shell_open()

    def _wait_place(self, seconds: float, since: float, while_kept: bool = False) -> FastShell | None:
        """A place in a shell that is open, waiting for one that long; who has waited longest (since) is next.
        while_kept: only as long as _next_is_kept."""
        end, me = time.monotonic() + seconds, (since, threading.get_ident())
        with self._turn:
            bisect.insort(self._queue, me)
            try:
                while (shell := self._place() if self._queue[0] == me else None) is None:
                    left = end - time.monotonic()
                    if left <= 0 or while_kept and not self._next_is_kept():
                        break
                    self._turn.wait(left)
                return shell
            finally:
                self._queue.remove(me)
                self._turn.notify_all()  # another is first now

    def _take_shell(self) -> FastShell | None:
        with self._shell_lock:
            if not self._queue and (shell := self._place()):
                return shell
            if self._shells >= FAST_SHELLS or time.monotonic() < self._fast_off_until:
                return None
            if self._next_is_kept():
                return None
            self._shells += 1
        try:
            shell = self._new_shell()
        except FastShellError as e:
            with self._shell_lock:
                self._shells -= 1
                self._fast_off_until = time.monotonic() + 120
            self.log(f"ssh: a quick shell on the login node didn't start ({e}); plain ssh for 2 minutes")
            return None
        with self._shell_lock:
            self._open.add(shell)
            self._using[shell] += 1
            self._idle.extend([shell] * (getattr(shell, "slots", 1) - 1))
            self._turn.notify_all()
        return shell

    def _return_shell(self, shell: FastShell) -> None:
        with self._shell_lock:
            if shell not in self._open:  # several commands can come back from one dead shell
                return
            self._using[shell] -= 1
            if not shell.alive:
                self._forget(shell)
            elif self._using[shell] + self._idle.count(shell) < getattr(shell, "slots", 1):
                self._idle.append(shell)
                self._turn.notify_all()

    def _forget(self, shell: FastShell) -> None:
        """Out of the pool (under _shell_lock)."""
        self._open.discard(shell)
        self._using.pop(shell, None)
        self._idle = [s for s in self._idle if s is not shell]
        self._shells -= 1
        self._turn.notify_all()

    def _give_session(self) -> bool:
        """Close a quick shell on the login node that has no command, so its session is free for what waits for one.
        Never the last one: quick commands go on in it. False: there is none to close."""
        with self._shell_lock:
            alive = [s for s in self._open if s.alive]
            shell = next((s for s in alive if not self._using[s]), None)
            if shell is None or len(alive) < 2:
                return False
            self._forget(shell)
        self.log("ssh: closed a quick shell that had nothing to do: its session is needed")
        shell.close()
        return True

    @contextmanager
    def _wanting(self) -> Iterator[Callable[[], bool]]:
        """Around the wait for a session, never around its use. What it gives is called at each refusal, and says
        whether a shell of ours makes room; from the first one to the end of the wait quick commands take turns in the
        shells that are open."""
        counted = False

        def refused() -> bool:
            nonlocal counted
            if not counted:
                counted = True
                with self._shell_lock:
                    self._short += 1
                    self._turn.notify_all()
            return self._give_session()
        try:
            yield refused
        finally:
            if counted:
                with self._shell_lock:
                    self._short -= 1
                    self._turn.notify_all()

    def close_shells(self) -> None:
        with self._shell_lock:
            shells, self._open, self._idle, self._shells = self._open, set(), [], 0
            self._using.clear()
            nodes, self._node_shells = self._node_shells, {}
        for shell in [*shells, *(sh for sh, _ in nodes.values() if sh)]:  # a node whose shell failed has None
            shell.close()

    def run_on_node(self, job_id: str, command: str, timeout: float = 900) -> subprocess.CompletedProcess:
        """Run on the job's node through a shell kept open there (no srun start-up each time)."""
        job = str(int(job_id))
        with self._shell_lock:
            shell, lock = self._node_shells.get(job, (None, None))
            if lock is None:
                lock = threading.Lock()
                self._node_shells[job] = (None, lock)
        with lock:
            if shell is None or not shell.alive:
                try:
                    shell = self._new_shell(timeout=60,
                                            launcher=f"exec srun --jobid={job} --overlap bash --norc --noprofile")
                except FastShellError as e:
                    self.log(f"ssh: a shell on job {job}'s node didn't start ({e}): using srun for each command")
                    shell = None
                with self._shell_lock:
                    self._node_shells[job] = (shell, lock)
            if shell:
                try:
                    return shell.run(command, timeout)
                except FastShellError as e:
                    if e.sent:
                        return subprocess.CompletedProcess(command, 255, "", f"connection to the node broke: {e}")
                    self.log(f"ssh: the shell on job {job}'s node broke before the command was sent ({e}): "
                             "using srun")
        return self.run(f"srun --jobid={job} --overlap bash -c {shlex.quote(command)}", timeout, fast=True)

    def run_on_host(self, node: str, command: str, timeout: float = 15) -> subprocess.CompletedProcess | None:
        """A quick read-only command on a compute node, through a shell kept open there with ssh: srun's /tmp is
        the job's own, so only ssh sees the node's tmux. None: no shell for it, run it another way."""
        shell = self._shell_on(node)
        if not shell:
            return None
        try:
            return shell.run(self.wrap(command), timeout)
        except (FastShellError, subprocess.TimeoutExpired) as e:
            self.log(f"ssh: a command on {node} failed ({type(e).__name__}: {e}): running it another way")
            return None

    def once_on_host(self, node: str, command: str, timeout: float = 30) -> subprocess.CompletedProcess | None:
        """run_on_host for a command that must not run twice (keys typed into tmux). None only when it never ran, so
        another way may run it; once it may have run, an error (or the timeout) is the answer instead."""
        shell = self._shell_on(node)
        if not shell:
            return None
        try:
            return shell.run(self.wrap(command), timeout)
        except FastShellError as e:
            if e.sent:
                return subprocess.CompletedProcess(command, 255, "", f"connection to the node broke: {e}")
            self.log(f"ssh: the shell on {node} broke before the command was sent ({e}): running it another way")
            return None

    def _shell_on(self, node: str) -> FastShell | None:
        with self._shell_lock:
            if time.monotonic() < self._node_off.get(node, 0):
                return None
            open_now = sum(1 for sh, _ in self._node_shells.values() if sh and sh.alive)
            shell, lock = self._node_shells.get(node, (None, None))
            if not (shell and shell.alive) and open_now >= NODE_SHELLS:
                return None
            if lock is None:
                lock = threading.Lock()
                self._node_shells[node] = (None, lock)
        with lock:  # commands arriving together share one new shell
            shell = self._node_shells.get(node, (None, None))[0]
            if shell is None or not shell.alive:
                try:
                    shell = self._new_shell(timeout=20, slots=NODE_SLOTS,
                                            launcher=f"exec {NODE_SSH} {shlex.quote(node)} bash --norc --noprofile")
                except FastShellError as e:
                    shell = None
                    self._node_off[node] = time.monotonic() + 60  # the job may be over: don't try on every command
                    self.log(f"ssh: a shell on {node} didn't start ({e}): not tried there for a minute")
                with self._shell_lock:
                    self._node_shells[node] = (shell, lock)
        return shell

    def popen(self, command: str, **kwargs) -> subprocess.Popen:
        argv = self.argv(command)
        flags = kwargs.pop("creationflags", 0)
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, text=True, env=ssh_bridge.env_for(argv),
                                **no_window(flags), **kwargs)

    def forward(self, remote_host: str, remote_port: int) -> int:
        """Forward a free local port to remote_host:remote_port through the master."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            local = probe.getsockname()[1]
        spec = f"127.0.0.1:{local}:{remote_host}:{int(remote_port)}"
        try:
            res = subprocess.run(["ssh", "-O", "forward", "-L", spec, *self._target()], capture_output=True,
                                 stdin=subprocess.DEVNULL, text=True, errors="replace", timeout=CONTROL_WAIT,
                                 **no_window())
        except (OSError, subprocess.TimeoutExpired) as e:
            self.log(f"ssh: forwarding a port to {remote_host}:{remote_port} failed: {type(e).__name__}: {e}")
            raise SshError(t("backend.ssh.forwardFailedWhy", error=str(e))) from e
        if res.returncode != 0:
            self.log(f"ssh: forwarding a port to {remote_host}:{remote_port} failed (exit code {res.returncode}): "
                     f"{res.stderr.strip()[:300]}")
            raise SshError(res.stderr.strip() or t("backend.ssh.forwardFailed"))
        return local

    def _stream_session(self) -> Callable[[], None]:
        """One of the plain sessions for a stream, and what gives it back (more calls do nothing). SshError with
        REFUSED when none is free within STREAM_WAIT."""
        end = time.monotonic() + STREAM_WAIT
        if not self._streams.acquire(timeout=STREAM_WAIT):
            raise SshError(f"ssh: {REFUSED} ({STREAM_SESSIONS} streams are open already)")
        if not self._plain.acquire(timeout=max(0.0, end - time.monotonic())):
            self._streams.release()
            raise SshError(f"ssh: {REFUSED} (all {PLAIN_SESSIONS} sessions for commands are in use)")
        given = threading.Lock()

        def give_back() -> None:
            if given.acquire(blocking=False):
                self._plain.release()
                self._streams.release()
        return give_back

    def open_stream(self, command: str) -> socket.socket:
        """command on the cluster, without a terminal, riding the master: what is sent to the socket given back is its
        input, and what it says comes back on it (as AsyncSshMaster.open_stream)."""
        argv = self.argv(command)
        give_back = self._stream_session()
        ends: tuple[socket.socket, ...] = ()
        try:
            ends = mine, theirs = socket.socketpair()
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=ssh_bridge.env_for(argv), **no_window())
        except OSError as e:
            for end in ends:
                end.close()
            give_back()
            raise SshError(t("backend.ssh.forwardFailedWhy", error=str(e))) from e

        def up():
            try:
                while data := theirs.recv(65536):
                    proc.stdin.write(data)
                    proc.stdin.flush()
            except OSError:  # quiet: the command ended first
                pass
            try:
                proc.stdin.close()
            except OSError:  # quiet: already gone
                pass
            try:
                proc.wait(STREAM_ENDS)
            except subprocess.TimeoutExpired:
                self.log(f"ssh: a stream's command didn't end {STREAM_ENDS:g} s after its input did: closed")
                proc.kill()

        def down():
            try:
                while data := proc.stdout.read1(65536):
                    theirs.sendall(data)
            except OSError:  # quiet: the local end went away
                proc.kill()
            try:
                theirs.shutdown(socket.SHUT_RDWR)  # up ends too, and sees to it that the command does
            except OSError:  # quiet: already shut
                pass
            proc.wait()
            give_back()
            proc.stdout.close()
            theirs.close()

        def said():  # read to its end, so a command that says much never waits for it
            with proc.stderr:
                told = proc.stderr.read(2000)
                if told:
                    self.log(f"ssh: a stream's command said: {told.decode(errors='replace').strip()[:300]}")
                while proc.stderr.read(65536):
                    pass
        threading.Thread(target=up, daemon=True, name="ssh-stream-in").start()
        threading.Thread(target=down, daemon=True, name="ssh-stream-out").start()
        threading.Thread(target=said, daemon=True, name="ssh-stream-err").start()
        return mine

    def copy_argv(self, src: str, dst: str) -> list[str]:
        """scp argv riding the master. Remote paths are written as ':path'."""
        fix = lambda p: f"{self.cfg.host}:{scp_path(p[1:])}" if p.startswith(":") else p  # noqa: E731
        return ["scp", "-r", "-q", "-o", "ControlMaster=no", "-o", "BatchMode=yes",
                "-o", f"ControlPath={self.control_path}", "-o", f"User={self.username}", "-P", str(self.cfg.port),
                "--", fix(src), fix(dst)]

    def stop(self) -> None:
        self.close_shells()
        if self.control_path.exists():  # fails only when the login has ended already, which is the aim
            try:
                subprocess.run(["ssh", "-O", "exit", *self._target()], capture_output=True, stdin=subprocess.DEVNULL,
                               timeout=CONTROL_WAIT, **no_window())
            except (OSError, subprocess.TimeoutExpired) as e:  # the process is ended below either way
                self.log(f"ssh: asking the SSH login to end failed: {type(e).__name__}: {e}")
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.log("ssh: the SSH login didn't end within 5 s of being asked: killed")
                self.proc.kill()
        self.proc = None
        self.control_path.unlink(missing_ok=True)


def backend() -> str:
    """asyncssh, the closed login, on every system. Only HPC_HUB_SSH=openssh, exactly, brings back the OpenSSH
    ControlMaster, whose socket any program running as you can use: for the tests' OpenSSH stand-in, never the app's
    own choice. Any other value (a typo, "OpenSSH ", "1") is the closed login."""
    return "openssh" if os.environ.get("HPC_HUB_SSH") == "openssh" else "asyncssh"


_warned_openssh = False


def _warn_openssh() -> None:
    """Said once in HPC Hub's log: the login other programs can use is on, and what turned it on."""
    global _warned_openssh
    if not _warned_openssh:
        _warned_openssh = True
        applog.note("ssh: Warning: HPC_HUB_SSH=openssh: signing in with OpenSSH's ControlMaster, whose socket any "
                    "program running as you can use to run commands on the cluster. Unset it for the closed login.")


OLD_SOCKETS = "cm-*"  # SshMaster.control_path


def close_old_masters(log: Callable[[str], None]) -> int:
    """End the OpenSSH ControlMasters an older HPC Hub left running on Linux or macOS (until 2026-12-19 every login was
    one), and remove their sockets: through one any program running as you could run commands on the cluster with
    your login, without a password or Duo. You sign in once more instead. Nothing when the OpenSSH login is the one
    in use (HPC_HUB_SSH=openssh). Gives how many sockets were closed."""
    if WINDOWS or backend() == "openssh":
        return 0
    try:
        found = sorted(runtime_dir().glob(OLD_SOCKETS))
    except (OSError, RuntimeError) as e:  # no runtime folder of yours: then no socket of HPC Hub's is in it either
        log(f"ssh: couldn't look for logins left open by an older HPC Hub: {type(e).__name__}: {e}")
        return 0
    closed = 0
    for path in found:
        try:
            if not stat.S_ISSOCK(path.lstat().st_mode):
                continue
        except OSError:  # quiet: gone meanwhile, which is the aim
            continue
        try:  # the host is a placeholder: with -O, ssh only talks to the master on the socket
            subprocess.run(["ssh", "-o", "ControlMaster=no", "-S", str(path), "-O", "exit", "--", "old-login"],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=CONTROL_WAIT, **no_window())
        except (OSError, subprocess.TimeoutExpired) as e:  # removing the socket below still locks it
            log(f"ssh: asking an older HPC Hub's SSH login ({path.name}) to end failed: {type(e).__name__}: {e}")
        try:
            path.unlink(missing_ok=True)  # once gone, no program can reach a master still running
        except OSError as e:
            log(f"ssh: couldn't remove an older HPC Hub's SSH socket {path}: {type(e).__name__}: {e}")
            continue
        closed += 1
        log(f"ssh: closed an SSH login an older HPC Hub left open ({path.name}): other programs could use it")
    return closed


def new_master(cfg: ClusterConfig, username: str, env: dict, log: Callable[[str], None],
               ask: Callable[[str], str | None] | None = None) -> SshMaster:
    """The SSH login for one cluster. ask answers login questions (password, Duo, code) where no askpass
    helper can: asyncssh asks it directly; OpenSSH asks through env's askpass socket."""
    if backend() == "openssh":
        _warn_openssh()
        return SshMaster(cfg, username, env, log)
    from . import ssh_keeper
    if ssh_keeper.enabled():
        return ssh_keeper.PersistentSshMaster(cfg, username, env, log, ask)
    from .ssh_async import AsyncSshMaster
    return AsyncSshMaster(cfg, username, env, log, ask)
