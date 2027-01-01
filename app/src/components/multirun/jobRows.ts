// The Several clusters page shows a run one job a line: its state as a whole, and where it is.
import type { Board, RunCluster } from '../../types/multirun'
import { jobState } from './board'

export type JobRow = { name: string; state: ReturnType<typeof jobState>; where: string[]; capped: boolean }

const OF: Record<string, string[]> = { done: ['done'], running: ['running'], waiting: ['waiting', 'fixed'], failed: ['failed', 'noclaim'], stopped: [] }

export function jobRows(board: Board, clusters: RunCluster[]): JobRow[] {
  return board.jobs.map((j) => {
    const state = jobState(j.cells)
    return { name: j.name, state, where: clusters.filter((c) => OF[state].includes(j.cells[c.id])).map((c) => c.name),
      capped: Object.values(j.cells).includes('capped') }
  })
}
