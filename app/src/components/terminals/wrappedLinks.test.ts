import { describe, expect, it } from 'vitest'

import { linksAt, pathsAt } from './wrappedLinks'

const COLS = 40
/** A screen of rows, each padded to COLS cells as the terminal keeps them. */
const screen = (...rows: string[]) => (i: number) => i < rows.length ? rows[i].padEnd(COLS, ' ') : undefined
/** A long link cut into full rows, the way Claude Code draws its login link. */
const cut = (s: string) => s.match(new RegExp(`.{1,${COLS}}`, 'g'))!

// 2026-11-18: Claude's login link (5 rows on a 100-column terminal) was not a link in the terminal (owner's report)
const LOGIN = 'https://claude.com/cai/oauth/authorize?code=true&client_id=00000000-0000-0000-0000-000000000000' +
  '&response_type=code&redirect_uri=https%3A%2F%2Fplatform.example.com%2Fcallback&scope=user%3Ainference' +
  '&state=AbCdEfGh123'

describe('links over several rows', () => {
  const rows = ['Browser didn\'t open? Use this link:', '', ...cut(LOGIN), '', 'Paste code here if prompted >']
  const at = screen(...rows)

  it('the whole login link is one link, on every row it covers', () => {
    for (let y = 2; y < 2 + cut(LOGIN).length; y++) {
      const found = linksAt(at, COLS, y)
      expect(found).toHaveLength(1)
      expect(found[0].url).toBe(LOGIN)
      expect(found[0].start).toEqual({ x: 1, y: 2 })
      expect(found[0].end.y).toBe(2 + cut(LOGIN).length - 1)
    }
  })

  it('ends where the link ends on its last row', () => {
    const last = cut(LOGIN).at(-1)!
    expect(linksAt(at, COLS, 2)[0].end.x).toBe(last.length)
  })

  it('rows around it are not part of it', () => {
    expect(linksAt(at, COLS, 0)).toEqual([])
    expect(linksAt(at, COLS, rows.length - 1)).toEqual([])
  })
})

// 2026-12-03, Linux beta tester (0.2.9-beta.81, Ubuntu): Claude Code in tmux drew the login link in its padded box,
// one column in from each side, so no row reached the right edge and every row after the first started with a space:
// only the first row was a link, and the rest did nothing when clicked
describe('a link in a padded box: every row indented, cut before the edge', () => {
  /** Rows the way a box with one column of padding each side draws them: " " + COLS - 2 characters. */
  const boxed = (s: string, pad = 1, right = 1) =>
    s.match(new RegExp(`.{1,${COLS - pad - right}}`, 'g'))!.map((r) => ' '.repeat(pad) + r)
  const rows = [' Browser didn\'t open? Use the url below to sign in (c to copy)', '', ...boxed(LOGIN), '',
    ' Paste code here if prompted >']
  const at = screen(...rows)
  const first = 2, last = 2 + boxed(LOGIN).length - 1

  it('the whole login link is one link, on every row it covers', () => {
    expect(boxed(LOGIN).length).toBeGreaterThan(3)
    for (let y = first; y <= last; y++) {
      const found = linksAt(at, COLS, y)
      expect(found).toHaveLength(1)
      expect(found[0].url).toBe(LOGIN)
      expect(found[0].start).toEqual({ x: 2, y: first })
      expect(found[0].end).toEqual({ x: 1 + boxed(LOGIN).at(-1)!.trim().length, y: last })
    }
  })

  it('the text above and the prompt below are not part of it', () => {
    expect(linksAt(at, COLS, 0)).toEqual([])
    expect(linksAt(at, COLS, rows.length - 1)).toEqual([])
  })

  it('two columns of indent and no right padding (rows reach the edge)', () => {
    const r = boxed(LOGIN, 2, 0)
    const found = linksAt(screen(...r), COLS, 2)
    expect(found.map((f) => f.url)).toEqual([LOGIN])
    expect(found[0].start).toEqual({ x: 3, y: 0 })
  })

  it('a short link in the box stays as it is', () => {
    expect(linksAt(screen(' see https://example.edu/docs', ' next line'), COLS, 0).map((f) => f.url))
      .toEqual(['https://example.edu/docs'])
  })
})

