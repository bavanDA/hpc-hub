import { describe, expect, it } from 'vitest'

import type { Board, RunSummary } from '../../types/multirun'
import { cellKind, cellText, clusterName, jobState, lastLook, parseEvent, ranked, recentEvents, suLine, summary } from './board'

const board = (cells: Record<string, string>[]): Board =>
  ({ jobs: cells.map((c, i) => ({ name: `g0${i}`, cells: c })), watchers: {}, notes: [], events: [] })

describe('a cell', () => {
  it.each([['running', 'success'], ['done', 'success'], ['waiting', 'warning'], ['fixed', 'warning'],
    ['failed', 'danger'], ['cancelled', 'neutral'], ['tie', 'neutral'], ['lost', 'neutral'], ['', 'neutral'],
    ['requeued', 'neutral'], ['capped', 'warning'], ['nojobs', 'neutral']])('%s looks %s', (state, kind) => expect(cellKind(state)).toBe(kind))
  it('says its state in words, and one it does not know as it came', () => {
    expect(cellText('lost')).toBe('Runs elsewhere')
    expect(cellText('tie')).toBe('Gave way')
    expect(cellText('requeued')).toBe('requeued')
    expect(cellText('')).toBe('Unknown')
    expect(cellText(undefined)).toBe('Not sent here')  // too big for that cluster: no cell
    expect(cellText('capped')).toBe('Not sent: SU cap reached')
    expect(cellText('nojobs')).toBe('No jobs here')  // Jobs here is off for that cluster
  })
})

describe('a job as a whole', () => {
  it('is done or running when one copy is', () => {
    expect(jobState({ wulver: 'cancelled', yale: 'done' })).toBe('done')
    expect(jobState({ wulver: 'running', yale: 'lost' })).toBe('running')
  })
  it('still waits while a copy can run, and failed only when none can', () => {
    expect(jobState({ wulver: 'failed', yale: 'waiting' })).toBe('waiting')
    expect(jobState({ wulver: 'fixed', yale: 'cancelled' })).toBe('waiting')
    expect(jobState({ wulver: 'failed', yale: 'cancelled' })).toBe('failed')
    expect(jobState({ wulver: 'cancelled', yale: 'cancelled' })).toBe('stopped')
  })
  it('adds up into the run summary, the empty kinds left out', () => {
    expect(summary(board([{ a: 'running' }, { a: 'waiting' }, { a: 'waiting' }, { a: 'done' }])))
      .toBe('1 running · 2 waiting · 1 done')
    expect(summary(board([]))).toBe('')
  })
})

describe('clusters and watchers', () => {
  const run = { clusters: [{ id: 'yale', name: 'Yale', rank: 2, agent: 'codex' },
    { id: 'wulver', name: 'Wulver', rank: 1, agent: 'claude' },
    { id: 'sdsc', name: 'Expanse', rank: null, agent: '' }] }
  it('go best first; an unranked one last', () => {
    expect(ranked(run.clusters).map((c) => c.id)).toEqual(['wulver', 'yale', 'sdsc'])
  })
  it('a cluster by its name, or its id when the run does not know it', () => {
    expect(clusterName(run as RunSummary, 'yale')).toBe('Yale')
    expect(clusterName(run as RunSummary, 'n0042')).toBe('n0042')
  })
  it('a last look is how long ago, or not yet', () => {
    expect(lastLook(1000, 1000 + 180)).toBe('looked 3 min ago')
    expect(lastLook(null)).toBe('not looked yet')
  })
})

describe('events', () => {
  it('reads an events.log line', () => {
    expect(parseEvent('1700000000 wulver claimed g07 first by 40 s')).toEqual(
      { time: 1700000000, cluster: 'wulver', kind: 'claimed', job: 'g07', text: 'first by 40 s' })
    expect(parseEvent('1700000000 yale finished g07')?.text).toBe('')
    expect(parseEvent('not an event')).toBeNull()
  })
  it('newest first, at most n, lines it cannot read left out', () => {
    const lines = ['100 wulver submitted g01', 'junk', '300 yale started g02', '200 wulver started g01']
    expect(recentEvents(lines, 2).map((e) => e.time)).toEqual([300, 200])
  })
})

describe("a cluster's SU line", () => {
  it('with a cap: a bar and how much of it is used', () => {
    expect(suLine({ spent: 750, cap: 1500 })).toEqual({ text: '750 of 1,500 SU used', part: 0.5, full: false })
  })
  it('at or over the cap: a full bar, and the cap is reached', () => {
    expect(suLine({ spent: 1500, cap: 1500 })).toMatchObject({ part: 1, full: true })
    expect(suLine({ spent: 1512, cap: 1500 })).toEqual({ text: '1,512 of 1,500 SU used', part: 1, full: true })
    expect(suLine({ spent: 0, cap: 0 })).toMatchObject({ part: 1, full: true })
  })
  it('without a cap: what it spent, no bar', () => {
    expect(suLine({ spent: 8120, cap: null })).toEqual({ text: '8,120 SU used, no cap', part: null, full: false })
  })
  it('not known yet, or not sent by the backend', () => {
    const unknown = { text: 'SU used not yet known', part: null, full: false }
    expect(suLine({ spent: null, cap: 1500 })).toEqual(unknown)
    expect(suLine(undefined)).toEqual(unknown)
  })
})
