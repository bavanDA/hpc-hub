// 2026-12-12: "there is a part for showing how much the system is busy by showing the busyness of different
// partitions. Add sth like that"
import { describe, expect, it } from 'vitest'

import { KEY, QUEUES_KEY, hiddenQueues, loadOpen, percent, rememberHiddenQueues, rememberLoadOpen, share, toggledQueue,
  tone } from './load'

describe('how busy a queue is', () => {
  it('is the share of its cores or GPUs in use', () => {
    expect(share({ used: 9737, total: 12032 })).toBeCloseTo(0.809, 2)
    expect(percent(share({ used: 9737, total: 12032 }))).toBe(81)
    expect(share({ used: 0, total: 256 })).toBe(0)
    expect(share({ used: 300, total: 256 })).toBe(1)  // never past the end of the bar
    expect(share({ used: 0, total: 0 })).toBe(1)  // every node offline: nothing to give
  })

  it('shows green with room, amber when most is taken, red when all is', () => {
    expect(tone(0.47)).toBe('ok')
    expect(tone(0.81)).toBe('warn')
    expect(tone(1)).toBe('bad')
    expect(tone(0.95)).toBe('bad')
  })
})

describe('which queues show', () => {
  it('is remembered per cluster, as the unticked ones, so a new queue shows by itself', () => {
    const m: Record<string, string> = {}
    const store = { getItem: (k: string) => m[k] ?? null, setItem: (k: string, v: string) => { m[k] = v } }
    expect(hiddenQueues('wulver', store)).toEqual(new Set())
    const hidden = toggledQueue(toggledQueue(new Set(), 'debug'), 'bigmem')
    rememberHiddenQueues('wulver', hidden, store)
    expect(m[`${QUEUES_KEY}.wulver`]).toBe('["debug","bigmem"]')
    expect(hiddenQueues('wulver', store)).toEqual(new Set(['debug', 'bigmem']))
    expect(hiddenQueues('delta', store)).toEqual(new Set())
    expect(toggledQueue(hidden, 'debug')).toEqual(new Set(['bigmem']))
    m[`${QUEUES_KEY}.wulver`] = '{"not": "a list"}'
    expect(hiddenQueues('wulver', store)).toEqual(new Set())
    expect(hiddenQueues('wulver', null)).toEqual(new Set())
  })
})

describe('the panel', () => {
  it('is open until closed, and that is remembered', () => {
    const m: Record<string, string> = {}
    const store = { getItem: (k: string) => m[k] ?? null, setItem: (k: string, v: string) => { m[k] = v } }
    expect(loadOpen(store)).toBe(true)
    rememberLoadOpen(false, store)
    expect(m[KEY]).toBe('closed')
    expect(loadOpen(store)).toBe(false)
    rememberLoadOpen(true, store)
    expect(loadOpen(store)).toBe(true)
    expect(loadOpen(null)).toBe(true)
  })
})
