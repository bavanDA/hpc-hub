// A file with mixed line ends, through the real CodeMirror document: only the lines you change may change.
import { EditorState } from '@codemirror/state'
import { describe, expect, it } from 'vitest'

import { editorText, keepEnds } from './lineEnds'

/** What the editor gives back for a text after a change (from, to, insert). */
function typed(text: string, from: number, to = from, insert = ''): string {
  return EditorState.create({ doc: text }).update({ changes: { from, to, insert } }).state.doc.toString()
}

describe('keepEnds', () => {
  it('gives an unchanged text back byte for byte', () => {
    for (const s of ['', '\r', 'a\r\nb\nc\r\n', 'a\rb\r\nc', '\r\n\n\r\n', 'a\r\r\nb\n']) expect(keepEnds(s, typed(s, 0))).toBe(s)
  })
  it('keeps the other lines after one typed letter', () => {
    expect(keepEnds('a\r\nb\nc\r\n', typed('a\r\nb\nc\r\n', 0, 0, 'x'))).toBe('xa\r\nb\nc\r\n')
  })
  it('keeps them around removed and added lines, and gives a new line the end of the one before', () => {
    expect(keepEnds('a\r\nb\nc\r\nd\n', 'a\nc\nd\n')).toBe('a\r\nc\r\nd\n')
    expect(keepEnds('a\r\nb\nc\r\nd\n', 'a\nnew\nb\nc\nd\n')).toBe('a\r\nnew\r\nb\nc\r\nd\n')
    expect(keepEnds('a\nb\r\nlast', 'a\nb\nlast\nmore')).toBe('a\nb\r\nlast\r\nmore')
  })
  it('gives a line that is typed back its own end again', () => {
    const s = 'a\nb\r\nc\n'
    expect(keepEnds(s, 'a\nc\n')).toBe('a\nc\n')
    expect(keepEnds(s, 'a\nb\nc\n')).toBe(s)
  })
  it('leaves a file without CRs alone', () => {
    expect(keepEnds('a\nb\n', 'a\nx\nb\n')).toBe('a\nx\nb\n')
  })
  it('keeps every untouched line in a big file changed at both ends', () => {
    const lines = Array.from({ length: 4000 }, (_, i) => (i % 3 ? `line ${i}` : '') + (i % 7 ? '\r\n' : '\n'))
    const now = editorText(lines.join('')).split('\n')
    now[1] = 'first'
    now[3998] = 'last'
    const want = lines.map((l, i) => i === 1 ? 'first\r\n' : i === 3998 ? 'last\r\n' : l).join('')
    expect(keepEnds(lines.join(''), now.join('\n'))).toBe(want)
  })
  it('is as quick with edits at both ends of a very long file as with one', () => {
    const was = Array.from({ length: 100_000 }, (_, i) => `line ${i}` + (i % 3 ? '\n' : '\r\n')).join('')
    const one = was.replace('line 1\n', 'first\nand more\n'), two = one.replace('line 99998\n', 'last\n')
    const time = (want: string) => {
      const now = editorText(want)
      return Math.min(...[1, 2, 3].map(() => {
        const start = performance.now()
        const got = keepEnds(was, now)
        const took = performance.now() - start
        expect(got === want).toBe(true)
        return took
      }))
    }
    time(one)  // warm
    expect(time(two)).toBeLessThan(6 * time(one) + 50)
  }, 60_000)
  it('never makes one line end of two', () => {
    expect(keepEnds('a\rb\n', 'a\n\n')).toBe('a\r\r\n')
  })
  it('changes nothing but line ends, whatever the edit', () => {
    let seed = 7
    const rnd = (n: number) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n }
    for (let k = 0; k < 3000; k++) {
      const was = Array.from({ length: rnd(12) }, () => 'ab'.slice(rnd(3)) + ['\n', '\r\n', '\r'][rnd(3)]).join('')
      const n = editorText(was).length
      const from = rnd(n + 1)
      const now = typed(was, from, from + rnd(n - from + 1), ['', 'x', '\n', 'a\nb'][rnd(4)])
      expect(editorText(keepEnds(was, now)), JSON.stringify([was, now])).toBe(now)
    }
  })
})
