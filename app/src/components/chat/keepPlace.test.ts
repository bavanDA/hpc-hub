// The view stays on the row you read while what is above it changes.
import { describe, expect, it } from 'vitest'

import { kept, placeOf } from './keepPlace'
import { topsOf } from './rowWindow'
import type { Item } from './model'

const NOTE = 20  // the note over the rows
const rows = (...tall: number[]) => tall.map((h, i) => ({ kind: 'text', id: `r${i}`, text: '', h }) as Item & { h: number })
const tops = (all: (Item & { h: number })[]) => topsOf(all, (it) => (it as Item & { h: number }).h)
const index = (all: Item[]) => new Map(all.map((it, i) => [it.id, i]))

describe('the view stays on the row you were reading', () => {
  it('moves by what came in above, not by what came in below meanwhile', () => {
    // the list grew by 800: 300 of earlier messages above, and 500 at the end as Claude went on meanwhile. Growing
    // the scroll by all 800 put you 500 past the row you were reading
    const was = rows(200, 300), place = placeOf(was, tops(was), 10, NOTE)
    expect(place).toEqual({ id: 'r0', at: 20 })  // the first row you see, not the note above it
    const now = [{ ...was[0], id: 'before', h: 300 }, ...was, { ...was[0], id: 'after', h: 500 }]
    expect(kept(place, index(now), tops(now), NOTE)).toBe(300)
  })

  it('moves by what a row above really takes, and by a note that comes over the rows', () => {
    const was = rows(50, 50, 200), place = placeOf(was, tops(was), 130, NOTE)
    expect(place?.id).toBe('r2')
    const now = rows(50, 90, 200)
    expect(kept(place, index(now), tops(now), NOTE + 34)).toBe(74)
  })

  it('moves nothing once that row is gone, or when there was none', () => {
    const was = rows(200, 100)
    expect(kept(placeOf(was, tops(was), 0, NOTE), index([]), tops([]), NOTE)).toBe(0)
    expect(kept(null, index(was), tops(was), NOTE)).toBe(0)
    expect(placeOf([], tops([]), 0, NOTE)).toBeNull()
  })

  it('takes the first row in view, whatever the scroll', () => {
    const all = rows(100, 300)
    expect(placeOf(all, tops(all), 150, NOTE)?.id).toBe('r1')
    expect(placeOf(all, tops(all), 9999, NOTE)?.id).toBe('r1')
  })
})
