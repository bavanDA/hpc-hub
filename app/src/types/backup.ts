// Sizes are bytes unless the name says GB, days are whole days, times are seconds since 1970.
/** What a check didn't see of scratch: nothing, it ran out of time, it stopped or its end isn't known, or it listed only
 *  what is deleted soon though everything was to be copied. */
export type Unseen = '' | 'time' | 'stopped' | 'old'

export type FileClass = 'results' | 'code' | 'writing' | 'inputs' | 'logs' | 'regen' | 'checkpoint' | 'unsure'

export type Purge = {
  days: number  // 0: scratch here has no timer
  basis: 'oldest' | 'mtime' | 'atime' | 'created'
  sooner_when_full_pct: number
  warns_by_email: boolean
  source_url: string
  quote: string
  from_cluster: boolean  // days read from the cluster just now (Yale's getquota)
  allocation_end: string
}

export type Destination = {
  path: string  // copies go to <path>/from-scratch
  label: string
  used_gb: number
  quota_gb: number  // 0: not known
  free_gb: number
  files: number
  file_limit: number
  shared_with: number
  backed_up: boolean
  kind?: 'home' | 'project' | ''  // missing from an older backend
}

export type BackupPolicy = {
  scratch: string
  destinations: Destination[]
  purge: Purge
  scratch_fill_pct: number
  files_in_scratch: number
  no_tricks: string
}

export type ScanState = 'starting' | 'waiting_for_node' | 'scanning' | 'thinking' | 'done' | 'failed' | 'cancelled'

export type Scan = {
  id: string
  cluster: string
  scratch: string
  horizon: number
  group: boolean
  agent: string  // '' = rules only
  scheduled?: boolean  // made by the weekly check
  state: ScanState
  detail: string
  progress: { checked?: number; expected?: number; done?: boolean }
  partial: boolean  // the search didn't see all of scratch, or that isn't known: numbers are a floor
}

export type ClassCount = { files: number; bytes: number; at_risk_files: number; at_risk_bytes: number }

export type Folder = {
  path: string  // relative to scratch
  bytes: number
  apparent_bytes: number
  files: number
  at_risk_files: number
  at_risk_bytes: number
  soonest_days: number | null
  kind: FileClass
  by_class: Partial<Record<FileClass, ClassCount>>
  git: boolean
  busy: boolean  // a running job works here
  links_out: number
  sparse: number
  hardlinks: number
  biggest: [string, number, FileClass, number | null][]  // path, bytes, class, days left
}

export type Summary = {
  id: string
  scratch: string
  started: number
  horizon_days: number
  purge: Purge
  files: number
  bytes: number
  at_risk_files: number
  at_risk_bytes: number
  soonest_days: number | null  // 0 or less: any day now
  hardlinks: number
  guessed_dates: number
  partial: boolean
  unseen?: Unseen  // these four are missing from an older HPC Hub
  old_only?: boolean  // it listed only what is deleted soon
  unread?: [string, string][]  // the first folders and files that it couldn't read, and why
  unread_count?: number
  scratch_fill_pct: number
  deadlines: { days: number; files: number; bytes: number }[]
  folders: Folder[]
  destinations: Destination[]
}

export type PlanItem = {
  folder: string
  kind: FileClass
  keep: boolean
  files: number
  bytes: number
  why: string
  by: 'rule' | 'agent' | 'you'
}

export type Space = {
  dest: string
  before_gb: number
  after_gb: number
  quota_gb: number
  pct_after: number
  files_after: number
  file_limit: number
  fits: boolean
  warn: string  // '' = nothing to say
}

export type Rule = { folder: string; class?: FileClass; glob?: string; keep: boolean; except_newest: number; to: string }

export type Plan = {
  scan_id: string
  dest: string
  horizon_days: number
  scope: 'at_risk' | 'everything'
  items: PlanItem[]
  left_out: PlanItem[]
  files: number
  bytes: number
  exact: boolean  // true after the trial run
  space: Space
  agent_summary: string
  rules: Rule[]
  hash: string  // backup.start's confirm
  will_replace?: number
  first_time?: number  // names that begin with # or ;, not in project yet though an earlier copy is
  busy?: string[]  // the first 500
  busy_count?: number  // these three are missing from an older HPC Hub
  gone_count?: number  // found by the scan, no longer in scratch
  unread_count?: number  // can't be looked at now
  unseen?: Unseen
  scan_unread?: number  // folders and files that the check couldn't read
}

/** One change from you: a folder (no class) or one kind of file in it. */
export type Choice = { path: string; class?: FileClass; keep: boolean }

export type CopyState = 'filtering' | 'trying' | 'tried' | 'copying' | 'verifying' | 'resubmitted' | 'done' | 'failed'
  | 'cancelled'

export type Progress = {
  state: CopyState
  done_bytes: number
  total_bytes: number
  files_done: number
  files_total: number
  eta_s: number
  resubmits: number
  detail: string
  again?: boolean  // false: it failed, and another copy can't help
}

export type CopyResult = {
  copied_files: number
  bytes: number
  verified: 'checksum' | 'quick' | ''
  mismatches: number
  busy: string[]  // changed in the last 30 minutes, left for the next copy
  failed: { path: string; why: string }[]
  differ?: string[]  // not in project as in scratch, for no known reason; missing from an older copy
  gone?: string[]  // found by the scan, no longer in scratch
  busy_count?: number  // of all, where the lists hold the first 500; missing from an older copy
  failed_count?: number
  by_date_count?: number  // compared by size and date alone, also when verified is checksum
  scratch_empty?: boolean  // all of it had been copied, and scratch has none of it now
  differ_count?: number
  gone_count?: number
  unseen?: Unseen | null  // null or missing: an earlier version's copy, which didn't note it
  unread_count?: number  // folders and files that the check couldn't read
  notes_path: string
}

/** How a copy ended. One from before is told with when it did, or when it started: seconds since 1970, 0 not known. */
export type CopyEnd = { progress: Progress; result: CopyResult | null; ended?: number; started?: number }
/** What a copy's plan covers. */
export type Covers = { horizon: number; everything: boolean }
export type LastCopy = CopyEnd & Covers & { copy_id: string; running: boolean }

export type Reminders = { enabled: boolean; days: number[]; time: string; horizon_days: number; next?: string }

export type AtRiskAlert = {
  cluster: string
  kind: 'at_risk'
  scan?: string  // the check it comes from
  files: number
  bytes: number
  soonest_days: number
  top_folder: string
  title: string
  text: string
}

/** The newest weekly check of a cluster that ended, and what it didn't see of scratch. */
export type WeeklyAlert = {
  cluster: string
  kind: 'weekly'
  scan: string
  files: 0
  unseen: Unseen | 'failed' | 'late'  // late: it is on, but should have run again since last
  last?: number  // when it ran last, in seconds since 1970; 0: never
  places: string[]  // the first folders and files that it didn't read
  count: number  // of all of them
  title: string  // '' when it saw everything
  text: string
}

export type BackupAlert = AtRiskAlert | WeeklyAlert
