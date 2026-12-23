// Long texts of one sign again and again held the window up for seconds: the patterns that read them started over at
// each sign. The steps that took their place find the same as those patterns did (kept here to compare with), and
// read a long text in no time.
import * as fc from 'fast-check'
import { describe, expect, it, vi } from 'vitest'

vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })  // platform.ts looks at window

import { nameOf, splitFiles } from './components/chat/pasteFile'
import { findPaths, spot } from './components/chat/paths'
import { keepEnds } from './components/code/lineEnds'
import { compilerSpot } from './components/code/logSpot'
import { basename, parent } from './components/files/format'
import { parseCites } from './components/latex/history/ask/cite'
import { bibKeys, labels } from './components/latex/issues'
import { filePath } from './components/markdown/safe'
import { texDelims } from './components/markdown/tex'
import { bibitems } from './components/reader/latex/bib'
import { citedIn } from './components/reader/latex/load'
import { mathFor } from './components/reader/latex/math'
import { Paper } from './components/reader/latex/paper'
import { parseRows, stripped } from './components/terminals/history/sgr'
import { asPath, linksAt } from './components/terminals/wrappedLinks'
import { dropEnd, nextOf, replaceBraced } from './text'

// -- the patterns as they were
const PIECE = new RegExp([
  /(`+)[^`][\s\S]*?(?<!`)\1(?!`)/.source,
  /\\\[([\s\S]+?)\\\]/.source,
  /\\\((.+?)\\\)/.source,
  /\$\$[\s\S]+?\$\$/.source,
  /\\\$/.source,
  /(?<![\\$\w])\$(?=[^\s$])[^$\n]*?[^\s\\$]\$(?![\w$])/.source,
  /\$/.source,
].join('|'), 'g')
const oldProse = (text: string) => text.replace(PIECE, (all: string, ticks: string | undefined,
  display: string | undefined, inline: string | undefined) => {
  if (ticks) return all
  if (display !== undefined) return display.trim() ? `$$${display}$$` : all
  if (inline !== undefined) return inline.trim() ? `$${inline.trim()}$` : all
  return all === '$' ? '\\$' : all
})
const PLACE = String.raw`\/(?:tmp|\.hpc-hub)\/pasted\/`
const LAST = new RegExp(String.raw`(?:^|\s)(?:"(\/[^"\n]*${PLACE}[^"\/\n]+)"|`
  + String.raw`(\/\S*${PLACE}[^\s"\/]+|\/(?:tmp|\.hpc-hub)\/pasted\/[^\s"\/]+))\s*$`)
function oldFiles(text: string) {
  const files: string[] = []
  let rest = text
  for (let m = LAST.exec(rest); m; m = LAST.exec(rest)) {
    files.unshift(m[1] ?? m[2])
    rest = rest.slice(0, m.index)
  }
  return { rest, files }
}
const COMPILER = new RegExp(String.raw`((?:\/|\.{1,2}\/|~\/)?[\w./~+-]+\.`
  + String.raw`(?:py|c|cc|cpp|cxx|h|hpp|cu|f|f90|f95|f03|jl|r|R|m|sh|tex)):(\d+)(?::\d+)?`)
function oldPlace(line: string) {
  const c = COMPILER.exec(line)
  return c && { path: c[1], line: Number(c[2]) }
}
// eslint-disable-next-line no-control-regex
const OTHER = /\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])|[\x00-\x08\x0b-\x1f\x7f]/g
// eslint-disable-next-line no-control-regex
const SGR = /\x1b\[[0-9;:]*m/g
const EXT = /\.[A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*$/
const CITE = /\[\[\s*(?:(?:page|p\.)\s*(\d+)|([^[\]\n:]+?):(\d+)(?:\s*[-–]\s*(\d+))?)\s*\]\]/gi
const CITED = /\\(?:cite[a-z]*|parencite|textcite|autocite)\*?\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]+)\}/g

/** Texts of these pieces. */
const of = (...pieces: string[]) => fc.array(fc.constantFrom(...pieces), { maxLength: 14 }).map((p) => p.join(''))
const link = (s: string) => linksAt((i) => i ? undefined : s, s.length, 0).map((f) => f.url)
const code = (env: string, body: string) => new Paper().environment(env, body)[0]

