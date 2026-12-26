"""Compute nodes for a connected session: ask Slurm, reuse a running job, give it back."""

import subprocess
import threading
import time
import traceback
from dataclasses import replace

from ..compute import groups, job_text, limits, salloc, slurm
from ..compute.slurm import Allocation, SlurmError, StopFailed
from ..core import config
from ..core.config import ComputeProfile
from ..core.ssh import SshError
from ..core.text import message, t
from .state import GivenUp, State

# HPC Hub's jobs that are never a node to work on: VS Code's is VS Code's, and a run on several clusters
# (multirun) runs your script in its jobs and has its own watcher job
NOT_REUSED = ("hpc-hub-vscode", "hpc-hub-run-")
# while salloc waits: one squeue for the estimated start this often. Slurm's backfill, which makes the estimate,
# runs every 30 s by default, so asking more often only adds load on the login node
ESTIMATE_EVERY = 30.0
STOP_WAIT = 90.0  # longest wait for Stop waiting's answer (stopped_waiting): scancel itself gives up after 60 s


def asked(p: ComputeProfile) -> str:
    """What a request asks for, for the log: "4 cores, 16 GB, 04:00:00, queue general, account lab, priority low"."""
    bits = [f"{p.cpus} cores", f"{p.mem_gb} GB", p.time]
    if p.gpus:
        bits.append(f"{p.gpus} GPU{'s' if p.gpus > 1 else ''}" + (f" ({p.gpu_type})" if p.gpu_type else ""))
    bits += [f"{label} {v}" for label, v in (("queue", p.partition), ("account", p.account), ("priority", p.qos)) if v]
    return ", ".join(bits)


HOST_JOB = "host"  # the job id of host(): no job, the server itself


def host() -> Allocation:
    """What a server without Slurm runs things on: no job, no node (node "" is the login host, here the server)."""
    return Allocation(job_id=HOST_JOB, node="", owned=False)


LIMITS_WAIT = 90.0  # seconds a node request waits for the first limits read (limits.fetch gives up after 30)


