// Property tests for the terminal's monitor bar (monitorFormat.ts): "in the app's units: kB, "2 h 47 min"", sizes
// counted in thousands with one decimal below 100 (monitorFormat.test.ts), the two biggest units of a duration, and
// the levels at 80 and 90 percent. Past bug monitor-bar-frozen (feature-test-plan.md A7). Fixed seeds.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { duration, level, size, usedOf } from './monitorFormat'

const POWER: Record<string, number> = { B: 0, kB: 1, MB: 2, GB: 3, TB: 4 }
function back(text: string): { value: number; bytes: number } {
  const m = /^(\d+(?:\.\d)?) (B|kB|MB|GB|TB)$/.exec(text)
  expect(m, text).not.toBeNull()
  return { value: Number(m![1]), bytes: Number(m![1]) * 1000 ** POWER[m![2]] }
}
// byte counts and rates (a rate is bytes a second, so it need not be whole), many near each unit's edge
const bytes = fc.oneof(fc.double({ min: 0, max: 1e15, noNaN: true }), fc.integer({ min: 0, max: 2 ** 53 - 1 }),
  fc.constantFrom(0, 100, 999, 1000, 99_940, 100_000, 999_499, 1e6, 1e9),
  fc.integer({ min: 1, max: 4 }).chain((e) =>
    fc.double({ min: 1000 ** e * 0.999, max: 1000 ** e * 1.001, noNaN: true })))

describe('sizes and rates', () => {
  it('say the number to within the rounding shown, and a bigger number never shows smaller', async () => {
    await fc.assert(fc.property(bytes, fc.double({ min: 0, max: 1e9, noNaN: true }), (n, more) => {
      const text = size(n), got = back(text)
      // bytes whole; one decimal below 100 of a unit, none from 100 (99.95 to 100 rounds up to "100.0": the edge
      // the bug below is about)
      const unit = text.split(' ')[1], exact = n / 1000 ** POWER[unit]
      if (unit === 'B' || exact >= 100) expect(text).not.toContain('.')
      else if (exact < 99.95) expect(text).toMatch(/^\d+\.\d /)
      expect(Math.abs(got.bytes - n)).toBeLessThanOrEqual(Math.max(0.5, n * 0.05))
      expect(back(size(n + more)).bytes).toBeGreaterThanOrEqual(got.bytes)
    }), { seed: 9201, numRuns: 1000 })
  })

  it('used of total names the unit once when both have it, and always ends in the total', async () => {
    await fc.assert(fc.property(bytes, bytes, (a, b) => {
      const text = usedOf(a, b)
      expect(text.endsWith(` / ${size(b)}`)).toBe(true)
      const [used] = text.split(' / ')
      if (size(a).split(' ')[1] === size(b).split(' ')[1]) expect(used).toBe(size(a).split(' ')[0])
      else expect(used).toBe(size(a))
    }), { seed: 9202, numRuns: 500 })
  })

  // Bug: the unit is picked before the number is rounded, so from 999.5 of a unit up to 1000 the bar says "1000 B",
  // "1000 kB" (size(999_960)), "1000 MB" or "1000 GB" where the next unit's "1.0" is meant. Counting in thousands,
  // each number but the last unit's stays under 1000.
  it.fails('keep each number under 1000 by moving to the next unit', async () => {
    await fc.assert(fc.property(fc.integer({ min: 0, max: 3 }).chain((e) =>
      fc.double({ min: 1000 ** e * 999.5, max: 1000 ** (e + 1) * 0.99999, noNaN: true })), (n) => {
      expect(back(size(n)).value).toBeLessThan(1000)
    }), { seed: 9203, numRuns: 200 })
  })
})

describe('durations', () => {
  it('show the two biggest units, from minutes up', async () => {
    await fc.assert(fc.property(fc.oneof(fc.integer({ min: 0, max: 400 * 86400 }), fc.integer({ min: 0, max: 7200 })),
      (s) => {
        const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60)
        expect(duration(s)).toBe(d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`)
      }), { seed: 9204, numRuns: 1000 })
  })

  it('levels: nothing under 80 percent, warn from 80, high from 90', async () => {
    await fc.assert(fc.property(fc.oneof(fc.double({ min: -10, max: 200, noNaN: true }),
      fc.constantFrom(79.99, 80, 89.99, 90, 100)), (p) => {
      expect(level(p)).toBe(p < 80 ? '' : p < 90 ? 'warn' : 'high')
    }), { seed: 9205, numRuns: 500 })
  })
})
