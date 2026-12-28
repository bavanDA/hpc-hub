"""What the backup passes around. Sizes are bytes, days whole days, times epoch seconds."""

from dataclasses import dataclass, field

CLASSES = ("results", "code", "writing", "inputs", "logs", "regen", "checkpoint", "unsure")
KEEP_BY_DEFAULT = ("results", "code", "writing", "inputs", "logs")


@dataclass
class Purge:
    days: int  # 0: scratch here has no timer
    basis: str = "oldest"  # oldest (earliest of atime, mtime, ctime), mtime, atime or created
    sooner_when_full_pct: int = 0  # Wulver: may delete sooner past this fill
    warns_by_email: bool = False
    source_url: str = ""
    quote: str = ""
    from_cluster: bool = False  # days read from the cluster at run time
    allocation_end: str = ""  # Expanse: project files go 90 days after this


@dataclass
class Destination:
    path: str  # a project (or home) folder; copies go to <path>/from-scratch
    label: str
    used_gb: float = 0
    quota_gb: float = 0  # 0: unknown
    free_gb: float = 0
    files: int = 0
    file_limit: int = 0
    shared_with: int = 0  # people in the group sharing it
    backed_up: bool = False
    kind: str = ""  # home or project (files.remote_fs.Place.kind); "" in a summary saved by an older version

    @property
    def home(self) -> bool:
        return self.kind == "home" or not self.kind and self.label == "Home"


@dataclass
class Item:
    folder: str
    kind: str  # a class
    keep: bool
    files: int
    bytes: int
    why: str = ""
    by: str = "rule"  # rule, agent or you


@dataclass
class Space:
    dest: str
    before_gb: float
    after_gb: float
    quota_gb: float
    pct_after: int
    files_after: int = 0
    file_limit: int = 0
    fits: bool = True
    warn: str = ""


@dataclass
class Plan:
    scan_id: str
    dest: str  # .../from-scratch
    horizon_days: int
    scope: str  # "at_risk" or "everything"
    items: list = field(default_factory=list)  # [Item] kept
    left_out: list = field(default_factory=list)  # [Item]
    files: int = 0
    bytes: int = 0
    exact: bool = False  # True after the trial run
    space: Space | None = None
    agent_summary: str = ""
    rules: list = field(default_factory=list)  # what the copy job's filter keeps
    hash: str = ""


@dataclass
class Progress:
    state: str
    done_bytes: int = 0
    total_bytes: int = 0
    files_done: int = 0
    files_total: int = 0
    eta_s: int = 0
    resubmits: int = 0
    detail: str = ""
    again: bool = True  # whether another copy can help one that failed


@dataclass
class Result:
    copied_files: int = 0
    bytes: int = 0
    verified: str = ""  # checksum or quick
    mismatches: int = 0
    busy: list = field(default_factory=list)  # paths that changed in the last 30 minutes, left for later
    failed: list = field(default_factory=list)  # [{path, why}]
    differ: list = field(default_factory=list)  # paths that aren't in project as in scratch, for no known reason
    gone: list = field(default_factory=list)  # paths that the scan found and that are no longer in scratch
    busy_count: int = 0  # of all, where the lists hold the first 500
    failed_count: int = 0
    differ_count: int = 0
    gone_count: int = 0
    by_date_count: int = 0  # compared by size and date alone, also when verified is checksum
    scratch_empty: bool = False  # all of it had been copied, and scratch has none of it now
    notes_path: str = ""
    # what the scan didn't see of scratch: "" nothing, else summarize.judge's word, or "old": it listed only what is
    # deleted soon. None: a copy of an earlier version, which didn't note it
    unseen: str | None = None
    unread_count: int = 0  # folders and files that the scan couldn't read
