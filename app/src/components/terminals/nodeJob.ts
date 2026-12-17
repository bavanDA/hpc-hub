// The Slurm job a terminal runs in, for the bar under it (2026-11-22, the owner: "show job id as well, in terminal so
// we can check if job really finish or not"). An agent's tab names its job: hpchub-<agent>-<job>-<tag>. Another
// terminal on a compute node runs in your job on that node. Your jobs come from jobs.list (squeue): a job that
// isn't there any more has ended.
import { t } from '../../i18n'
import type { Job } from '../../types/jobs'
import { shortStartEstimate, startEstimate } from '../jobs/startTime'

// agents and Ask all (hpchub-ask-<job>-<time>); not plain terminals, named hpchub-term-<date>-<time>
const AGENT_TAB = /^hpchub-(?!term-)[a-z0-9]+-(\d+)-[0-9a-z]+$/

/** The job id in an agent tab's tmux name; '' for other tabs. */
export function jobOfSession(session: string): string {
  return AGENT_TAB.exec(session)?.[1] ?? ''
}

export type NodeJob = {
  id: string
  state: 'running' | 'waiting' | 'ended' | 'unknown'  // unknown: your jobs aren't read yet
  left: number | null  // seconds before its time limit, while it runs
  start?: string  // Slurm's estimated start time while waiting
}

const ended = (id: string): NodeJob => ({ id, state: 'ended', left: null })

function of(j: Job): NodeJob {
  if (j.state === 'PENDING') return { id: j.job_id, state: 'waiting', left: null, start: j.estimated_start || '' }
  if (j.state === 'RUNNING' || j.state === 'COMPLETING' || j.state === 'SUSPENDED') {
    return { id: j.job_id, state: 'running', left: j.limit_seconds ? Math.max(0, j.limit_seconds - j.seconds) : null }
  }
  return ended(j.job_id)
}

/** The job behind a terminal: named by its tab, else your running job on its node. null: none (the login node). */
export function nodeJob(session: string, node: string, jobs: Job[] | null): NodeJob | null {
  const id = jobOfSession(session)
  if (id) {
    if (jobs === null) return { id, state: 'unknown', left: null }
    const j = jobs.find((x) => x.job_id === id)
    return j ? of(j) : ended(id)
  }
  if (!node || jobs === null) return null
  const here = jobs.filter((x) => x.state === 'RUNNING' && x.where.split(',').map((n) => n.trim()).includes(node))
  return here.length ? of(here[0]) : null
}

/** "job 1621596", then how it stands. */
export function jobText(j: NodeJob, time: (seconds: number) => string): string {
  if (j.state === 'ended') return t('terminals.job.ended', { id: j.id })
  if (j.state === 'waiting') {
    const when = shortStartEstimate(j.start)
    return when ? t('terminals.job.waitingEstimate', { id: j.id, when }) : t('terminals.job.waiting', { id: j.id })
  }
  if (j.state === 'running' && j.left !== null) return t('terminals.job.left', { id: j.id, left: time(j.left) })
  return t('terminals.job.id', { id: j.id })
}

export function jobTip(j: NodeJob, node: string, time: (seconds: number) => string): string {
  const id = j.id
  if (j.state === 'ended') return t('terminals.job.tipEnded', { id })
  if (j.state === 'waiting') {
    const when = startEstimate(j.start)
    return when ? t('terminals.job.tipWaitingEstimate', { id, when }) : t('terminals.job.tipWaiting', { id })
  }
  if (j.state === 'running') {
    if (j.left === null) return node ? t('terminals.job.tipRunningOn', { id, node }) : t('terminals.job.tipRunning', { id })
    const left = time(j.left)
    return node ? t('terminals.job.tipRunningOnLeft', { id, node, left }) : t('terminals.job.tipRunningLeft', { id, left })
  }
  return node ? t('terminals.job.tipOn', { id, node }) : t('terminals.job.tip', { id })
}
