import { locale, t, type TextKey } from '../../i18n'
import type { Job } from '../../types/jobs'
import type { Account } from '../../types/usage'

/** "Running", "Out of memory" for Slurm's RUNNING, OUT_OF_MEMORY. */
const WORDS: Record<string, TextKey> = {
  PENDING: 'clusters.jobs.format.states.pending', TIMEOUT: 'clusters.jobs.format.states.timeout',
  OUT_OF_MEMORY: 'clusters.jobs.format.states.outOfMemory', NODE_FAIL: 'clusters.jobs.format.states.nodeFail',
  PREEMPTED: 'clusters.jobs.format.states.preempted', CONFIGURING: 'clusters.jobs.format.states.configuring',
}
export const stateName = (s: string) =>
  WORDS[s] ? t(WORDS[s]) : s.charAt(0) + s.slice(1).toLowerCase().replaceAll('_', ' ')

export const queue = (j: Job) => [j.partition, j.qos].filter(Boolean).join(' · ')

/** "16 GB" for Slurm's "16G", "500 MB" for "500M". */
export const memText = (mem: string) => mem.replace(/^(\d+(?:\.\d+)?)([KMGT])$/i, (_, n, u) => `${n} ${u.toUpperCase()}B`)

const idNumber = (j: Job) => parseInt(j.job_id, 10) || 0

/** When Slurm thinks a waiting job starts, in seconds (always as many digits: they sort as text), or NaN. */
const startsAt = (j: Job) => Date.parse(j.estimated_start || '') / 1000

export type SortKey = 'id' | 'name' | 'user' | 'queue' | 'state' | 'time' | 'res' | 'su' | 'where'
const SORT: Record<SortKey, (j: Job) => string | number> = {
  id: idNumber, name: (j) => j.name.toLowerCase(), user: (j) => j.user, queue, state: (j) => j.state,
  time: (j) => j.seconds, res: (j) => parseInt(j.cpus, 10) || 0, su: (j) => j.su_spent,
  where: (j) => (j.state === 'PENDING' ? `1 ${startsAt(j)}` : `0 ${j.where}`),  // running jobs' nodes, then start times
}

/** Waiting jobs without a start time stay last in the order of start times, up or down: there is nothing to order. */
export function sortJobs(jobs: Job[], key: SortKey, desc: boolean): Job[] {
  const get = SORT[key]
  const last = (j: Job) => (key === 'where' && j.state === 'PENDING' && Number.isNaN(startsAt(j)) ? 1 : 0)
  return [...jobs].sort((a, b) => {
    const end = last(a) - last(b)
    if (end) return end
    const x = get(a), y = get(b)
    const c = x < y ? -1 : x > y ? 1 : idNumber(b) - idNumber(a)
    return desc ? -c : c
  })
}

const n = (v: number) => v.toLocaleString(locale())

/** "mygroup: 500 hours left (SU) of 1,000, you used 20". "SU" is said once, in brackets. */
export function usageText(accounts: Account[]): string {
  const used = accounts.filter((a) => a.used || a.mine)
  return (used.length ? used : accounts.slice(0, 1)).map((a, i) => {
    const vars = { account: a.account, left: n(Math.max(0, a.quota - a.used)), quota: n(a.quota), used: n(a.used),
      mine: n(a.mine), period: a.period }
    return a.quota ? t(i ? 'clusters.jobs.format.left' : 'clusters.jobs.format.leftFirst', vars)
      : a.period ? t(i ? 'clusters.jobs.format.usedIn' : 'clusters.jobs.format.usedInFirst', vars)
        : t(i ? 'clusters.jobs.format.used' : 'clusters.jobs.format.usedFirst', vars)
  }).join(' · ')
}

/** The wait reason without the "Waiting:" the state column already says: "Higher-priority jobs go first". */
export function reasonText(reason: string): string {
  const r = reason.replace(/^(waiting|pending)\s*:\s*/i, '')
  return r.charAt(0).toUpperCase() + r.slice(1)
}

/** "3 h 41 min" for Slurm's "3:41:10", "1 d 2 h" for "1-02:00:00", "12 min" for "12:30". */
export function ranFor(elapsed: string): string {
  const [d, hms] = elapsed.includes('-') ? elapsed.split('-') : ['0', elapsed]
  const p = hms.split(':').map((x) => Number(x) || 0)
  const [h, m] = p.length === 3 ? [p[0], p[1]] : [0, p[0]]
  const days = Number(d) || 0
  if (days) return h ? t('clusters.jobs.format.daysHours', { d: days, h }) : t('clusters.jobs.format.days', { d: days })
  if (h) return m ? t('clusters.jobs.format.hoursMinutes', { h, m }) : t('clusters.jobs.format.hours', { h })
  return t('clusters.jobs.format.minutes', { m: m || 1 })
}

/** How much of its time limit a job used, 0 to 1; a timed out job used all of it. */
export const timeShare = (j: Job) => (j.state === 'TIMEOUT' ? 1 : j.limit_seconds ? j.seconds / j.limit_seconds : 0)

/** "a, b and 2 more." past six names. */
export const nameList = (names: string[], max = 6) =>
  names.length > max
    ? t('clusters.jobs.format.namesAndMore', { names: names.slice(0, max).join(', '), more: names.length - max })
    : t('clusters.jobs.format.names', { names: names.join(', ') })

/** Jobs in this state (or any) whose id, name, person, queue or reason holds the query. */
export function filterJobs(jobs: Job[], state: string, query: string): Job[] {
  const q = query.trim().toLowerCase()
  return jobs.filter((j) => (!state || j.state === state) &&
    (!q || [j.job_id, j.name, j.user, j.partition, j.reason].some((v) => v.toLowerCase().includes(q))))
}
