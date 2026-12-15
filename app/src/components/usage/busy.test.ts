// 2026-12-12: "there is a part for showing how much the system is busy by showing the busyness of different
// partitions. Add sth like that"; "give an option that I can choose which partitions I want to see"
import { describe, expect, it } from 'vitest'

import { QUEUES_KEY, hiddenQueues, noneUp, percent, rememberHiddenQueues, share, toggledQueue, tone } from './busy'

describe('how busy a queue is', () => {
  it('is the share of its cores or GPUs in use', () => {
    expect(share({ used: 9737, total: 12032 })).toBeCloseTo(0.809, 2)
    expect(percent(share({ used: 9737, total: 12032 }))).toBe(81)
    expect(share({ used: 0, total: 256 })).toBe(0)
    expect(share({ used: 300, total: 256 })).toBe(1)  // never past the end of the bar
  })

  // review of PR 12: a queue with every node offline counted as full, a red "100% in use" card
  it('is none, not full, when no node of the queue is up', () => {
    expect(share({ used: 0, total: 0 })).toBe(0)
    expect(noneUp({ total: 0 })).toBe(true)
    expect(noneUp({ total: 128 })).toBe(false)
    expect(noneUp({ total: -1 })).toBe(true)  // never more than nothing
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