describe('the same as before', () => {
  it('the math of a reply', async () => {
    const text = of('\\[', '\\]', '\\(', '\\)', '$', '$$', '\\$', '\\', '`', '``', '```', 'x', '5', ' ', '\n', '\r',
      '\u2028', '[')
    // a letter first and no line of its own code: all of it is prose
    await fc.assert(fc.property(text, (s) => {
      const line = `a ${s}`
      fc.pre(!/\n/.test(line))
      expect(texDelims(line)).toBe(oldProse(line))
    }), { seed: 8200, numRuns: 30_000 })
    await fc.assert(fc.property(text, (s) => {
      const lines = `a ${s}`.replace(/\n(?=`|\s)/g, '\nb')
      expect(texDelims(lines)).toBe(oldProse(lines))
    }), { seed: 8210, numRuns: 30_000 })
  })
  it('the files at the end of a message', async () => {
    const text = of('/tmp/pasted/', '/.hpc-hub/pasted/', '/home/me', '/', 'a.pdf', 'my file', '"', '"/', '" ', ' ', '\n',
      '\u2028', '.')
    await fc.assert(fc.property(text, (s) => { expect(splitFiles(s)).toEqual(oldFiles(s)) }),
      { seed: 8201, numRuns: 30_000 })
  })
  it('the name and the folder of a path', async () => {
    await fc.assert(fc.property(of('/', '//', '\\', 'a', 'b.c', ' ', '\n'), (s) => {
      expect(nameOf(s)).toBe(s.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || s)
      expect(basename(s)).toBe(s.replace(/\/+$/, '').split('/').pop() || s)
      const p = s.replace(/\/+$/, ''), i = p.lastIndexOf('/')
      expect(parent(s)).toBe(i <= 0 ? '/' : p.slice(0, i))
    }), { seed: 8202, numRuns: 5000 })
  })
  it('a path in a folder, by its extension', async () => {
    await fc.assert(fc.property(of('.', 'a', '1', '_', '-', 'py'), (s) => {
      const name = s.replace(/\.+$/, '')
      expect(spot(`x/${s}`) !== null, s).toBe(name !== '' && EXT.test(name))
    }), { seed: 8203, numRuns: 5000 })
  })
  it('a link and a path in a terminal', async () => {
    await fc.assert(fc.property(of('.', ',', ')', ']', '!', 'a', '/', '~', ':'), (s) => {
      expect(link(`https://a.b/${s}`)).toEqual([`https://a.b/${s}`.replace(/[.,;:!?'")\]}>]+$/, '')])
      expect(asPath(s)).toBe(asPath(s.replace(/\.+$/, '')))
    }), { seed: 8204, numRuns: 5000 })
  })
  it('a link without what follows its ?', async () => {
    await fc.assert(fc.property(of('?', 'a', '/', '\n', '\r', '\u2028', '#', ' '), (s) => {
      const path = `a${s}`.split('#')[0].replace(/\?.*$/, '')
      expect(filePath(`a${s}`, '/d')?.path).toBe(filePath(encodeURIComponent(path), '/d')?.path)
    }), { seed: 8205, numRuns: 5000 })
  })
  it('a terminal line without its control signs', async () => {
    const text = of('\x1b]', '\x1b\\', '\x07', '\x1b[', '\x1b[1', 'm', '0;title', '\x1b', '\\', ']', 'a', ' ', '\x1b[31m')
    await fc.assert(fc.property(text, (s) => {
      expect(stripped(s)).toBe(s.replace(SGR, '').replace(OTHER, ''))
      expect(parseRows([s], [])[0].spans.map((x) => x.text).join(''))
        .toBe(s.split(SGR).map((p) => p.replace(OTHER, '')).join(''))
    }), { seed: 8206, numRuns: 20_000 })
  })
  it('the file a compiler names', async () => {
    const text = of('.py', '.c', '.cc', '.tex', ':', ':1', ':12:5', 'a', '/', '~/', '../', ' ', '.', '7')
    await fc.assert(fc.property(text, (s) => { expect(compilerSpot(s)).toEqual(oldPlace(s)) }),
      { seed: 8207, numRuns: 20_000 })
  })
  it('the places an answer names', async () => {
    const text = of('[[', '[', ']]', ']', ' ', '\n', ':', ':3', '-4', 'page', 'p.', '7', 'a.tex')
    await fc.assert(fc.property(text, (s) => {
      const old = [...`[[${s}`.matchAll(CITE)].map(([, page, path, line, end]) => page ? { page: Number(page) }
        : { path: path.trim(), line: Number(line), end: Number(end || line) })
      expect(parseCites(`[[${s}`).flatMap((p) => 'cite' in p ? [p.cite] : [])).toEqual(old)
    }), { seed: 8211, numRuns: 30_000 })
  })
  it('the keys and labels of a paper', async () => {
    const text = of('@a{', '@', 'book', '{', '}', ' ', '\n', ',', 'key', '\\label{', '\\label')
    await fc.assert(fc.property(text, (s) => {
      expect(bibKeys(s)).toEqual([...s.matchAll(/@\w+\s*\{\s*([^,\s]+)\s*,/g)].map((m) => m[1]))
      expect(labels(s)).toEqual([...s.matchAll(/\\label\{([^}]+)\}/g)].map((m) => m[1]))
    }), { seed: 8208, numRuns: 20_000 })
  })
  it('what a paper cites, its math, its code and its bibliography', async () => {
    const cites = of('\\cite', '\\citep*', '\\textcite', '[', ']', '[p. 3]', '{', '}', '{a,b}', ' ', '\n', 'x')
    await fc.assert(fc.property(cites, (s) => {
      expect(citedIn(`\\cite${s}`)).toEqual([...`\\cite${s}`.matchAll(CITED)].map((m) => m[1]))
    }), { seed: 8212, numRuns: 30_000 })
    await fc.assert(fc.property(of('\\ref', '\\eqref{', '\\label', '{', '}', 'a', ' ', '\n'), (s) => {
      expect(mathFor(s, { a: { num: '1', kind: '' } })).toBe(s
        .replace(/\\(eqref|ref)\s*\{([^}]*)\}/g, (_, how: string, key: string) => {
          const n = key.trim() === 'a' ? '1' : '??'
          return `\\text{${how === 'eqref' ? `(${n})` : n}}`
        }).replace(/\\label\s*\{[^}]*\}/g, ''))
    }), { seed: 8213, numRuns: 10_000 })
    await fc.assert(fc.property(of('\n', ' ', '\t', '\r', 'x', '{c}', '[o]', '[', '{'), (s) => {
      const trimmed = (c: string) => ({ t: 'code', s: c.replace(/^\n|\n\s*$/g, '') })
      expect(code('verbatim', s)).toEqual(trimmed(s.replace(/^\s*\[[^\]]*\]/, '')))
      expect(code('minted', s)).toEqual(trimmed(s.replace(/^\s*(\[[^\]]*\])?\s*\{[^}]*\}/, '')))
    }), { seed: 8214, numRuns: 20_000 })
    const item = of('\\bibinfo', '\\bibfield {', '\\BibitemOpen', '\\BibitemShut', '\\urlprefix', '{', '}', 'a', ' ')
    await fc.assert(fc.property(item, (s) => {
      fc.pre(!s.startsWith(' '))
      expect(bibitems(`\\bibitem{k}.${s}`)[0].text).toBe(`.${s}`.replace(/\\bibinfo\s*\{[^}]*\}/g, '')
        .replace(/\\bibfield\s*\{[^}]*\}/g, '')
        .replace(/\\(BibitemOpen|BibitemShut\s*\{[^}]*\}|urlprefix|doiprefix)/g, ''))
    }), { seed: 8215, numRuns: 10_000 })
  })
  it('the steps they are made of', async () => {
    const places = fc.array(fc.nat(40), { maxLength: 8 })
    await fc.assert(fc.property(of('a', 'b', '\\a{', '{', '}', ' '), places, (s, froms) => {
      expect(dropEnd(s, /[ab]/)).toBe(s.replace(/[ab]+$/, ''))
      expect(replaceBraced(s, /\\a\{([^}]*)\}/g, '<$1>')).toBe(s.replace(/\\a\{([^}]*)\}/g, '<$1>'))
      const word = nextOf(s, 'ab'), sign = nextOf(s, /[{ ]/)  // also when it goes back
      for (const from of froms) {
        expect(word(from)).toBe(s.indexOf('ab', from))
        const at = s.slice(from).search(/[{ ]/)
        expect(sign(from)).toBe(at < 0 ? -1 : from + at)
      }
    }), { seed: 8209, numRuns: 5000 })
  })
})

