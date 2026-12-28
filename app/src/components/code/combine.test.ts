// Compare starts from the cluster's version with your changes on top, so a co-author's new lines are never dropped.
import { describe, expect, it } from 'vitest'

import { arrived, combine } from './combine'
import { keepEnds } from './lineEnds'

const FROM = 'title\nintro\nmethod\nend\n'

describe('your changes on top of the version of the cluster', () => {
  it('keeps lines a co-author added, and yours', () => {
    expect(combine(FROM, 'title\nintro, mine\nmethod\nend\n', 'title\nintro\nmethod\nco-author\nend\n'))
      .toBe('title\nintro, mine\nmethod\nco-author\nend\n')
  })
  it('keeps both when you changed the same line, theirs first', () => {
    expect(combine(FROM, 'title\nintro, mine\nmethod\nend\n', 'title\nintro, theirs\nmethod\nend\n'))
      .toBe('title\nintro, theirs\nintro, mine\nmethod\nend\n')
  })
  it('leaves out what either of you deleted', () => {
    expect(combine(FROM, 'title\nmethod\nend\n', 'title\nintro\nend\n')).toBe('title\nend\n')
  })
  it('has the same change once', () => {
    expect(combine(FROM, 'title\nnew\nintro\nmethod\nend\nx\n', 'title\nnew\nintro\nmethod\nend\n'))
      .toBe('title\nnew\nintro\nmethod\nend\nx\n')
  })
  it('compares lines, not their ends', () => {
    expect(keepEnds('a\r\nb\nc\r\n', combine('a\r\nb\n', 'a\r\nB\n', 'a\r\nb\nc\r\n'))).toBe('a\r\nB\nc\r\n')
  })
  it('never loses a line one of you wrote', () => {
    let s = 7
    const rnd = (n: number) => { s = (Math.imul(s, 1103515245) + 12345) & 0x7fffffff; return (s >> 8) % n }
    for (let round = 0; round < 400; round++) {
      const from = Array.from({ length: rnd(8) }, () => 'abc'[rnd(3)])
      const wrote: string[] = []
      const edited = (who: string) => {
        const out = [...from]
        for (let k = rnd(4); k > 0; k--) {
          const line = `${who}${k}`
          wrote.push(line)
          out.splice(rnd(out.length + 1), rnd(3) ? 0 : 1, line)
        }
        return out
      }
      const mine = edited('me'), theirs = edited('them')
      const got = combine(from.join('\n'), mine.join('\n'), theirs.join('\n')).split('\n')
      const lost = wrote.filter((line) => (mine.includes(line) || theirs.includes(line)) && !got.includes(line))
      expect(lost, JSON.stringify({ from, mine, theirs, got })).toEqual([])
      expect(combine(from.join('\n'), from.join('\n'), theirs.join('\n'))).toBe(theirs.join('\n'))
      expect(combine(from.join('\n'), mine.join('\n'), from.join('\n'))).toBe(mine.join('\n'))
    }
  })
})

describe('a save whose answer was lost', () => {
  const there = { path: '/a', sha: 's', mtime: 1, size: 1, writable: true, readonly_reason: '', lossy: false }
  it('is known by its text, whatever its line ends', () => {
    expect(arrived(['a\n', 'a\nb\n'], 'crlf', { ...there, text: 'a\nb\n', eol: 'crlf' })).toBe('a\nb\n')
    expect(arrived(['a\r\n'], 'lf', { ...there, text: 'a\n', eol: 'crlf' })).toBe('a\r\n')
    expect(arrived(['a\n'], 'crlf', { ...there, text: 'a\n', eol: 'lf' })).toBeUndefined()
    expect(arrived(['a\n'], 'lf', { ...there, text: 'b\n', eol: 'lf' })).toBeUndefined()
  })
})
