// The Turbo window's rows: their order, the queue, account and QoS on each, the one agent, the picker read again after a connect, and
// what goes back to the backend.
import { describe, expect, it } from 'vitest'

import type { PickRow } from '../../types/multirun'
import { agentRow, biggest, capText, hasSeveralClusters, merged, moved, noJobsAnywhere, parseCap, picked, qosChoices, withAccount, withAgent, withQueue } from './picks'

const row = (id: string, rank: number, extra: Partial<PickRow> = {}): PickRow => ({
  id, name: id, connected: true, here: false, use: true, rank, folder: `~/proj`, agent: '', known: true,
  account: 'abc123', qos: 'normal', free_qos: ['low'], partition: 'general',
  queues: [{ name: 'general', sizes: { '': [128, 500], low: [16, 64] } }, { name: 'bigmem', sizes: { '': [64, 2000] } }],
  accounts: [{ name: 'abc123', qos: { general: ['low', 'normal', 'high'], bigmem: ['high'] },
    default_qos: { general: 'normal', bigmem: 'high' }, ended: '' },
    { name: 'ab12', qos: { general: ['normal'], bigmem: [] }, default_qos: { general: 'normal', bigmem: '' }, ended: '' },
    { name: '2025-fall-cs-100-jdoe', qos: { general: ['course'] }, default_qos: { general: '' },
    ended: 'fall 2025' }],
  su_cap: null,
  jobs: true,
  ...extra })

describe('the Turbo window', () => {
  it('moves a cluster up or down, and the ranks follow', () => {
    const rows = [row('wulver', 1), row('yale', 2), row('sdsc', 3)]
    const up = moved(rows, 2, -1)
    expect(up.map((r) => [r.id, r.rank])).toEqual([['wulver', 1], ['sdsc', 2], ['yale', 3]])
    expect(moved(rows, 0, -1)).toBe(rows)  // the first can't go higher
    expect(moved(rows, 2, 1)).toBe(rows)
  })

  it('offers the QoS the account may use on the picked queue', () => {
    expect(qosChoices(row('wulver', 1))).toEqual(['low', 'normal', 'high'])
    expect(qosChoices(row('wulver', 1, { account: 'ab12' }))).toEqual(['normal'])
    expect(qosChoices(row('wulver', 1, { partition: 'bigmem' }))).toEqual(['high'])
    expect(qosChoices(row('sdsc', 1, { known: false, accounts: [], account: '' }))).toEqual([])
  })

  it("takes another account's own default QoS, never a course one on its own", () => {
    expect(withAccount(row('wulver', 1, { qos: 'high' }), 'ab12').qos).toBe('normal')
    expect(withAccount(row('wulver', 1, { account: 'ab12' }), 'abc123').qos).toBe('normal')  // normal is there too
    expect(withAccount(row('wulver', 1), '2025-fall-cs-100-jdoe').qos).toBe('')
  })

  it('takes the QoS the new queue allows, and says the biggest job of that queue and QoS', () => {
    const r = row('wulver', 1)
    expect(biggest(r)).toEqual([128, 500])
    expect(biggest({ ...r, qos: 'low' })).toEqual([16, 64])
    const big = withQueue(r, 'bigmem')
    expect(big).toMatchObject({ partition: 'bigmem', qos: 'high' })
    expect(biggest(big)).toEqual([64, 2000])
    expect(biggest(row('sdsc', 1, { queues: [], partition: '' }))).toEqual([null, null])
  })

  it('has one agent: where you put it, else where the chat is, and never on a cluster left out', () => {
    const rows = [row('yale', 1), row('wulver', 2, { here: true }), row('sdsc', 3)]
    expect(agentRow(rows)?.id).toBe('wulver')
    const moved = withAgent(withAgent(rows, 'sdsc', 'claude'), 'yale', 'codex')
    expect(moved.map((r) => r.agent)).toEqual(['codex', '', ''])
    expect(agentRow(moved)?.id).toBe('yale')
    expect(agentRow(moved.map((r) => (r.id === 'yale' ? { ...r, use: false } : r)))?.id).toBe('wulver')
    expect(picked(rows).map((p) => p.agent)).toEqual(['', 'claude', ''])
  })

  it('keeps what you changed when a cluster connects and its row fills in', () => {
    const old = [row('yale', 1, { use: false, agent: 'codex', folder: '/scratch/jdoe/p', qos: 'high' }),
      row('sdsc', 2, { connected: false, known: false, account: '', qos: '', accounts: [] }), row('wulver', 3, { partition: 'bigmem', qos: 'high' })]
    const fresh = [row('wulver', 1), row('yale', 2), row('sdsc', 3, { account: 'abc123', qos: 'normal' }), row('new', 4, { agent: 'claude' })]
    const got = merged(old, fresh)
    expect(got.map((r) => [r.id, r.rank])).toEqual([['yale', 1], ['sdsc', 2], ['wulver', 3], ['new', 4]])
    expect(got[0]).toMatchObject({ use: false, agent: 'codex', folder: '/scratch/jdoe/p', qos: 'high' })
    expect(got[2]).toMatchObject({ partition: 'bigmem', qos: 'high' })
    expect(got[3].agent).toBe('')  // a cluster new to the list never brings a second agent
    expect(got[1]).toMatchObject({ connected: true, known: true, account: 'abc123', qos: 'normal' })
  })

  it('sends the ticked clusters in their order, always with the chat’s own', () => {
    const rows = [row('yale', 1, { use: false }), row('wulver', 2, { here: true, use: false, folder: '/home/jdoe/proj ' }),
      row('sdsc', 3, { agent: 'codex', qos: 'high' })]
    expect(picked(rows)).toEqual([
      { id: 'wulver', rank: 1, folder: '/home/jdoe/proj', partition: 'general', account: 'abc123', qos: 'normal', agent: '', su_cap: null, jobs: true },
      { id: 'sdsc', rank: 2, folder: '~/proj', partition: 'general', account: 'abc123', qos: 'high', agent: 'codex', su_cap: null, jobs: true }])
  })

  it('sends each cluster’s SU cap, and keeps the one of a cluster that is not connected now', () => {
    const rows = [row('wulver', 1, { here: true, su_cap: 1500 }), row('yale', 2, { su_cap: 0 }),
      row('sdsc', 3, { connected: false, su_cap: 900 }), row('aces', 4)]
    expect(picked(rows).map((p) => [p.id, p.su_cap])).toEqual([['wulver', 1500], ['yale', 0], ['sdsc', 900], ['aces', null]])
  })

  it('keeps the cap you typed when a cluster connects and the picker is read again', () => {
    const got = merged([row('wulver', 1, { su_cap: 2000 }), row('yale', 2)], [row('wulver', 1, { su_cap: 1500 }), row('yale', 2, { su_cap: 300 })])
    expect(got.map((r) => r.su_cap)).toEqual([2000, null])
  })
})

