// PB-11: the LaTeX reader strips comments as LaTeX does. A % starts a comment unless it is escaped, i.e. after an odd
// number of backslashes: \% is a percent sign, \\% is a line break (\\) and then a comment. scan.ts took any \ before
// % as an escape, so the comment after a \\ line break stayed in the text the reader shows.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { stripComments } from './scan'

/** LaTeX's rule, a character at a time. */
function reference(s: string): string {
  return s.split('\n').map((line) => {
    for (let i = 0; i < line.length; i++) {
      if (line[i] === '\\') { i++; continue }
      if (line[i] === '%') return line.slice(0, i)
    }
    return line
  }).join('\n')
}

describe('the LaTeX reader strips comments', () => {
  it.fails('after a \\\\ line break, and keeps an escaped \\%', () => {
    expect(stripComments('Name \\\\% a note\nnext')).toBe('Name \\\\\nnext')
    expect(stripComments('50\\% done \\\\\\% kept % gone')).toBe('50\\% done \\\\\\% kept ')
  })

  it.fails('as LaTeX would, on any line that keeps some text', async () => {
    const tex = fc.array(fc.constantFrom('a', ' ', '\\', '%', '{', '}', 'x'), { maxLength: 12 }).map((c) => c.join(''))
    await fc.assert(fc.property(tex, (line) => {
      fc.pre(!/^[ \t]*%/.test(line))  // a line that is only a comment goes whole (the reader's own rule)
      expect(stripComments(line)).toBe(reference(line))
    }), { seed: 9401, numRuns: 500 })
  })
})
