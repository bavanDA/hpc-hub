import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const calls = vi.hoisted(() => [] as { method: string; params: Record<string, unknown> }[])
const answer = vi.hoisted(() => ({ window: null as unknown, outline: null as unknown }))

vi.mock('../../../rpc', () => ({
  call: vi.fn(async (method: string, params: Record<string, unknown>) => {
    calls.push({ method, params })
    if (method === 'terminals.history') return answer.window
    if (method === 'terminals.outline') return answer.outline
    if (method === 'terminals.marks') return { marks: [], ended: false }
    return null
  }),
}))
vi.mock('../../../theme', () => ({ isDark: () => false, onThemeChange: () => () => {} }))

import type { Tab } from '../tabs'
import { CHUNK, HistoryView, blockAround, stepFrom } from './view'

const flush = () => vi.advanceTimersByTimeAsync(0)
// an opened view reads a moment later: with real timers that came in a later test, on a slow computer
beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })
const win = (extra: object = {}) => ({ start: 0, rows: ['a'], total: 1000, history: 960, limit: 50000, height: 40,
  width: 80, alternate: false, in_mode: false, ...extra })
const tab = { key: 'wulver/x', cluster: 'wulver', session: 'x', node: 'n1', pty: null, ended: false,
  term: { focus: () => {} } } as unknown as Tab
const made = (rows: Record<number, string>) => (y: number) => y in rows ? !rows[y].trim() : undefined

describe('blockAround', () => {
  it('grows to the non blank lines around the row', () => {
    expect(blockAround(2, made({ 0: 'x', 1: 'a', 2: 'b', 3: 'c', 4: ' ' }))).toEqual([0, 3])
  })

  it('stops at unknown lines and at blank ones', () => {
    expect(blockAround(1, made({ 1: 'a' }))).toEqual([1, 1])
    expect(blockAround(1, made({ 1: ' ' }))).toEqual([1, 1])
  })
})

describe('stepFrom', () => {
  it('finds the next row, or the one before, or none', () => {
    expect(stepFrom([10, 20, 30], 15, 1)).toBe(20)
    expect(stepFrom([10, 20, 30], 15, -1)).toBe(10)
    expect(stepFrom([10, 20], 25, 1)).toBeUndefined()
  })
})

describe('HistoryView', () => {
  beforeEach(() => { calls.length = 0; answer.window = win(); answer.outline = { ...win(), map: [], prompts: [] } })

  it('a scroll up asks the end of the history and opens the reading copy', async () => {
    const v = new HistoryView(tab)
    expect(v.wheel(-120)).toBe(true)
    await flush()
    expect(calls[0]).toMatchObject({ method: 'terminals.history', params: { start: null, count: CHUNK } })
    expect(v.reading).toBe(true)
    expect(v.top).toBeLessThan(1000)
  })

  it('a full screen program keeps the wheel for tmux', async () => {
    answer.window = win({ alternate: true })
    const v = new HistoryView(tab)
    v.wheel(-120)
    await flush()
    expect(v.reading).toBe(false)
    expect(v.wheel(-120)).toBe(false)  // passes straight through now
  })

  it('a session gone says ended, and does not open', async () => {
    answer.window = { gone: true }
    const v = new HistoryView(tab)
    v.wheel(-120)
    await flush()
    expect(v.ended).toBe(true)
    expect(v.reading).toBe(false)
  })

  // 2026-12-17 report: an agent's tab said "This session has ended" while its agent ran. The tab's terminal starts
  // before its session exists on the node, so the first look found nothing, and nothing looked again.
  it('a running tab is not ended while its session is still starting, and the next look reads again', async () => {
    const running = { ...tab, key: 'wulver/starting', pty: 7 } as unknown as Tab
    answer.outline = { gone: true }
    const v = new HistoryView(running)
    v.refresh()
    await flush()
    expect(v.ended).toBe(false)
    answer.outline = { ...win(), map: [], prompts: [] }
    calls.length = 0
    v.refresh()
    await flush()
    expect(calls.some((c) => c.method === 'terminals.outline')).toBe(true)
    expect(v.ended).toBe(false)
  })

  it('reads only when you read: no calls until opened, windows bounded', async () => {
    const v = new HistoryView(tab)
    expect(calls).toHaveLength(0)
    v.total = 2000
    v.visibleRows = 30
    v.openAt(900)
    await vi.advanceTimersByTimeAsync(200)
    const reads = calls.filter((c) => c.method === 'terminals.history')
    expect(reads.length).toBeGreaterThan(0)
    expect(reads.length).toBeLessThanOrEqual(3)
    reads.forEach((r) => expect(r.params.count).toBe(CHUNK))
  })

  it('trimming drops what it has read, since every line moved', async () => {
    const v = new HistoryView(tab)
    answer.window = win({ start: 100, rows: ['old'], total: 2000, history: 1960 })
    v.total = 2000; v.history = 1960; v.visibleRows = 20
    await (v as unknown as { fetchChunk: (s: number) => Promise<void> }).fetchChunk(100)
    expect(v.rowAt(100)?.plain).toBe('old')
    answer.window = win({ start: 200, rows: ['new'], total: 1800, history: 1760 })
    await (v as unknown as { fetchChunk: (s: number) => Promise<void> }).fetchChunk(200)
    expect(v.rowAt(100)).toBeUndefined()
    expect(v.rowAt(200)?.plain).toBe('new')
  })
})

