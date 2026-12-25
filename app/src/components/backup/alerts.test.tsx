// What a weekly check didn't see of scratch is told once, not each week, also when nothing is about to be deleted; and
// not while you are in the window, where the desktop shows no notification.
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { testPage } from '../../testPage'
import type { AtRiskAlert, BackupAlert, WeeklyAlert } from '../../types/backup'
import './alerts'  // each test loads it anew, as a restarted app does

const h = vi.hoisted(() => ({ alerts: [] as unknown[], told: [] as unknown[][], can: true,
  sessions: {} as Record<string, unknown>, slow: null as null | (() => Promise<unknown[]>) }))
vi.mock('../../rpc', () => ({ on: () => () => {}, call: async () => h.slow ? h.slow() : h.alerts }))
vi.mock('../clusters/store', () => {
  return { useClusters: () => ({ clusters: [], sessions: h.sessions }) }
})
vi.mock('../app/notify', () => ({ notify: async (...said: unknown[]) => { if (h.can) h.told.push(said); return h.can } }))

const weekly = (over: Partial<WeeklyAlert> = {}): WeeklyAlert => ({ cluster: 'c', kind: 'weekly', scan: 's1', files: 0,
  unseen: '', places: [], count: 0, title: 'Weekly check', text: 'words', ...over })
const shut = (...places: string[]) => weekly({ places, count: places.length })
const part = weekly({ unseen: 'stopped' })

