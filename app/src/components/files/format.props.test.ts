// Property tests for the Files page's helpers (format.ts): paths on the cluster, sizes, sorting. Promises are its
// doc comments ("12 bytes, 2 kB, 1.2 MB: powers of 1000, no ".0"", "Folders first, then by the column, reversed when
// desc") and feature-test-plan.md A12 (names with spaces, quotes, unicode, a leading dash round-trip). Fixed seeds.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import type { Entry } from '../../types/files'
import { basename, ext, join, kindOf, parent, size, sorted } from './format'

// a file name as Linux allows it: anything but "/" and NUL, never "." or ".."
const name = fc.string({ minLength: 1, maxLength: 20, unit: 'grapheme' })
  .filter((s) => !s.includes('/') && !s.includes('\0') && s !== '.' && s !== '..')
const folder = fc.array(name, { maxLength: 6 }).map((parts) => `/${parts.join('/')}`)

describe('paths', () => {
  it('a name joined to a folder has that folder as its parent and that name as its basename', async () => {
    await fc.assert(fc.property(folder, name, fc.boolean(), (dir, n, slash) => {
      const d = slash && dir !== '/' ? `${dir}/` : dir
      const p = join(d, n)
      expect(parent(p)).toBe(dir)
      expect(basename(p)).toBe(n)
    }), { seed: 6101, numRuns: 500 })
  })

  it('going up from any folder reaches / in one step a part, each step a shorter path', async () => {
    await fc.assert(fc.property(folder, (dir) => {
      const depth = dir === '/' ? 0 : dir.split('/').length - 1
      let p = dir
      for (let i = 0; i < depth; i++) {
        const up = parent(p)
        expect(up.length).toBeLessThan(p.length)
        p = up
      }
      expect(p).toBe('/')
      expect(parent('/')).toBe('/')
    }), { seed: 6102, numRuns: 500 })
  })
})

describe('kinds', () => {
  it('a name\'s kind does not depend on the case of its letters (results.PDF is a PDF)', async () => {
    const ascii = fc.stringMatching(/^[A-Za-z0-9_-]{1,10}(\.[A-Za-z0-9]{1,6}){0,2}$/)
    await fc.assert(fc.property(ascii, (n) => {
      expect(kindOf(n.toUpperCase())).toBe(kindOf(n.toLowerCase()))
      expect(ext(n)).toBe(ext(n).toLowerCase())
      expect(n.toLowerCase().endsWith(ext(n))).toBe(true)
    }), { seed: 6103, numRuns: 500 })
  })
})

/** "1.2 MB" read back as bytes. */
function bytesOf(text: string): { value: number; unit: string; bytes: number } {
  const m = /^([\d,.]+) (bytes?|kB|MB|GB|TB|PB)$/.exec(text)
  expect(m, text).not.toBeNull()
  const power = { byte: 0, bytes: 0, kB: 1, MB: 2, GB: 3, TB: 4, PB: 5 }[m![2]]!
  const value = Number(m![1].replaceAll(',', ''))
  return { value, unit: m![2], bytes: value * 1000 ** power }
}

const bytes = fc.oneof(fc.integer({ min: 0, max: 2 ** 53 - 1 }), fc.integer({ min: 0, max: 5000 }),
  fc.integer({ min: 1, max: 15 }).chain((e) => fc.integer({ min: Math.max(0, 10 ** e - 600), max: 10 ** e + 600 })))

describe('sizes', () => {
  it('say the size to within the rounding shown, in powers of 1000, never with ".0"', async () => {
    await fc.assert(fc.property(bytes, (n) => {
      const text = size(n)
      const { bytes: back } = bytesOf(text)
      expect(text).toMatch(/^(\d+|\d+\.[1-9]) /)  // one decimal at most, and never ".0"
      if (n < 1000) expect(back).toBe(n)
      else expect(Math.abs(back - n) / n).toBeLessThanOrEqual(0.05 + 1e-9)
    }), { seed: 6104, numRuns: 1000 })
  })

  it('never say more than the size above them (a bigger file never shows smaller)', async () => {
    await fc.assert(fc.property(bytes, fc.integer({ min: 1, max: 10 ** 9 }), (n, more) => {
      expect(bytesOf(size(n + more)).bytes).toBeGreaterThanOrEqual(bytesOf(size(n)).bytes)
    }), { seed: 6105, numRuns: 1000 })
  })

  // Bug: from 999,500 bytes up to 999,999 (and the same just under each 1000 of the next units), the number is
  // rounded after the unit is picked, so the page says "1000 kB" where "1 MB" is meant: size(999_999) is
  // "1000 kB", size(999_999_999) is "1000 MB". Each unit's number should stay under 1000 (powers of 1000).
  it.fails('keep each number under 1000 by moving to the next unit', async () => {
    await fc.assert(fc.property(fc.integer({ min: 1, max: 4 }).chain((e) =>
      fc.integer({ min: 1000 ** e * 999.5, max: 1000 ** (e + 1) - 1 })), (n) => {
      expect(bytesOf(size(n)).value).toBeLessThan(1000)
    }), { seed: 6106, numRuns: 200 })
  })
})

const entry = fc.record({
  name: fc.string({ minLength: 1, maxLength: 8 }), kind: fc.constantFrom('d', 'f', 'l'),
  size: fc.nat({ max: 10 ** 9 }), mtime: fc.nat({ max: 2 * 10 ** 9 }),
})

describe('sorting', () => {
  it('keeps every entry, folders first, each part in the column\'s order, reversed when desc', async () => {
    await fc.assert(fc.property(fc.array(entry, { maxLength: 30 }), fc.constantFrom('name', 'size', 'mtime'),
      fc.boolean(), (entries: Entry[], key, desc) => {
        const got = sorted(entries, { key, desc } as Parameters<typeof sorted>[1])
        expect([...got].sort(byAll)).toEqual([...entries].sort(byAll))
        const firstFile = got.findIndex((e) => e.kind !== 'd')
        if (firstFile >= 0) expect(got.slice(firstFile).every((e) => e.kind !== 'd')).toBe(true)
        const val = (e: Entry) => (key === 'name' ? e.name.toLowerCase()
          : key === 'size' ? (e.kind === 'd' ? -1 : e.size) : e.mtime)
        for (let i = 1; i < got.length; i++) {
          if ((got[i - 1].kind === 'd') !== (got[i].kind === 'd')) continue
          const [a, b] = [val(got[i - 1]), val(got[i])]
          expect(desc ? a >= b : a <= b).toBe(true)
        }
      }), { seed: 6107, numRuns: 500 })
  })
})

function byAll(a: Entry, b: Entry): number {
  const x = JSON.stringify(a), y = JSON.stringify(b)
  return x < y ? -1 : x > y ? 1 : 0
}
