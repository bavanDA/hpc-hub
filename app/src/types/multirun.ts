// Run on several clusters (hpc_hub/api/methods/multirun.py): the runs in your projects and a run's board.

export type RunCluster = { id: string; name: string; rank: number | null; agent: string }

export type RunSummary = {
  id: string  // r3fa91c
  project: string
  cluster: string  // where its project was found: the board is read from there
  cluster_name: string
  folder: string
  created: number  // epoch seconds
  jobs: number
  clusters: RunCluster[]
}

export type RunList = { runs: RunSummary[]; errors: string[] }

/** One job's copy on one cluster. */
export type Cell = 'waiting' | 'running' | 'cancelled' | 'tie' | 'failed' | 'fixed' | 'done' | 'lost' | 'noclaim'
  | 'capped'  // not sent: the cluster's SU cap is reached
  | 'nojobs'  // Jobs here is off for the cluster: no job goes there

export type Board = {
  // a cluster the job is too big for has no cell; claimed_by: the cluster that has the job ("" while nobody does)
  jobs: { name: string; cells: Record<string, Cell | string>; claimed_by?: string }[]
  // kind: "scrontab", "job:<slurm id>" (a small watcher job), "" when not known
  watchers: Record<string, { agent: string; last_look: number | null; kind?: string }>
  notes: { time: string; who: string; text: string }[]
  events: string[]  // "<epoch> <cluster> <kind> <job> <text>"
  clusters?: Record<string, { answered: boolean; error: string }>
}

/** A cluster's SU in a run: spent so far (null: not known yet) and its cap (null: none), whole SU. */
export type RunSu = { spent: number | null; cap: number | null }

// missing: the run's clusters not connected; unread: why a connected one's part couldn't be read; su: by cluster id
// (an older HPC Hub sends none)
export type RunStatus = { board: Board; checked: number; missing: string[]; unread?: string[]; su?: Record<string, RunSu> }

// The chat's Turbo window (multirun.picker): every cluster HPC Hub knows, for the chat's project.
/** qos and default_qos: for each queue, the priorities the account may use there and the one used unless you pick. */
export type PickAccount = { name: string; qos: Record<string, string[]>; default_qos: Record<string, string>; ended: string }

/** A queue, and the biggest job it takes with each priority ('': none named): [cores, GB], null where not known. */
export type PickQueue = { name: string; sizes: Record<string, [number | null, number | null]> }

export type PickRow = {
  id: string
  name: string
  connected: boolean
  here: boolean  // the chat's own cluster: the project is there, so it is always used and its folder stays
  use: boolean
  rank: number  // 1 starts at the top of the job list
  folder: string
  agent: '' | 'claude' | 'codex'  // the run's agent, on one cluster only
  known: boolean  // what Slurm allows was read at a sign-in
  account: string
  accounts: PickAccount[]
  partition: string
  queues: PickQueue[]
  qos: string
  free_qos: string[]
  su_cap: number | null  // whole SU this run may spend here; null: no cap
  jobs: boolean  // Jobs here: off, it stays in the run (the project, the agent) but no job goes there
}

export type Picker = { project: string; rows: PickRow[] }

/** One group's SUs. cap 0: no limit there, so what it used in period ('FY27', '' for all time) is shown. */
export type SuLeft = { left: number; cap: number; used: number; period: string }

export type Pick = { id: string; rank: number; folder: string; partition: string; account: string; qos: string; agent: string
  su_cap: number | null; jobs: boolean }
