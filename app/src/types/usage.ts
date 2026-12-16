import type { Billing } from './clusters'
import type { PlaceKind } from './files'

export type Account = {
  account: string
  quota: number // SU the account may use, 0 = no limit
  used: number // SU the whole account used
  mine: number // SU you used in it
  period: string // what used covers when not all time (Yale: the fiscal year, "FY27")
  rate: number // dollars per SU where SU are billed (Yale)
}

export type Person = { user: string; name: string; charged: number; hours: number }
export type People = { people: Person[]; me: string }

export type StorageRow = {
  label: string
  used: number // GB
  quota: number // GB, 0 = no quota
  mine: number | null // GB you use in it
  people: Record<string, number> // user -> GB
  files?: number // 0 = not known
  file_limit?: number
  backup?: string // Yes or No, as the quota tool says
  purged?: number // days before files are deleted, 0 = never or not said
  kind?: PlaceKind // home, project, scratch; missing from an older backend
}
export type Storage = { rows: StorageRow[]; raw: string }

export type Partition = {
  name: string
  up: boolean
  nodes: number
  cpus_used: number
  cpus_total: number
  gpus_used: number
  gpus_total: number
  running: number
  pending: number
}

/** usage.busy: how busy a queue is, its cores, GPUs or MIG slices in use, its nodes and its jobs. gpu: the GPU
 * type's name, '' for a row of cores. A waiting job that names several queues counts for each. */
export type BusyRow = { queue: string; gpu: string; unit: 'cores' | 'GPUs' | 'slices'; used: number; total: number
  nodes_used: number; nodes_total: number; offline: number; draining: number; up: boolean; order: number; running: number; pending: number }
export type Busy = { rows: BusyRow[]; running: number; pending: number }

/** usage.allocations: a group you can bill with its last 12 weeks and where this pace leads. */
export type Allocation = Account & {
  weeks: number[] | null // SUs per week, oldest first, the last ending today; null = the cluster could not tell
  people: Record<string, number> // user -> SUs over those 12 weeks
  per_day: number | null // SUs a day over the last 4 weeks
  days_left: number | null // at that pace; null = no limit, nothing used lately, or not known
  runs_out: string // ISO day it runs out at that pace, '' = see days_left
  end: string // ISO day the allocation period ends as the cluster says, '' = not said
  near: boolean // runs out before the end (or within 30 days when the end is not known), or used up
}
export type Allocations = { groups: Allocation[]; me: string }

/** What one job may ask for on a queue, read from Slurm. null: no limit, or Slurm doesn't say. */
export type GuideQueue = {
  name: string
  default: boolean
  up: boolean
  nodes: number | null
  longest: number | null  // minutes
  default_time: number | null  // minutes, when the job doesn't say
  max_nodes: number | null
  cores: number | null
  cores_per_node: number | null
  memory_gb: number | null  // on one node
  mem_per_core_gb: number | null
  default_mem_per_core_gb: number | null
  gpus: { type: string; count: number; per_node: number }[]
  whole_nodes: boolean  // jobs get, and pay for, whole nodes
  can_be_stopped: boolean  // other jobs can take its nodes back
  billing: Billing | null
}
/** caps: cpu, node, mem (GB), gpu, gpu:<type>. */
/** running, submitted: how many of your jobs may run, and be in the queue (waiting or running), at once; null: no
 *  limit. Older backends leave them out. */
export type GuideQos = { name: string; longest: number | null; per_job: Record<string, number>
  per_user: Record<string, number>; factor: number; queues: string[]; running?: number | null
  submitted?: number | null }
export type GuideAccount = { name: string; running: number | null; submitted: number | null }
/** saved: what was read last time, from this computer, while Slurm is asked again */
export type Guide = { known: boolean; queues: GuideQueue[]; qos: GuideQos[]; others: number
  accounts?: GuideAccount[]; saved?: boolean }
