// Property tests for links and file paths cut over terminal rows (wrappedLinks.ts). Past bugs (feature-test-plan.md
// A7): terminal-wrapped-link-not-clickable (2026-11-18, Claude's login link), page-path-wrapped,
// page-bar-cut-web-address.
// The promise is in wrappedLinks.ts: "Either way the whole link is one link, on every row it covers", and a sentence's
// full stop after a link or a path is not part of it. Fixed seeds.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { linksAt, pathsAt } from './wrappedLinks'

/** Rows of a terminal cols wide, every cell kept (as xterm's buffer gives them): text cut by the terminal's wrap. */
function wrapped(text: string, cols: number): string[] {
  const rows: string[] = []
  for (let i = 0; i < text.length; i += cols) rows.push(text.slice(i, i + cols).padEnd(cols, ' '))
  return rows
}
const reader = (rows: string[]) => (i: number) => rows[i]

// an address of the characters links have (RFC 3986), ending in one a sentence never ends with
const URL_CHARS = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~:/?#[]@!$&()*+,;=%'
const urlChar = fc.constantFrom(...URL_CHARS)
const host = fc.stringMatching(/^[a-z][a-z0-9-]{0,10}\.(edu|org|com)$/)
const address = fc.tuple(fc.constantFrom('http://', 'https://'), host,
  fc.array(urlChar, { maxLength: 160 }).map((cs) => cs.join('')), fc.constantFrom(...'abcXYZ019/'))
  .map(([scheme, h, rest, last]) => `${scheme}${h}/${rest}${last}`)
  // a link inside a link starts a new one (wrappedLinks.ts NEW_LINK): not this test's case
  .filter((u) => !/https?:\/\//.test(u.slice(8)))

// a file's path: folders of word characters, ".", "+", "@", "%", "-" (wrappedLinks.ts PATH), two parts at least
const part = fc.stringMatching(/^[\w+@%-][\w.+@%-]{0,14}$/).filter((p) => !/^\.+$/.test(p) && !p.endsWith('.'))
const path = fc.tuple(fc.constantFrom('/', '~/'), fc.array(part, { minLength: 2, maxLength: 8 }))
  .map(([root, parts]) => root + parts.join('/'))

describe('a link the terminal wrapped', () => {
  it('is the whole address, once, on every row it covers, at any width and after any words', async () => {
    await fc.assert(fc.property(address, fc.integer({ min: 20, max: 200 }), fc.stringMatching(/^[A-Za-z ]{0,30}$/),
      fc.constantFrom('', '.', ')', '!'), (url, cols, words, stop) => {
        const before = words ? `${words.trimEnd()} ` : ''
        const rows = [...wrapped(`${before}${url}${stop}`, cols), ' '.repeat(cols)]
        const first = Math.floor(before.length / cols), covers = Math.floor((before.length + url.length - 1) / cols)
        for (let y = 0; y < first; y++) expect(linksAt(reader(rows), cols, y)).toEqual([])
        for (let y = first; y <= covers; y++) {
          const found = linksAt(reader(rows), cols, y)
          expect(found.map((f) => f.url)).toEqual([url])
          expect(found[0].start).toEqual({ x: (before.length % cols) + 1, y: first })
          expect(found[0].end).toEqual({ x: ((before.length + url.length - 1) % cols) + 1, y: covers })
        }
        expect(linksAt(reader(rows), cols, covers + 1)).toEqual([])
      }), { seed: 7101, numRuns: 400 })
  })

  it('stays one link when a program indents every row of it (a padded box, Claude Code sign-in)', async () => {
    await fc.assert(fc.property(address, fc.integer({ min: 30, max: 120 }), fc.integer({ min: 0, max: 8 }),
      fc.integer({ min: 1, max: 3 }), (url, cols, indent, edge) => {
        const width = cols - indent - edge  // the box's inside
        const pad = ' '.repeat(indent)
        const rows = [...(url.match(new RegExp(`.{1,${width}}`, 'g')) ?? [])].map((r) => (pad + r).padEnd(cols, ' '))
        rows.push(' '.repeat(cols))
        for (let y = 0; y < rows.length - 1; y++) {
          expect(linksAt(reader(rows), cols, y).map((f) => f.url)).toEqual([url])
        }
      }), { seed: 7102, numRuns: 400 })
  })
})

describe('a file path the terminal wrapped', () => {
  it('is the whole path, without the sentence\'s full stop, on every row it covers', async () => {
    await fc.assert(fc.property(path, fc.integer({ min: 20, max: 160 }), fc.constantFrom('', '.'),
      fc.constantFrom('Wrote ', 'Saved to ', '(', '"', ''), (p, cols, stop, lead) => {
        const rows = [...wrapped(`${lead}${p}${stop}`, cols), ' '.repeat(cols)]
        const covers = Math.floor((lead.length + p.length - 1) / cols)
        for (let y = 0; y <= covers; y++) expect(pathsAt(reader(rows), cols, y).map((f) => f.url)).toEqual([p])
      }), { seed: 7103, numRuns: 400 })
  })

  it('is never found inside an address, wrapped or not', async () => {
    await fc.assert(fc.property(host, path, fc.integer({ min: 20, max: 160 }), (h, p, cols) => {
      const url = `https://${h}${p.startsWith('~') ? p.slice(1) : p}`
      const rows = [...wrapped(`Open ${url} now`, cols), ' '.repeat(cols)]
      for (let y = 0; y < rows.length; y++) expect(pathsAt(reader(rows), cols, y)).toEqual([])
    }), { seed: 7104, numRuns: 300 })
  })
})