let root: Root | null
let Again: () => null  // the app draws itself once more
let store: Map<string, string>
let onBlur: Set<() => void>
beforeEach(() => {
  vi.useFakeTimers()
  vi.resetModules()
  store = new Map()
  onBlur = new Set()
  for (const [k, v] of Object.entries(testPage({ height: 600, isList: () => false, row: () => 40 }).globals)) vi.stubGlobal(k, v)
  vi.stubGlobal('localStorage', { getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, v) } })
  const win = globalThis.window as unknown as Record<string, unknown>
  win.addEventListener = (k: string, f: () => void) => { if (k === 'blur') onBlur.add(f) }
  win.removeEventListener = (_: string, f: () => void) => { onBlur.delete(f) }
  h.told.length = 0
  h.can = true
  h.sessions = { c: { id: 'c', connected: true } }
  root = null
})
const stop = async () => { await act(async () => { root?.unmount() }); root = null }
afterEach(async () => {
  await stop()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

/** The app starts, with these alerts. */
async function start(...alerts: BackupAlert[]) {
  await stop()
  vi.resetModules()
  h.alerts = alerts
  const { useBackupAlertWatch } = await import('./alerts')
  Again = () => { useBackupAlertWatch(); return null }
  const Watch = Again
  root = createRoot(document.createElement('div'))
  await act(async () => { root!.render(<Watch />) })
  await act(async () => { await vi.advanceTimersByTimeAsync(20) })
}
/** Half an hour later. */
async function next(...alerts: BackupAlert[]) {
  h.alerts = alerts
  await act(async () => { await vi.advanceTimersByTimeAsync(30 * 60_000) })
}

describe('a weekly check that did not see all of scratch', () => {
  it('is told once, with nothing at risk, and opens what it found', async () => {
    await start(part)
    expect(h.told).toEqual([['Weekly check', 'words', { kind: 'backup', page: 'backup',
      params: { cluster: 'c', step: 'risk', scan: 's1' } }]])
    await next(weekly({ unseen: 'time', scan: 's2' }))
    await start(weekly({ unseen: 'stopped', scan: 's3' }))  // another week, the app started anew
    expect(h.told).toHaveLength(1)
  })
  it('is told again after one that saw everything', async () => {
    await start(part)
    await next(weekly())
    await next(part)
    expect(h.told).toHaveLength(2)
  })
  it('that did not finish opens the first step', async () => {
    await start(weekly({ unseen: 'failed' }))
    expect(h.told[0][2]).toMatchObject({ params: { cluster: 'c' } })
    expect((h.told[0][2] as { params: object }).params).not.toHaveProperty('step')
  })
  it('waits until you leave the window', async () => {
    h.can = false
    await start(part)
    expect(h.told).toEqual([])
    h.can = true
    await act(async () => { onBlur.forEach((f) => f()) })
    await act(async () => { onBlur.forEach((f) => f()) })
    expect(h.told).toHaveLength(1)
  })
})

describe('a folder that a weekly check did not read', () => {
  it('is told once, and a new one is told', async () => {
    await start(shut('a', 'b'))
    await next(shut('b', 'a'))
    await next(shut('a'))
    expect(h.told).toHaveLength(1)
    await start(shut('a', 'c'))
    expect(h.told).toHaveLength(2)
  })
  it('stays known through a check that stopped before it', async () => {
    await start(shut('a'))
    await next(part)
    await next(shut('a'))
    expect(h.told).toHaveLength(2)
  })
  it('of very many is not told each week for other names', async () => {
    const many = (from: number, count: number) =>
      weekly({ places: Array.from({ length: 100 }, (_, i) => `d${from + i}`), count })
    await start(many(0, 900))
    await next(many(500, 950))
    expect(h.told).toHaveLength(1)
    await next(many(0, 2000))
    expect(h.told).toHaveLength(2)
  })
})

it('a check that saw everything says nothing', async () => {
  await start(weekly({ title: '', text: '' }))
  expect(h.told).toEqual([])
})

const risk = (over: Partial<AtRiskAlert> = {}): AtRiskAlert => ({ cluster: 'c', kind: 'at_risk', scan: 's1', files: 3,
  bytes: 1, soonest_days: 1, top_folder: 'a', title: 'Scratch', text: '3 files', ...over })

describe('files at risk', () => {
  it('wait until they can be shown', async () => {
    h.can = false
    await start(risk())
    await start(risk())
    expect(h.told).toEqual([])
    h.can = true
    await next(risk())
    await next(risk())
    expect(h.told.map((x) => x[2])).toEqual([{ kind: 'backup', page: 'backup',
      params: { cluster: 'c', step: 'plan', scan: 's1' } }])
  })
  it('are told once for each check and cluster, also after a new start', async () => {
    await start(risk())
    await start(risk({ soonest_days: 0 }))  // the next day
    expect(h.told).toHaveLength(1)
    await start(risk({ scan: 's2' }), risk({ cluster: 'd' }))
    expect(h.told).toHaveLength(3)
    await start(risk())  // the newer one is not known now
    expect(h.told).toHaveLength(3)
  })
})

describe('a weekly check that runs no more', () => {
  const late = weekly({ unseen: 'late', last: 1_760_000_000, text: '' })
  it('is told once, with the day of the last one, and opens the first step', async () => {
    await start(late)
    await start(late)
    expect(h.told).toHaveLength(1)
    expect(h.told[0][1]).toMatch(/last ran on .*2025/)
    expect(h.told[0][2]).toEqual({ kind: 'backup', page: 'backup', params: { cluster: 'c' } })
  })
  it('is told again when it ran in between, and keeps what else was told', async () => {
    await start(shut('a'))
    await next(late)
    await next(shut('a'))
    expect(h.told).toHaveLength(2)
    await next(late)
    expect(h.told).toHaveLength(3)
  })
  it('that never ran has no day', async () => {
    await start(weekly({ unseen: 'late', last: 0, text: '' }))
    expect(h.told[0][1]).toMatch(/has not run yet/)
  })
})

it('a cluster that connects during a look is asked about at once', async () => {
  let answer: (a: unknown[]) => void = () => {}
  h.slow = () => new Promise((r) => { answer = r; h.slow = null })
  await start(risk({ cluster: 'd' }))
  expect(h.told).toEqual([])
  h.sessions = { ...h.sessions, d: { id: 'd', connected: true } }
  await act(async () => { root!.render(<Again />) })
  await act(async () => { answer([]); await vi.advanceTimersByTimeAsync(20) })
  expect(h.told).toHaveLength(1)
})