describe('look-alikes that are not one link', () => {
  // a link that ends one column before the edge, followed by a row of the box
  const near = ' https://example.edu/' + 'a'.repeat(COLS - 22)

  it('a line of words below is not glued on', () => {
    expect(linksAt(screen(near, ' and this is the next line'), COLS, 0).map((f) => f.url)).toEqual([near.trim()])
  })

  it('a row with another indent is not glued on', () => {
    expect(linksAt(screen(near, '   abc'), COLS, 0).map((f) => f.url)).toEqual([near.trim()])
    expect(linksAt(screen(near, 'abc'), COLS, 0).map((f) => f.url)).toEqual([near.trim()])
  })

  it('a link that ends far from the edge is not continued by the word below', () => {
    expect(linksAt(screen(' https://example.edu/a', ' word'), COLS, 0).map((f) => f.url)).toEqual(['https://example.edu/a'])
  })

  it('a new link on the row below is its own link', () => {
    const found = linksAt(screen(near, ' https://two.example/b'), COLS, 1)
    expect(found.map((f) => f.url)).toEqual(['https://two.example/b'])
    expect(found[0].start).toEqual({ x: 2, y: 1 })
  })

  it('a row ending in a quote is where the link ended', () => {
    const quoted = ' "https://example.edu/' + 'a'.repeat(COLS - 24) + '"'
    expect(linksAt(screen(quoted, ' abc'), COLS, 0).map((f) => f.url)).toEqual([quoted.trim().slice(1, -1)])
  })
})

describe('ordinary links', () => {
  it('a link on one row', () => {
    const found = linksAt(screen('see https://example.edu/docs for more'), COLS, 0)
    expect(found).toEqual([{ url: 'https://example.edu/docs', start: { x: 5, y: 0 }, end: { x: 28, y: 0 } }])
  })

  it('sentence punctuation after a link stays out of it', () => {
    expect(linksAt(screen('Open https://example.edu/a.'), COLS, 0)[0].url).toBe('https://example.edu/a')
    expect(linksAt(screen('(https://example.edu/a)'), COLS, 0)[0].url).toBe('https://example.edu/a')
  })

  it('two links on a row are two links', () => {
    expect(linksAt(screen('http://a.example b https://b.example'), COLS, 0).map((f) => f.url))
      .toEqual(['http://a.example', 'https://b.example'])
  })

  it('a full row followed by text after a space is not joined', () => {
    const first = 'https://example.edu/' + 'x'.repeat(COLS - 20)
    const found = linksAt(screen(first, '  indented next line'), COLS, 0)
    expect(found[0].url).toBe(first)
  })

  it('a link that starts the next row is a new link, not a continuation', () => {
    const first = 'https://one.example/' + 'a'.repeat(COLS - 20)
    const found = linksAt(screen(first, 'https://two.example/b'), COLS, 1)
    expect(found.map((f) => f.url)).toEqual(['https://two.example/b'])
  })

  it('no link, no answer; past the end, no answer', () => {
    expect(linksAt(screen('just text'), COLS, 0)).toEqual([])
    expect(linksAt(screen('just text'), COLS, 5)).toEqual([])
  })
})

