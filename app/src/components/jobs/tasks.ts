import type { Job } from '../../types/jobs'
import { WAITING } from './states'

/** The tasks of an array that wait together, which Slurm lists as one job: "123_[1,3-7%2]" (%2: two at a time) or
 * "123_[1-9:2]". count: how many; list: their numbers as people read them. null for any other id, also one whose list
 * was cut short: the backend (compute/job_ids.py) refuses to cancel that. */
export function arrayTasks(id: string): { count: number; list: string } | null {
  const m = /^\d+_\[([\d,:-]+)(?:%\d+)?\]$/.exec(id)
  if (!m) return null
  let count = 0
  const said: string[] = []
  for (const item of m[1].split(',')) {
    const part = /^(\d+)(?:-(\d+)(?::(\d+))?)?$/.exec(item)
    if (!part) return null
    const first = Number(part[1]), last = Number(part[2] ?? first), step = Number(part[3] ?? 1)
    if (last < first || !step) return null
    const n = Math.floor((last - first) / step) + 1
    count += n
    if (step === 1 || n > 1000) said.push(item)
    else for (let i = first; i <= last; i += step) said.push(String(i))
  }
  return { count, list: said.join(', ') }
}

/** For a part of a job Slurm runs in parts ("123+0", "123+1"): the job, and whether all of it stops when this part is
 * cancelled. Slurm stops one part alone only while the job runs, and never the first one alone (scancel(1)). null for
 * any other id. */
export function jobPart(j: Pick<Job, 'job_id' | 'state'>): { job: string; whole: boolean } | null {
  const m = /^(\d+)\+(\d+)$/.exec(j.job_id)
  return m && { job: m[1], whole: Number(m[2]) === 0 || WAITING.has(j.state) }
}

/** What to cancel for this row: the whole job where all its parts stop. */
export function cancelId(j: Pick<Job, 'job_id' | 'state'>): string {
  const part = jobPart(j)
  return part?.whole ? part.job : j.job_id
}

/** The rows to cancel, each once: a job whose parts all stop is one of them, however many of its parts are ticked. */
export function once(jobs: Job[]): { rows: Job[]; whole: string[] } {
  const whole = new Set(jobs.flatMap((j) => { const p = jobPart(j); return p?.whole ? [p.job] : [] }))
  const seen = new Set<string>()
  const rows = jobs.filter((j) => {
    const p = jobPart(j)
    if (!p || !whole.has(p.job)) return true
    if (!p.whole || seen.has(p.job)) return false
    return !!seen.add(p.job)
  })
  return { rows, whole: [...whole] }
}

const SHORT = 24

/** The id for a table or a title: "1802954_[1001,1003,…]" for an array with a long list of tasks. */
export function shortId(id: string): string {
  if (id.length <= SHORT || !id.includes('[')) return id
  const cut = id.lastIndexOf(',', SHORT)
  return cut > id.indexOf('[') ? `${id.slice(0, cut + 1)}…]` : id
}