describe('marks', () => {
  beforeEach(() => { calls.length = 0 })

  it('sends only what the backend takes when adding a mark', async () => {
    await new HistoryView(tab).addMark('Results', { start: 3, rows: 2, text: 'a' })
    const sent = calls.find((c) => c.method === 'terminals.mark_add')!.params
    expect(Object.keys(sent).sort()).toEqual(['cluster', 'line', 'name', 'rows', 'session', 'text'])
  })
})


describe('new output while reading', () => {
  beforeEach(() => { calls.length = 0 })

  it('counts lines from tmux, not line feeds (a redraw in place adds none)', async () => {
    vi.useFakeTimers()
    try {
      const v = new HistoryView(tab)
      answer.window = win()
      v.openAt(500)
      for (let i = 0; i < 200; i++) v.noteOutput()  // Claude's status line redrawn 200 times
      expect(v.total).toBe(0)  // nothing guessed from line feeds
      await vi.runAllTimersAsync()
      const asked = calls.filter((c) => c.method === 'terminals.history' && c.params.start === null)
      expect(asked).toHaveLength(1)  // one look, however many line feeds came
      answer.window = win({ total: 1003, history: 963 })
      v.noteOutput()
      await vi.advanceTimersByTimeAsync(2000)
      expect(v.total).toBe(1003)
      expect(v.newLines).toBe(1003 - 0)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('jumping between prompts', () => {
  it('goes up and back down one prompt at a time, then down to live', () => {
    const v = new HistoryView(tab)
    v.total = 1000
    v.visibleRows = 30
    v.prompts = [100, 200, 300]
    expect(v.jumpPrompt(-1)).toBe(300)
    expect(v.jumpPrompt(-1)).toBe(200)
    expect(v.jumpPrompt(1)).toBe(300)  // down again: the next one, not the one it is on
    expect(v.reading).toBe(true)
    expect(v.jumpPrompt(1)).toBeUndefined()  // none below: back to the live terminal
    expect(v.reading).toBe(false)
  })

  it('steps from a prompt near the end even when the view could not scroll that far', () => {
    const v = new HistoryView(tab)
    v.total = 1000
    v.visibleRows = 30
    v.prompts = [500, 990, 995]
    expect(v.jumpPrompt(-1)).toBe(995)
    expect(v.jumpPrompt(-1)).toBe(990)
    expect(v.jumpPrompt(1)).toBe(995)
  })

  it('marks step the same way, both directions', () => {
    const v = new HistoryView(tab)
    v.total = 1000
    v.visibleRows = 30
    v.marks = [{ id: 'a', name: 'a', line: 100, rows: 1, live: true }, { id: 'b', name: 'b', line: 400, rows: 1, live: true }] as never
    expect(v.jumpMark(-1)?.id).toBe('b')
    expect(v.jumpMark(-1)?.id).toBe('a')
    expect(v.jumpMark(1)?.id).toBe('b')
  })

  it('lines near the end stay on screen while an agent keeps writing, and are read again', async () => {
    // 2026-11-18: scrolled a little up while Claude wrote (+13), the lines under a table went blank and stayed blank
    vi.useFakeTimers()
    try {
      const v = new HistoryView(tab)
      answer.window = win({ start: 800, rows: Array.from({ length: CHUNK }, (_, i) => `line ${800 + i}`) })
      v.wheel(-120)
      await vi.advanceTimersByTimeAsync(0)
      v.scrolled(900)  // up from the end, not at the bottom: the table is at rows 960 to 980
      await vi.advanceTimersByTimeAsync(200)
      expect(v.rowAt(970)?.plain).toBe('line 970')

      calls.length = 0
      answer.window = win({ total: 1013, history: 973, start: 0, rows: ['x'] })  // 13 new lines
      v.noteOutput()
      await vi.advanceTimersByTimeAsync(2000)
      expect(v.rowAt(970)?.plain).toBe('line 970')  // still shown, not blank
      const reads = calls.filter((c) => c.method === 'terminals.history' && c.params.start !== null)
      expect(reads.map((c) => c.params.start)).toContain(800)  // and read again
    } finally {
      vi.useRealTimers()
    }
  })
})
