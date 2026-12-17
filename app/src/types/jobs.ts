import type { Account } from './usage'

export type Scope = 'mine' | 'group' | 'history' | 'all'

export type Job = {
  job_id: string
  name: string
  user: string
  partition: string
  state: string
  elapsed: string
  limit: string
  cpus: string
  mem: string
  where: string // node list, or pending reason
  qos: string
  billing: number
  factor: number // QoS usage factor, 0 = free
  gpu: string // "2 × A100"; "" for none
  from_app: boolean
  su_spent: number
  su_max: number
  su: string // "9.0 / 24", "free"
  seconds: number
  limit_seconds: number
  elapsed_text: string // "1 h 12 min"; "" while waiting
  limit_text: string // "4 h", "3 days"
  estimated_start?: string // Slurm's estimated start time (ISO-8601 with cluster offset) while pending; "" if unknown
  reason: string // why it waits, in words; "" unless pending
  qos_shown: string // the QoS when it isn't the usual one; else ""
  cancellable: boolean // yours, and still running or waiting
}

export type JobList = { jobs: Job[]; user: string; accounts: Account[]; app_job: string
  groups?: string[] }  // the groups you may bill: My group can show one of them

/** id: what the group or row is ("status", "files"; "workFolder"), in any language; title and label are its words. */
export type DetailGroup = { id?: string; title: string; rows: { id?: string; label: string; value: string }[] }
export type JobDetails = { groups: DetailGroup[]; text: string }

export type Inside = { sessions: string[]; app_node: boolean }

/** What hpchub-size on the cluster says about a job script before it is submitted; fix is a one-click change. */
export type SizeFix = { mem_gb?: number; cpus?: number }
export type SizeAdvice = { kind: string; text: string; strict: boolean; fix: SizeFix | null; label: string }
export type JobSize = { match: 'same' | 'script' | 'name' | 'none'; advice: SizeAdvice[] }
