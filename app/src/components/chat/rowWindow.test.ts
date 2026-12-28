import { describe, expect, it } from 'vitest'

import type { Item } from './model'
import { between, guess, holds, joined, ROW_GAP, rowAt, topsOf } from './rowWindow'

const items = Array.from({ length: 5 }, (_, i) => ({ kind: 'text', id: `r${i}`, text: '' }) as Item)
const tops = topsOf(items, () => 100)

describe('which rows are near the screen', () => {
  it('finds the row at a height, the ends for one outside', () => {
    expect([-50, 0, 99, 100, 499, 5000].map((y) => rowAt(tops, y))).toEqual([0, 0, 0, 1, 4, 4])
    expect(rowAt(topsOf([], () => 0), 10)).toBe(0)
  })
  it('takes every row that shows between two heights', () => {
    expect(between(tops, 150, 320)).toEqual({ from: 1, to: 4 })
    expect(between(tops, -500, 9000)).toEqual({ from: 0, to: 5 })
    expect(between(topsOf([], () => 0), 0, 10)).toEqual({ from: 0, to: 0 })
  })
  it('makes runs that touch one, in order, inside the rows there are', () => {
    expect(joined([{ from: 8, to: 14 }, { from: -2, to: 3 }, { from: 3, to: 5 }, { from: 4, to: 4 }], 10))
      .toEqual([{ from: 0, to: 5 }, { from: 8, to: 10 }])
  })
  it('says whether a run is there whole', () => {
    const runs = [{ from: 0, to: 5 }, { from: 8, to: 10 }]
    expect(holds(runs, { from: 1, to: 5 })).toBe(true)
    expect(holds(runs, { from: 4, to: 9 })).toBe(false)
    expect(holds([], { from: 3, to: 3 })).toBe(true)
  })
})

describe('a row never drawn yet', () => {
  it('is guessed by its kind and its text', () => {
    const it = (kind: string, text: string) => guess({ kind, id: 'x', text } as Item)
    expect(it('text', 'a')).toBe(24 + ROW_GAP)
    expect(it('text', 'a\nb\nc')).toBe(72 + ROW_GAP)
    expect(it('text', 'x'.repeat(1000))).toBe(240 + ROW_GAP)
    expect(it('user', 'x'.repeat(150))).toBeGreaterThan(it('text', 'x'.repeat(150)))
    expect(it('note', 'x')).toBeLessThan(it('user', 'x'))
  })
})

describe('the guess for what a / command printed', () => {
  it('grows with its rows, as Printed.tsx draws them: 60 rows of /context were taken for one', () => {
    const note = (text: string) => guess({ kind: 'note', id: 'n', text })
    const rows = (n: number) => Array.from({ length: n }, (_, i) => `row ${i}`).join('\n')
    expect(note('Set model to opus')).toBe(ROW_GAP + 20)
    expect(note(rows(60))).toBe(ROW_GAP + 22 + 60 * 19.5)
    expect(note(rows(60)) - note(rows(10))).toBe(50 * 19.5)
  })
})
