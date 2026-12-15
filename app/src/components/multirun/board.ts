// A run's board in words: each job's copy on each cluster, the run as a whole, the SU each cluster spent, the
// watchers and the events.
import { t, tn, type TextKey } from '../../i18n'
import type { Board, RunCluster, RunSu, RunSummary } from '../../types/multirun'
import type { Status } from '../ui/status'
import { ago } from '../terminals/sessionText'
import { n } from '../usage/format'

const CELLS = ['waiting', 'running', 'cancelled', 'tie', 'failed', 'fixed', 'done', 'lost', 'noclaim', 'capped', 'nojobs'] as const
const KIND: Record<string, Status> = {
  running: 'success', done: 'success', waiting: 'warning', fixed: 'warning', failed: 'danger',
  cancelled: 'neutral', tie: 'neutral', lost: 'neutral', noclaim: 'danger', capped: 'warning', nojobs: 'neutral',
}

/** The pill's look for a job's copy on a cluster. */
export const cellKind = (state: string): Status => KIND[state] ?? 'neutral'

/** What a cell says; a state this app doesn't know yet shows as it came. undefined: the job never goes to that
 * cluster (too big for its nodes); nojobs: Jobs here is off there. */
export const cellText = (state: string | undefined): string => state === undefined ? t('multirun.cell.notHere')
  : (CELLS as readonly string[]).includes(state) ? t(`multirun.cell.${state}` as TextKey)
    : state || t('multirun.cell.unknown')

/** The clusters with an agent: one, or every one in a run made by an older HPC Hub. */
export const watched = (clusters: RunCluster[]): RunCluster[] => clusters.filter((c) => c.agent)

/** In the order you put them. */
export const ranked = (clusters: RunCluster[]): RunCluster[] =>
  [...clusters].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99))

/** The job as a whole: done or running somewhere wins, failed only when no copy can still run it. */
export function jobState(cells: Record<string, string>): 'done' | 'running' | 'failed' | 'waiting' | 'stopped' {
  const all = Object.values(cells)
  if (all.includes('done')) return 'done'
  if (all.includes('running')) return 'running'
  if (all.some((c) => c === 'waiting' || c === 'fixed')) return 'waiting'
  if (all.includes('failed')) return 'failed'
  return 'stopped'
}

/** "3 running · 5 waiting · 2 done": the jobs as a whole, in that order, the ones with none left out. */
export function summary(board: Board): string {
  const n = { running: 0, waiting: 0, done: 0, failed: 0, stopped: 0 }
  for (const j of board.jobs) n[jobState(j.cells)] += 1
  return (['running', 'waiting', 'done', 'failed', 'stopped'] as const).filter((k) => n[k])
    .map((k) => tn(`multirun.summary.${k}`, n[k])).join(' · ')
}

/** A watcher's last look: "3 min ago", or that it hasn't looked yet. */
export const lastLook = (epoch: number | null | undefined, now = Date.now() / 1000): string =>
  epoch ? t('multirun.board.lookedAgo', { ago: ago(epoch, now) }) : t('multirun.board.notYet')

export type RunEvent = { time: number; cluster: string; kind: string; job: string; text: string }

/** One line of events.log: "<epoch> <cluster> <kind> <job> <text>". null: not such a line. */
export function parseEvent(line: string): RunEvent | null {
  const m = /^(\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s*(.*)$/.exec(line.trim())
  return m ? { time: Number(m[1]), cluster: m[2], kind: m[3], job: m[4], text: m[5] } : null
}

/** The newest events first, at most n. */
export const recentEvents = (lines: string[], n = 8): RunEvent[] =>
  lines.map(parseEvent).filter((e): e is RunEvent => e !== null).sort((a, b) => b.time - a.time).slice(0, n)

/** A cluster's name in this run, by id. */
export const clusterName = (run: RunSummary, id: string): string => run.clusters.find((c) => c.id === id)?.name || id

/** A cluster's SU line on the board: its words, how full the bar is (null: no bar, there is no cap or the spend isn't
 *  known), and whether the cap is reached. */
export function suLine(su: RunSu | undefined): { text: string; part: number | null; full: boolean } {
  const spent = su?.spent ?? null
  const cap = su?.cap ?? null
  if (spent === null) return { text: t('multirun.board.suUnknown'), part: null, full: false }
  if (cap === null) return { text: t('multirun.board.suNoCap', { spent: n(spent) }), part: null, full: false }
  const full = spent >= cap
  return { text: t('multirun.board.suSpent', { spent: n(spent), cap: n(cap) }), part: cap ? Math.min(1, spent / cap) : 1, full }
}
