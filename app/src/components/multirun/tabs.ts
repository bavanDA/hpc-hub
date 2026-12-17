// The Jobs page's run tabs: which runs are still going (first, newest first) and which are done (folded into one
// "Done" menu), what each tab says, which run shows, and the projects with two runs waiting with the same jobs.
// (2026-12-16, the owner, of the boards one under the other: "there were supposed to be in different tabs")
import { tn } from '../../i18n'
import type { Board, RunSummary } from '../../types/multirun'
import { jobState } from './board'

export type Counts = { running: number; waiting: number; done: number; failed: number; stopped: number }

/** A run's place in the tabs: by the cluster its board is read from and its id. */
export const runKey = (r: RunSummary): string => `${r.cluster}/${r.id}`

/** How many of the run's jobs are in each state, as a whole (board.jobState). */
export function counts(board: Board): Counts {
  const n: Counts = { running: 0, waiting: 0, done: 0, failed: 0, stopped: 0 }
  for (const j of board.jobs) n[jobState(j.cells)] += 1
  return n
}

/** Done: nothing waiting or running. A run whose board isn't read yet counts as going. */
export const finished = (c: Counts | undefined): boolean => !!c && !c.running && !c.waiting

/** The tab's short state: "2 running", else "5 waiting", "4 failed", "3 done", "1 stopped"; '' while not read. */
export function shortState(c: Counts | undefined): string {
  if (!c) return ''
  const k = (['running', 'waiting', 'failed', 'done', 'stopped'] as const).find((s) => c[s])
  return k ? tn(`multirun.summary.${k}`, c[k]) : ''
}

/** The runs still going (tabs), then the done ones (the Done menu), each newest first. */
export function arrange(runs: RunSummary[], states: Record<string, Counts>): { going: RunSummary[]; done: RunSummary[] } {
  const newest = [...runs].sort((a, b) => b.created - a.created)
  return { going: newest.filter((r) => !finished(states[runKey(r)])),
    done: newest.filter((r) => finished(states[runKey(r)])) }
}

/** The run that shows: the one you picked while it is still listed, else the newest going run, else the newest done
 *  one. null: no runs. */
export function shown(order: { going: RunSummary[]; done: RunSummary[] }, picked: string | null): RunSummary | null {
  const all = [...order.going, ...order.done]
  return all.find((r) => runKey(r) === picked) ?? all[0] ?? null
}

/** Runs of one project that wait with the same jobs: each would run them. Each group is oldest first, with two runs or
 *  more; only going runs whose board is read and has jobs waiting count. */
export function twins(runs: RunSummary[], boards: Record<string, Board>): RunSummary[][] {
  const groups = new Map<string, RunSummary[]>()
  for (const r of [...runs].sort((a, b) => a.created - b.created)) {
    const board = boards[runKey(r)]
    if (!board?.jobs.length || !counts(board).waiting) continue
    const same = `${r.project}\n${board.jobs.map((j) => j.name).sort().join('\n')}`
    groups.set(same, [...(groups.get(same) ?? []), r])
  }
  return [...groups.values()].filter((g) => g.length > 1)
}
