// Property tests for file paths in agent replies (paths.ts). Past bugs (feature-test-plan.md A8): chat-path-links,
// chat-path-in-bold. Promises: paths.ts says a sentence's full stop is not part of a path, a path keeps its :line and
// :line:col, and resolve() makes a path whole "with . and .. worked out". Fixed seeds.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { findPaths, resolve, spot } from './paths'

const part = fc.stringMatching(/^[A-Za-z0-9_][\w+@%-]{0,11}$/)
const file = fc.tuple(part, fc.constantFrom('py', 'tex', 'md', 'csv', 'slurm', 'html', 'out', 'json'))
  .map(([p, e]) => `${p}.${e}`)
// a folder with no dot in its first part: "example.com/a.html" is an address, not a path (paths.ts)
const relative = fc.tuple(fc.array(part, { minLength: 1, maxLength: 4 }), file).map(([d, f]) => [...d, f].join('/'))
const absolute = fc.tuple(fc.constantFrom('/', '~/'), fc.array(part, { minLength: 1, maxLength: 5 }), file)
  .map(([root, d, f]) => root + [...d, f].join('/'))
const path = fc.oneof(relative, absolute)

describe('paths in a reply', () => {
  it('are found whole where they are, without the sentence\'s punctuation', async () => {
    await fc.assert(fc.property(path, fc.constantFrom('I put it at ', 'See (', 'Open "', ''),
      fc.constantFrom('', '.', ',', '!', ')', '"', '...'), fc.constantFrom('', ' for you', ' and more.'),
      (p, before, after, rest) => {
        const found = findPaths(`${before}${p}${after}${rest}`)
        expect(found.map((f) => ({ at: f.at, text: f.text, path: f.spot.path })))
          .toEqual([{ at: before.length, text: p, path: p }])
      }), { seed: 8101, numRuns: 500 })
  })

  it('keep their line and column', async () => {
    await fc.assert(fc.property(path, fc.integer({ min: 1, max: 99_999 }), fc.option(fc.integer({ min: 1, max: 999 })),
      (p, line, col) => {
        const text = col === null ? `${p}:${line}` : `${p}:${line}:${col}`
        expect(spot(text)).toEqual(col === null ? { path: p, line } : { path: p, line, col })
        expect(findPaths(`fails at ${text}.`).map((f) => f.spot)).toEqual([spot(text)])
      }), { seed: 8102, numRuns: 500 })
  })
})

// a path as an agent may write it: parts, ".", "..", empty parts from doubled slashes
const messy = fc.tuple(fc.constantFrom('', '/', '~/', './', '../'),
  fc.array(fc.oneof(part, fc.constantFrom('.', '..', '')), { maxLength: 8 }))
  .map(([root, parts]) => root + parts.join('/'))
const cwd = fc.oneof(fc.constant(''), absolute.map((p) => p.replace(/\/[^/]+$/, '')))

describe('resolve', () => {
  it('gives a whole path: from / or ~, with no ".", ".." or empty parts, the same when resolved again', async () => {
    await fc.assert(fc.property(messy, cwd, (p, dir) => {
      const got = resolve(p, dir)
      expect(got === '/' || got === '~' || got.startsWith('/') || got.startsWith('~/')).toBe(true)
      const parts = got.split('/').slice(1)
      if (got !== '/') expect(parts.every((x) => x !== '' && x !== '.' && x !== '..')).toBe(true)
      expect(resolve(got, dir)).toBe(got)
      expect(resolve(got, '/elsewhere')).toBe(got)
    }), { seed: 8103, numRuns: 1000 })
  })

  it('puts a plain relative path in the chat\'s folder, and ".." takes off one folder', async () => {
    await fc.assert(fc.property(relative, absolute, (rel, dir) => {
      expect(resolve(rel, dir)).toBe(`${dir}/${rel}`)
      expect(resolve(`../${rel}`, dir)).toBe(`${dir.replace(/\/[^/]+$/, '') || '/'}/${rel}`.replace('//', '/'))
    }), { seed: 8104, numRuns: 500 })
  })
})
