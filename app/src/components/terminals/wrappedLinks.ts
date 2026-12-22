// Links in a terminal, including ones drawn over several rows. Claude Code (and tmux, which redraws every row) cuts a
// long link like its login link into rows with no mark that they belong together, so the usual link finder saw only
// pieces. Two ways a link goes on in the row below:
// - the terminal's own wrap: the row runs to the right edge and the next row carries on from its first column;
// - a program's layout (Claude Code's sign-in screen, inside a padded box): the link is cut a column or two before
//   the edge and every row of it starts at the same indent, e.g. " https://claude.com/cai/oauth/au" then
//   " thorize?code=true&...". The row below is then nothing but link characters, so a line of text is never glued on.
// Either way the whole link is one link, on every row it covers.

import { dropEnd } from '../../text'

/** One link: its address and where it is, as 1-based columns and 0-based buffer rows (end inclusive). */
export type Found = { url: string; start: { x: number; y: number }; end: { x: number; y: number } }

const URL = /https?:\/\/[^\s"'<>`]+/g
const TRAILING = /[.,;:!?'")\]}>]/  // sentence punctuation after a link is not part of it
const LINK_CHAR = /[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]/
const ALL_LINK = /^[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+$/
const NEW_LINK = /^https?:\/\//
const EDGE = 3     // columns a padded layout may leave free at the right
const INDENT = 8   // the most a padded layout indents its rows

const lead = (t: string) => t.length - t.trimStart().length
const end = (t: string) => t.trimEnd().length

/** Whether the link at the end of row a goes on at the start of row b (both every cell, so cols long). */
function goesOn(a: string, b: string, cols: number): boolean {
  const ea = end(a)
  if (ea < cols - EDGE || !LINK_CHAR.test(a[ea - 1] ?? ' ')) return false
  const indent = lead(b), rest = b.slice(indent).trimEnd()
  if (!rest || !LINK_CHAR.test(rest[0]) || NEW_LINK.test(rest)) return false
  if (ea === cols && indent === 0) return true  // the terminal's own wrap
  // a program's layout: same indent as the row above, only link characters, not past the row above's edge
  return indent <= INDENT && indent === lead(a) && ALL_LINK.test(rest) && indent + rest.length <= ea
}

type Cell = { x: number; y: number }

/** The rows around y that one link may run over, as one line, and where each of its characters is on screen. */
function joinedAt(row: (i: number) => string | undefined, cols: number, y: number):
  { joined: string; cell: (k: number) => Cell } | null {
  if (row(y) === undefined) return null
  const joins = (i: number) => { const a = row(i), b = row(i + 1); return a !== undefined && b !== undefined && goesOn(a, b, cols) }
  let top = y, bottom = y
  for (let n = 0; n < 50 && top > 0 && joins(top - 1); n++) top--
  for (let n = 0; n < 50 && joins(bottom); n++) bottom++
  // the rows as one line: each row's part (past its indent, up to its last character) and the cell it starts at
  const parts: { y: number; from: number; at: number }[] = []
  let joined = ''
  for (let i = top; i <= bottom; i++) {
    const t = row(i)!
    const from = i === top ? 0 : lead(t)
    parts.push({ y: i, from, at: joined.length })
    joined += t.slice(from, i < bottom ? end(t) : t.length)
  }
  const cell = (k: number) => {
    const p = parts.findLast((q) => q.at <= k)!
    return { x: p.from + (k - p.at) + 1, y: p.y }
  }
  return { joined, cell }
}

/** The addresses in a line, by where they start and end (end not included). */
function urls(joined: string): { url: string; at: number; to: number }[] {
  const out: { url: string; at: number; to: number }[] = []
  for (const m of joined.matchAll(URL)) {
    const url = dropEnd(m[0], TRAILING)
    if (url.length > 'https://'.length) out.push({ url, at: m.index!, to: m.index! + url.length })
  }
  return out
}

/** row(i): buffer row i's text, every cell (so a full row is cols long), or undefined past the buffer. */
export function linksAt(row: (i: number) => string | undefined, cols: number, y: number): Found[] {
  const got = joinedAt(row, cols, y)
  if (!got) return []
  const out: Found[] = []
  for (const u of urls(got.joined)) {
    const start = got.cell(u.at), last = got.cell(u.to - 1)
    if (start.y <= y && last.y >= y) out.push({ url: u.url, start, end: last })
  }
  return out
}

// A file's path in the output ("Wrote /home/jdoe/proj/notes/report.html."): one that starts at / or ~/ after a space,
// a bracket, a quote or the start of the line, so words ("and/or"), relative bits and the paths inside an address
// (after its host, or its "//") are never one. A path with one part ("/model", "/exit") is a command, not a file.
const PATH = /(^|[\s([{"'`<=,;|])(~?\/[\w.+@%~/-]+)/g
const PART = /^[\w.+@%~-]+$/

/** text as a file path, or null: a full stop after it is the sentence's, never two slashes in a row. */
export function asPath(text: string): string | null {
  const path = dropEnd(text, /\./)
  const parts = path.split('/')
  const home = parts[0] === '~'
  if (!home && parts[0] !== '') return null
  const rest = parts.slice(1)
  if (rest.at(-1) === '' && rest.length > 1) rest.pop()  // a folder's trailing slash
  if (!rest.every((p) => PART.test(p) && !/^\.+$/.test(p))) return null
  if (!home && rest.length < 2) return null
  return path
}

/** The file paths in the rows around y (also ones wrapped over rows, like links), never inside an address. */
export function pathsAt(row: (i: number) => string | undefined, cols: number, y: number): Found[] {
  const got = joinedAt(row, cols, y)
  if (!got) return []
  const taken = urls(got.joined)
  const out: Found[] = []
  for (const m of got.joined.matchAll(PATH)) {
    const at = m.index! + m[1].length
    const path = asPath(m[2])
    if (!path || taken.some((u) => at < u.to && at + path.length > u.at)) continue
    const start = got.cell(at), last = got.cell(at + path.length - 1)
    if (start.y <= y && last.y >= y) out.push({ url: path, start, end: last })
  }
  return out
}