/** 200,000 characters: many seconds with the patterns as they were, some milliseconds now. */
const long = (piece: string, end = '') => piece.repeat(Math.ceil(200_000 / piece.length)) + end
it.each<[string, () => unknown]>([
  ['empty lines in a file with two kinds of line ends', () => keepEnds(long('\n', '\r\n'), long('\n', '\r\nx'))],
  ['display math without an end', () => texDelims(long('\\['))],
  ['inline math without an end', () => texDelims(long('\\('))],
  ['code without an end', () => texDelims(`$${long('`', 'x')}`)],
  ['pasted files', () => splitFiles(long(' /x/tmp/pasted/a'))],
  ['pasted files without a folder before', () => splitFiles(long('/tmp/pasted/a '))],
  ['slashes in a name', () => nameOf(long('/', 'x'))],
  ['slashes in a path', () => [basename(long('/', 'x')), parent(long('/', 'x'))]],
  ['dots in a reply', () => findPaths(long('.', 'x'))],
  ['dots in a path', () => spot(long('.', 'x'), true)],
  ['question marks in a link', () => filePath(long('?', '\nx'), '/d')],
  ['titles without an end in a terminal', () => [stripped(long('\x1b]')), parseRows([long('\x1b]')], [])]],
  ['signs in a terminal link', () => link(`https://${long('!', 'x')}`)],
  ['dots in a terminal path', () => asPath(long('.', 'x'))],
  ['one word in a log', () => [compilerSpot(long('a')), compilerSpot(long('.'))]],
  ['spaces in a place an answer names', () => parseCites(`[[${long(' ')}`)],
  ['entries without a key', () => bibKeys(long('@a{'))],
  ['labels without an end', () => labels(long('\\label{'))],
  ['cites without an end', () => [citedIn(long('\\cite{')), citedIn(long('\\cite['))]],
  ['math labels without an end', () => mathFor(long('\\label{'), {})],
  ['empty lines in a paper\'s code', () => code('verbatim', long('\n', 'x'))],
  ['dashes in a paper', () => new Paper().inline(long('-- '))],
])('a long text is read at once: %s', (_, read) => {
  const began = performance.now()
  read()
  expect(performance.now() - began).toBeLessThan(2000)
}, 120_000)