describe('Jobs here', () => {
  it('sends the box of each cluster, off where you turned it off', () => {
    const rows = [row('yale', 1, { here: true, agent: 'claude', jobs: false }), row('wulver', 2)]
    expect(picked(rows).map((p) => [p.id, p.jobs, p.agent])).toEqual([['yale', false, 'claude'], ['wulver', true, '']])
  })

  it('keeps the box you set when a cluster connects and the picker is read again', () => {
    const got = merged([row('yale', 1, { jobs: false }), row('wulver', 2, { account: '' })],
      [row('yale', 1), row('wulver', 2, { jobs: false })])
    expect(got.map((r) => r.jobs)).toEqual([false, true])
  })

  it('needs one ticked cluster with jobs on', () => {
    expect(noJobsAnywhere([row('yale', 1, { jobs: false }), row('wulver', 2)])).toBe(false)
    expect(noJobsAnywhere([row('yale', 1, { jobs: false }), row('wulver', 2, { use: false })])).toBe(true)
    expect(noJobsAnywhere([row('yale', 1, { jobs: false, use: false })])).toBe(false)  // none ticked: Tick one says so
  })
})

describe('an SU cap as typed', () => {
  it.each([['', null], ['   ', null], ['0', 0], ['1500', 1500], ['1,500', 1500], [' 2,000,000 ', 2_000_000], ['007', 7]])(
    '%j is %j', (text, cap) => expect(parseCap(text)).toBe(cap))
  it.each(['1.5', '1500.0', '-10', '+10', '1,50', '15,00', ',500', '1 500', '1500 SU', 'abc', '1e3', '99999999999999999999'])(
    '%j is not a whole number of SU', (text) => expect(parseCap(text)).toBe('bad'))
  it('shows a cap with thousands commas, and none as empty', () => {
    expect(capText(1500)).toBe('1,500')
    expect(capText(0)).toBe('0')
    expect(capText(null)).toBe('')
    expect(parseCap(capText(2_500_000))).toBe(2_500_000)
  })
})

describe('hasSeveralClusters', () => {
  it('hides Turbo when the user has 0 or 1 cluster, and shows it for 2+', () => {
    expect(hasSeveralClusters(null)).toBe(false)
    expect(hasSeveralClusters([])).toBe(false)
    expect(hasSeveralClusters([{ kind: 'cluster' }])).toBe(false)
    expect(hasSeveralClusters([{ kind: 'cluster' }, { kind: 'server', slurm: false }])).toBe(false)
    expect(hasSeveralClusters([{ kind: 'cluster' }, { kind: 'cluster' }])).toBe(true)
    expect(hasSeveralClusters([{ kind: 'cluster' }, { kind: 'server', slurm: true }])).toBe(true)
    expect(hasSeveralClusters([{}, {}])).toBe(true)
  })
})