class NodesMixin:
    """ClusterSession's node handling. Uses self.ssh, self.cfg, self.limits, self.allocation, self.default_account,
    self._cancel, self._set and self._log."""

    def _slurm(self) -> bool:
        """False on a server without Slurm (ClusterSession.runs_slurm): no node to ask for, check or reuse."""
        return getattr(self, "runs_slurm", True)

    def fit(self, profile: ComputeProfile) -> ComputeProfile:
        """The profile with your default account named when none is set, and its time cut to what its queue
        allows (Slurm would refuse it otherwise). A priority the queue refuses, or a GPU queue without a GPU, stops
        here with what to change. Blocking; worker thread."""
        self._wait_for_limits()
        if not profile.account:
            profile = replace(profile, account=self._billed())
        refused = self.limits.refused_qos(profile.partition, profile.qos, profile.account) if self.limits else ""
        if refused and not profile.qos:  # your default priority isn't allowed there: the one the queue takes
            choices = [c for c in self.limits.qos_choices(profile.partition, profile.account)
                       if c not in limits.NEVER_PICKED]
            if choices:
                self._log(f"{refused} Using priority {choices[0]}")
                profile, refused = replace(profile, qos=choices[0]), ""
        # SlurmError, so every caller reports it like a refusal from Slurm (the card, an agent waiting for a node)
        if refused:  # Slurm would take the job and keep it waiting forever
            raise SlurmError(t("backend.node.changePriority", refused=refused))
        if self.limits and self.limits.needs_gpu(profile.partition) and not profile.gpus:  # Slurm would refuse it
            part = profile.partition or self.limits.default_partition
            raise SlurmError(t("backend.node.gpuQueue", queue=part))
        if self.limits and not profile.qos:  # no default for your group: name one, never leave Slurm to guess
            named = self.limits.qos_to_name(profile.partition, profile.account)
            if named:
                profile = replace(profile, qos=named)
        fitted, note = self.limits.fit(profile) if self.limits else (profile, "")
        if note:
            self._log(note)
        self._log("Asking Slurm for " + asked(fitted))
        return fitted

    def _why(self, e: Exception, profile: ComputeProfile | None) -> str:
        """Slurm's refusal, plus what it means when the group billed is a course one (its term may be over)."""
        account = (profile.account if profile else "") or self.default_account or ""
        qos = self.limits.account_qos.get(account) if self.limits else None
        if isinstance(e, SlurmError) and account and groups.is_course(account, qos):
            return t("backend.node.courseRefused", error=message(e), why=groups.refused_text(account))
        return message(e)

    def _billed(self) -> str:
        """The group to bill when the request names none: never a course group or a hidden one on HPC Hub's own
        (Slurm's default may be an old course group, and Slurm refuses jobs billed to it)."""
        default = self._account()
        account_qos = self.limits.account_qos if self.limits else {}
        hide = groups.hidden(config.load_app(config.APP_FILE).hidden_groups, self.cfg.id)
        pick = groups.billed(default, account_qos, hide)
        if pick and pick != default:
            why = "can't run jobs" if default in groups.NO_JOBS else "is a course group or hidden"
            self._log(f"Your default group {default} {why}: billing {pick}")
        if not pick and default in groups.NO_JOBS:
            raise SlurmError(t("backend.node.noJobsGroup", group=default, name=self.cfg.name))
        if not pick and default and groups.course_only(default, account_qos.get(default)):
            raise SlurmError(t("backend.node.courseGroup", group=default))
        return pick or default

    def _account(self) -> str:
        ssh = self.ssh
        if self.default_account is None and ssh:
            try:
                self.default_account = slurm.default_account(ssh)
            except (SshError, OSError, subprocess.SubprocessError) as e:
                self._log(f"Couldn't read your default Slurm account: {message(e)}")
                return ""
        return self.default_account or ""

    def _read_limits(self) -> None:
        done = threading.Event()
        self._limits_reading = done

        def run():
            ssh = self.ssh
            try:
                if ssh:  # else the login ended meanwhile
                    self.limits = limits.fetch(ssh, self.cfg.id)
            except (SshError, OSError, subprocess.SubprocessError) as e:
                # without them a request can't be fitted to its queue's limits, so Slurm may refuse it: say why
                self._log(f"Couldn't read the cluster's Slurm limits: {message(e)}")
            finally:
                done.set()
        threading.Thread(target=run, daemon=True).start()

    def _wait_for_limits(self) -> None:
        """No limits kept from before (a first sign-in on this computer) while they are being read: a node asked for
        now waits for them, as it can't be fitted without them (no QoS named: Wulver's groups have no default one,
        so Slurm refuses it). Blocking; worker thread. Not for ever: a read that hangs is the request's to
        survive, as before."""
        reading = getattr(self, "_limits_reading", None)
        if self.limits is None and reading is not None and not reading.is_set():
            self._log("Waiting for the cluster's Slurm limits before asking for a node")
            reading.wait(LIMITS_WAIT)

    def request_node(self, profile: ComputeProfile | None = None, fresh: bool = False) -> None:
        """Ask for a node on an already connected session (profile: what you picked, else the saved one).
        fresh: request a new node even when one is already active (leaves the existing job running)."""
        if self.state != State.CONNECTED or (self.allocation and not fresh) or not self._slurm():
            return
        self.pick_node = False
        self._cancel.clear()
        self._thread = self._part_thread(self._allocate_guarded, profile, fresh)
        self._thread.start()

    def release_node(self) -> None:
        """Give the node back (scancel) but stay connected. Your own borrowed job keeps running. Blocking (the
        call's worker thread): a scancel that didn't go through raises StopFailed and the node stays on the card,
        its job may still run (2026-12-07: it looked released while it ran on, using SUs). Again is Try again."""
        a = self.allocation
        if not self.connected or not a:
            return
        if a.owned:
            self._release(a.job_id)
        else:
            self._log(f"Stopped using your job {a.job_id}, it keeps running")
        self.allocation = None
        self._set(State.CONNECTED)

    def give_back(self, job: str) -> None:
        """Blocking. "Give back n0042" before a new node: scancel job, the id the app showed, only while it is
        still this session's own node (the one it asked for and tracks). Never a job you started yourself, never
        another job of the app's, never by name. Gone already: nothing to end. ValueError when the session now
        tracks another job; StopFailed when scancel didn't go through (the node stays)."""
        a = self.allocation
        if not a:
            return
        if a.job_id != str(job) or not a.owned:
            self._log(f"Job {job} is not this session's own node (that is job {a.job_id}): not ended")
            raise ValueError(t("backend.node.notGivenBack", job=job))
        self._release(a.job_id)
        if self.allocation is a:
            self.allocation = None
        self._set(State.CONNECTED)

    def stopped_waiting(self, seconds: float = STOP_WAIT) -> None:
        """Blocking, after Stop waiting (cancel): waits for the node request to end. StopFailed when its job
        couldn't be cancelled, so you hear it instead of a card that only looks stopped."""
        end = time.monotonic() + seconds
        while self.state == State.ALLOCATING and time.monotonic() < end:
            time.sleep(0.1)
        if self.stop_failed:
            raise self.stop_failed

    def stop_again(self, job: str) -> None:
        """Try again after a Stop waiting whose scancel didn't go through: that job (the app's own request, never
        one you started) is cancelled once more. StopFailed again when it still doesn't go through."""
        if job not in self.unstopped:
            return  # not a stop of the app's that failed (done by now): nothing to cancel
        if not self.connected:
            raise StopFailed(job)
        slurm.cancel(self.ssh, job)
        self.unstopped.discard(job)
        self._log(f"Cancelled job {job}")
        if self.state == State.CONNECTED and self.detail == t("backend.jobs.stopFailed", job=job):
            self._set(State.CONNECTED)  # the card no longer says it may still run

    def ensure_node(self, on_done, profile: ComputeProfile | None = None) -> None:
        """Get a node if we have none (or ours ended); on_done(Allocation | None) runs on a worker thread. A server
        without Slurm has no node to get: on_done(HOST), the server itself."""
        if self.state not in (State.CONNECTED, State.ALLOCATING):
            on_done(self.allocation)
            return
        if not self._slurm():
            on_done(host())
            return

        # the card is waiting for a node: that request is ours too. Read now, as Stop waiting may end it before run()
        waiting = self._thread if self.state == State.ALLOCATING else None

        def get():
            try:
                if waiting and waiting is not threading.current_thread():
                    waiting.join()
                if waiting and not self.allocation:  # you stopped waiting, or Slurm refused it: no new request
                    self._log("The node request this waited for ended without a node")
                else:
                    self.check_node()
                    if not self.allocation and self.state == State.CONNECTED:
                        with self._card():
                            self._cancel.clear()
                        self._allocate_guarded(profile)
            except GivenUp:
                raise
            except Exception:  # noqa: BLE001 - on_done still runs, so whoever waits for the node isn't left hanging
                self._log_traceback()

        cancel = self._cancel

        def run():
            self._as_part(cancel, get)
            on_done(self.allocation)

        threading.Thread(target=run, daemon=True).start()

    def extra_node(self, job_name: str, on_done, profile: ComputeProfile | None = None) -> None:
        """Separate allocation (e.g. Claude on a new node). Kept when you disconnect. A server without Slurm has
        no node to get: on_done(HOST, ""), the server itself."""
        if not self._slurm():
            on_done(host(), "")
            return

        def run():
            try:
                a = salloc.allocate(self.ssh, self.fit(profile or self.cfg.profile), self._log, job_name=job_name)
                a.owned = False
                self._log(f"Extra node {a.node} (job {a.job_id}) for {job_name}")
                on_done(a, "")
            except (SlurmError, OSError, subprocess.SubprocessError) as e:
                why = self._why(e, profile or self.cfg.profile)
                self._log(f"Node request for {job_name} failed: {why}")
                on_done(None, why)
            except Exception as e:  # noqa: BLE001 - 2026-12-06: on_done never ran, and the agent waited forever
                self._log_traceback()
                on_done(None, message(e))

        threading.Thread(target=run, daemon=True).start()

    def check_node(self) -> None:
        """Blocking. Our job can end under us (time limit, scancel): switch to another running one. A login that ends
        or is made anew meanwhile ends the check: the next one asks the new login."""
        a, ssh = self.allocation, self.ssh
        if not a or not ssh or not self.connected or not self._slurm():
            return
        try:
            running = {j.job_id for j in slurm.running_jobs(ssh)}
        except (OSError, subprocess.SubprocessError) as e:  # can't tell, keep it
            self._log(f"Couldn't check that job {a.job_id} still runs, so it is kept: {message(e)}")
            return
        with self._card():
            if a.job_id in running or self.allocation is not a or self.ssh is not ssh or not self.connected:
                return
            self.allocation = None
        self._log(f"Job {a.job_id} on {a.node} has ended")
        self._reuse_running_job()
        if self.ssh is ssh and self.connected:  # else disconnected, or lost, while the jobs were listed
            self._set(State.CONNECTED)

    def _reuse_running_job(self, quiet: bool = False) -> bool:
        """The app's own node ("hpc-hub") first, then, with "Reuse a node you already have" on, its other nodes
        (Claude, ChatGPT…). Never a job you started yourself: 2026-12-08 it moved onto the owner's benchmark jobs
        (two runs of a benchmark) on SDSC when its own node ended, and ran its reads there."""
        ssh = self.ssh
        if not ssh:  # the login ended meanwhile
            return False
        try:
            jobs = slurm.running_jobs(ssh)
        except (OSError, subprocess.SubprocessError) as e:
            self._log(f"Could not list jobs: {e}")
            return False
        if self.ssh is not ssh:  # ended while it was asked: its answer isn't for the next login
            return False
        own = [j for j in jobs if j.name == slurm.MAIN_JOB]
        if own:
            job = max(own, key=lambda j: int(j.job_id))
            self.allocation = Allocation(job.job_id, job.node, owned=True)
        else:
            ours = [j for j in jobs if slurm.is_ours(j.name) and not j.name.startswith(NOT_REUSED)]
            job = slurm.pick_reusable(ours if self.cfg.reuse_running_job else [], self.cfg.profile.partition)
            if not job:
                return False
            self.allocation = Allocation(job.job_id, job.node, owned=False)
        if not quiet:
            self._log(f"Reusing running job {job.job_id} ({job.name}) on {job.node}")
        return True

    def _job_running(self, job_id: str) -> bool | None:
        """None: Slurm didn't answer, or the login ended meanwhile, so whether it runs is unknown."""
        ssh = self.ssh
        if not ssh:
            return None
        try:
            return slurm.job_state(ssh, job_id) == "RUNNING"
        except (OSError, subprocess.SubprocessError) as e:
            self._log(f"Slurm didn't say whether job {job_id} runs: {message(e)}")
            return None

    def _allocate_safely(self, profile: ComputeProfile | None = None, fresh: bool = False) -> None:
        profile = profile or self.cfg.profile
        if not fresh and self._reuse_running_job():
            self._set(State.CONNECTED)
            return
        ssh = self.ssh
        if not ssh:  # the login ended meanwhile
            return
        try:
            waiting = slurm.waiting_job(ssh)
        except (OSError, subprocess.SubprocessError) as e:
            self._log(f"Couldn't look for a node request already in the queue: {message(e)}")
            waiting = None
        if waiting:  # asked for earlier (the connection may have dropped since): never a second one in the queue
            got = self._follow_waiting(waiting.job_id, waiting.reason, waiting.start)
            if got != "gone":
                if got != "unstopped":  # that one says why on the card
                    self._set(State.CONNECTED)  # stopped: back to Get one, nothing more to say
                return
        self._set(State.ALLOCATING, profile.summary())
        done = threading.Event()

        def on_pending(job: str) -> None:
            try:
                self.waiting_job, self.waiting_start, self.waiting_reason = job, "", ""
                self._set(State.ALLOCATING, t("backend.node.waiting", job=job))
            except GivenUp:  # quiet: it is stopped too, so allocate cancels the job next, which this must not cut short
                return
            self._part_thread(self._watch_pending, job, done).start()

        try:
            self.allocation = salloc.allocate(
                ssh, self.fit(profile), self._log,
                on_pending=on_pending,
                cancelled=self._cancel.is_set,
            )
        except (SlurmError, OSError, subprocess.SubprocessError) as e:
            if isinstance(e, StopFailed) and self._cancel.is_set():  # the job may still wait, or run
                self._unstopped(e)
                return
            if self._cancel.is_set():  # you stopped waiting: the card is back to Get one
                self._log("You stopped waiting for a node")
                self._set(State.CONNECTED)
                return
            why = self._why(e, profile)
            self._log(f"Node request failed: {why}")
            self._set(State.CONNECTED, t("backend.node.noNode", why=why))
            return
        finally:
            done.set()
        self._set(State.CONNECTED)

    def _allocate_guarded(self, profile: ComputeProfile | None = None, fresh: bool = False) -> None:
        """_allocate_safely on a worker thread. An error nobody expected says why on the card, instead of ending the
        thread and leaving the card waiting for a node for good (2026-12-06)."""
        try:
            self._allocate_safely(profile, fresh)
        except GivenUp:
            raise
        except Exception as e:  # noqa: BLE001 - last resort: its traceback goes to the cluster's log
            self._log_traceback()
            if self.state in (State.ALLOCATING, State.CONNECTED):
                self._set(State.CONNECTED, t("backend.node.noNode", why=message(e)))

    def _log_traceback(self) -> None:
        for line in traceback.format_exc().splitlines():
            self._log(line)

    def _wait_for_earlier_request(self) -> bool:
        """Blocking. A node request of the app still in the queue (asked before the app restarted or the
        connection dropped): wait for it on the card, Stop waiting cancels it. False when there is none.
        It runs on a thread of its own, after the card picked up a running login: a sign-in cancelled or a drop at that
        moment ends the login first, and the look crashed with "'NoneType' object has no attribute 'run'"
        (2026-12-08 owner, Wulver). No login: nothing to look for."""
        ssh = self.ssh
        if ssh is None:
            return False
        try:
            waiting = slurm.waiting_job(ssh)
        except (OSError, subprocess.SubprocessError) as e:
            self._log(f"Couldn't look for a node request already in the queue: {message(e)}")
            return False
        if not waiting:
            return False
        with self._card():
            self._cancel.clear()
        self._follow_waiting(waiting.job_id, waiting.reason, waiting.start)
        if self.state == State.ALLOCATING:
            self._set(State.CONNECTED)
        return True

    def _update_wait(self, job_id: str, reason: str, start: str) -> None:
        """Keep the card's estimated start time and wait reason fresh while waiting in Slurm."""
        if self.state != State.ALLOCATING:
            return
        why = str(job_text.reason_text(f"({reason})")) if reason else ""
        if (job_id, why, start) != (self.waiting_job, self.waiting_reason, self.waiting_start):
            self.waiting_job, self.waiting_reason, self.waiting_start = job_id, why, start
            self.listener.state_changed(self)

    def _watch_pending(self, job_id: str, done: threading.Event) -> None:
        """While salloc blocks waiting in the queue, poll Slurm for the job's estimated start time and reason."""
        wait = 1.5
        while not done.wait(wait):
            wait = ESTIMATE_EVERY
            ssh = self.ssh
            if ssh is None or self._cancel.is_set() or self.state != State.ALLOCATING:
                return
            try:
                state, reason, start = slurm.job_status(ssh, job_id)
            except (OSError, subprocess.SubprocessError, SshError):  # quiet: best-effort estimate; retried next tick
                continue
            if state in ("PENDING", "REQUEUED"):
                self._update_wait(job_id, reason, start)
            elif state:
                return

    def _follow_waiting(self, job_id: str, reason: str = "", start: str = "") -> str:
        """Wait for a node asked for earlier instead of asking again. "granted" (self.allocation is it), "stopped"
        (you stopped waiting: the job is cancelled, like a request of this session), "unstopped" (you stopped
        waiting but its scancel didn't go through: the card says so), "lost" (the connection went) or "gone" (the
        job ended without a node, so asking again is right)."""
        self._log(f"Job {job_id} asked for a node earlier and is still in the queue. Waiting for it")
        self.waiting_job = job_id
        self.waiting_reason = str(job_text.reason_text(f"({reason})")) if reason else ""
        self.waiting_start = start
        self._set(State.ALLOCATING, t("backend.node.waiting", job=job_id))
        said = ""  # why the last look failed, logged once
        while True:
            if self._cancel.is_set():
                try:
                    self._release(job_id)
                except StopFailed as e:
                    self._unstopped(e)
                    return "unstopped"
                return "stopped"
            ssh = self.ssh  # read once: the login may end while a look runs
            if ssh is None or self.state != State.ALLOCATING:  # disconnected, or the connection went
                return "lost"
            # a look with no answer (Slurm busy, the network gone for a minute) says nothing about the job: it is asked
            # again. 2026-12-08 report: one squeue that took over 60 s ended the wait as "Unexpected error"
            try:
                state, why, est = slurm.job_status(ssh, job_id)
                node = slurm.node_of(ssh, job_id) if state == "RUNNING" else ""
            except SlurmError as e:
                self._log(f"Job {job_id} runs, but its node couldn't be read: {message(e)}")
                return "gone"
            except (OSError, subprocess.SubprocessError) as e:
                if message(e) != said:
                    said = message(e)
                    self._log(f"Slurm didn't say how job {job_id} stands, so it is asked again: {said}")
                self._cancel.wait(5)
                continue
            said = ""
            if node:
                self.allocation = Allocation(job_id, node, owned=True)
                self._log(f"Job {job_id} got node {node}")
                return "granted"
            if state not in ("PENDING", "CONFIGURING"):
                self._log(f"Job {job_id} left the queue without a node" + (f" ({state})" if state else ""))
                return "gone"
            if state == "PENDING":
                self._update_wait(job_id, why, est)
            self._cancel.wait(5)

    def _release(self, job_id: str) -> None:
        """scancel a node the app asked for. Blocking. StopFailed when it didn't go through."""
        try:
            slurm.cancel(self.ssh, job_id)
        except StopFailed:
            self._log(f"Could not cancel job {job_id}: it may still be running")
            raise
        self._log(f"Released job {job_id}")

    def _unstopped(self, e: StopFailed) -> None:
        """Stop waiting whose scancel didn't go through: the card says so instead of going back to Get one (the job
        may still wait, or run, on your SUs), Stop waiting's answer raises it (stopped_waiting), and Try again
        cancels it once more (stop_again)."""
        self.unstopped.add(e.job)
        self.stop_failed = e
        self._log(f"You stopped waiting for a node, but job {e.job} couldn't be cancelled: it may still be running")
        self._set(State.CONNECTED, message(e))
