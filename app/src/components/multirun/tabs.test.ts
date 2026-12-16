// The run tabs on the Jobs page: going runs first and newest first, done ones folded, which run shows, and the
// projects with two runs waiting with the same jobs.
import { describe, expect, it } from 'vitest'

import type { Board, RunSummary } from '../../types/multirun'
import { arrange, counts, finished, runKey, shortState, shown, twins } from './tabs'

const run = (id: string, project: string, created: number): RunSummary => ({ id, project, cluster: 'wulver',
  cluster_name: 'Wulver', folder: `/home/jdoe/${project}`, created, jobs: 0, clusters: [] })
const board = (cells: string[], names = cells.map((_, i) => `g0${i + 1}`)): Board => ({
  jobs: cells.map((c, i) => ({ name: names[i], cells: { wulver: c } })), watchers: {}, notes: [], events: [] })

const older = run('r6e40d2', 'genes', 100)
const newer = run('r7b21c0', 'genes', 300)
const survey = run('r1c09aa', 'survey', 200)
const oldDone = run('r0b55f1', 'survey', 50)
const all = [oldDone, older, survey, newer]
const states = {
  [runKey(older)]: counts(board(['waiting', 'waiting'])),
  [runKey(newer)]: counts(board(['waiting', 'waiting'])),
  [runKey(survey)]: counts(board(['done', 'failed'])),
  [runKey(oldDone)]: counts(board(['done'])),
}

describe('Run tabs', () => {
  it('puts the going runs first, newest first, and folds the done ones, newest first', () => {
    const { going, done } = arrange(all, states)
    expect(going.map((r) => r.id)).toEqual(['r7b21c0', 'r6e40d2'])
    expect(done.map((r) => r.id)).toEqual(['r1c09aa', 'r0b55f1'])
  })

  it('counts a run as going until its board is read, and done once nothing waits or runs', () => {
    expect(finished(undefined)).toBe(false)
    expect(finished(counts(board(['running', 'done'])))).toBe(false)
    expect(finished(counts(board(['fixed'])))).toBe(false)
    expect(finished(counts(board(['done', 'cancelled', 'failed'])))).toBe(true)
    expect(arrange([survey, newer], {}).going.map((r) => r.id)).toEqual(['r7b21c0', 'r1c09aa'])
  })

  it('shows the newest going run unless you picked another still listed', () => {
    const order = arrange(all, states)
    expect(shown(order, null)?.id).toBe('r7b21c0')
    expect(shown(order, runKey(older))?.id).toBe('r6e40d2')
    expect(shown(order, runKey(oldDone))?.id).toBe('r0b55f1')
    expect(shown(order, 'wulver/gone')?.id).toBe('r7b21c0')
    expect(shown(arrange([survey, oldDone], states), null)?.id).toBe('r1c09aa')  // all done: the newest one
    expect(shown(arrange([], {}), null)).toBeNull()
  })

  it("says the run's state in short", () => {
    expect(shortState(counts(board(['running', 'running', 'waiting'])))).toBe('2 running')
    expect(shortState(counts(board(['waiting', 'waiting', 'waiting', 'waiting', 'waiting'])))).toBe('5 waiting')
    expect(shortState(counts(board(['failed', 'failed', 'done'])))).toBe('2 failed')
    expect(shortState(counts(board(['done'])))).toBe('1 done')
    expect(shortState(undefined)).toBe('')
  })

  it('finds runs of one project waiting with the same jobs, oldest first', () => {
    const boards = { [runKey(older)]: board(['waiting', 'waiting']), [runKey(newer)]: board(['waiting', 'running']) }
    expect(twins([newer, older], boards)).toEqual([[older, newer]])
    // other jobs, another project, nothing waiting, or not read yet: no line
    expect(twins([newer, older], { ...boards, [runKey(newer)]: board(['waiting', 'waiting'], ['g01', 'g09']) })).toEqual([])
    expect(twins([newer, { ...older, project: 'survey' }], boards)).toEqual([])
    expect(twins([newer, older], { ...boards, [runKey(older)]: board(['running', 'done']) })).toEqual([])
    expect(twins([newer, older], { [runKey(newer)]: boards[runKey(newer)] })).toEqual([])
  })
})