// 2026-12-13 owner, of Claude Code naming an .html file it wrote in a Terminal tab: "It should have option to click
// and show preview as well". File paths are links too (makeTab.ts shows them in the file viewer).
describe('file paths in the output', () => {
  const one = (text: string) => pathsAt(screen(text), COLS * 10, 0).map((f) => f.url)
  const wide = (cols: number, ...rows: string[]) => (i: number) => i < rows.length ? rows[i].padEnd(cols, ' ') : undefined

  it('an absolute path and a ~/ path are links, where they are on the row', () => {
    expect(one('Wrote /home/jdoe/proj/notes/report.html')).toEqual(['/home/jdoe/proj/notes/report.html'])
    expect(one('see ~/notes/plan.md and ~/a')).toEqual(['~/notes/plan.md', '~/a'])
    const [f] = pathsAt(screen('Saved: /home/jdoe/a.txt'), COLS, 0)
    expect(f.start).toEqual({ x: 8, y: 0 })
    expect(f.end).toEqual({ x: 23, y: 0 })
  })

  it("a sentence's punctuation, quotes and brackets around it are not part of it", () => {
    for (const [text, path] of [
      ['Open /home/jdoe/proj/notes/report.html.', '/home/jdoe/proj/notes/report.html'],
      ['files: /home/jdoe/a.py, /home/jdoe/b.py; done', '/home/jdoe/a.py'],
      ['(in /home/jdoe/proj/out.log)', '/home/jdoe/proj/out.log'],
      ['"/home/jdoe/my-data/run_1.csv"', '/home/jdoe/my-data/run_1.csv'],
      ["'~/notes/report.html':", '~/notes/report.html'],
      ['`/home/jdoe/x.sh`', '/home/jdoe/x.sh'],
      ['at /home/jdoe/app.py:12:4', '/home/jdoe/app.py'],
      ['--out=/scratch/jdoe/run/', '/scratch/jdoe/run/'],
    ] as const) expect(one(text)[0]).toBe(path)
    expect(one('files: /home/jdoe/a.py, /home/jdoe/b.py; done')).toEqual(['/home/jdoe/a.py', '/home/jdoe/b.py'])
  })

  it('words, commands and paths inside an address are not paths', () => {
    for (const text of ['read and/or write', 'type /model or /exit', 'it is 3/4 done', 'a / b', '~ is home',
      'see https://example.com/home/jdoe/report.html now', 'http://example.com:8080/a/b.html',
      'file:///home/jdoe/a.html', 'example.com/home/jdoe/a.html', 'src/app/main.py', '//double/slash',
      '/home//jdoe/x', '/home/jdoe/../x', '~jdoe/x', 'path/to/home/jdoe/a.txt'])
      expect(one(text), text).toEqual([])
    // an address and a path on one row: only the path
    expect(one('https://example.com/a/b and /home/jdoe/c.html')).toEqual(['/home/jdoe/c.html'])
  })

  it('a long path cut over rows (the terminal wraps it) is one link on each of its rows', () => {
    const path = '/home/jdoe/proj/notes/' + 'long-folder-name/'.repeat(4) + 'report.html'
    const rows = ['Wrote it:', ...cut(path), 'Next step']
    for (let y = 1; y <= cut(path).length; y++) {
      const found = pathsAt(screen(...rows), COLS, y)
      expect(found.map((f) => f.url)).toEqual([path])
      expect(found[0].start).toEqual({ x: 1, y: 1 })
    }
    expect(pathsAt(screen(...rows), COLS, 0)).toEqual([])
  })

  it('a path cut in an indented box (Claude Code) is one link', () => {
    const rows = ['  Saved the page to /home/jdoe/proj/no', '  tes/report.html', '']
    expect(pathsAt(wide(39, ...rows), 39, 1).map((f) => f.url)).toEqual(['/home/jdoe/proj/notes/report.html'])
  })

  it('stays quick on a very long line', () => {
    const cols = 200_000
    for (const fill of ['a/'.repeat(cols / 2), ' /'.repeat(cols / 2), '/'.repeat(cols), 'x'.repeat(cols)]) {
      const t0 = performance.now()
      pathsAt(wide(cols, fill), cols, 0)
      expect(performance.now() - t0).toBeLessThan(500)
    }
    expect(pathsAt(wide(cols, 'x '.repeat(5000) + '/home/jdoe/a.txt'), cols, 0).map((f) => f.url)).toEqual(['/home/jdoe/a.txt'])
  })
})
