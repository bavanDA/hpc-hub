// The editor (CodeMirror) reads \r\n, \r and \n as line ends and gives every one back as \n. A file with mixed line
// ends comes with its CRs in the text (code/edit.py), so one typed letter used to change every line of it.

const END = /\r\n?|\n/g
const CELLS = 250_000  // most lines × lines compared one by one; more is split at lines both texts have once

/** Text as the editor holds it. */
export const editorText = (text: string) => text.replace(/\r\n?/g, '\n')

function split(text: string): { lines: string[]; ends: string[] } {
  return { lines: text.split(/\r\n?|\n/), ends: [...(text.match(END) ?? []), ''] }
}

/** The edited text with the line ends `was` had: a line that is still there keeps its own, a new one takes the one
 *  of the line before it. */
export function keepEnds(was: string, edited: string): string {
  if (!was.includes('\r')) return edited
  const a = split(was), b = split(edited)
  const ends: string[] = Array(b.lines.length).fill('')
  pair(a.lines, b.lines, 0, a.lines.length, 0, b.lines.length, (i, j) => { ends[j] = a.ends[i] })
  let before = a.ends[0]
  let out = ''
  b.lines.forEach((line, j) => {
    if (j === b.lines.length - 1) { out += line; return }
    before = ends[j] || before
    // a lone CR, an empty line and a \n would read as one line end
    out += line + (before === '\n' && !line && out.endsWith('\r') ? '\r\n' : before)
  })
  return out
}

/** Calls same(i, j) for the lines of a[a0..a1) and b[b0..b1) that belong together: the unchanged ones, and the ones
 *  changed in place. */
function pair(a: string[], b: string[], a0: number, a1: number, b0: number, b1: number, same: (i: number, j: number) => void) {
  while (a0 < a1 && b0 < b1 && a[a0] === b[b0]) same(a0++, b0++)
  while (a0 < a1 && b0 < b1 && a[a1 - 1] === b[b1 - 1]) same(--a1, --b1)
  if (a0 === a1 || b0 === b1) return
  const small = (a1 - a0) * (b1 - b0) <= CELLS
  const met = small ? common(a, b, a0, a1, b0, b1) : once(a, b, a0, a1, b0, b1)
  let i = a0, j = b0
  const between = (to: number, till: number) => {
    if (!small && met.length) pair(a, b, i, to, j, till, same)  // split into smaller parts: compare each on its own
    else for (let k = 0; i + k < to && j + k < till; k++) same(i + k, j + k)
  }
  for (const [x, y] of met) {
    between(x, y)
    same(x, y)
    i = x + 1
    j = y + 1
  }
  between(a1, b1)
}

/** The longest run of lines both have, in order. */
function common(a: string[], b: string[], a0: number, a1: number, b0: number, b1: number): [number, number][] {
  const n = a1 - a0, m = b1 - b0, w = m + 1
  const best = new Uint32Array((n + 1) * w)
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      best[i * w + j] = a[a0 + i] === b[b0 + j] ? best[(i + 1) * w + j + 1] + 1
        : Math.max(best[(i + 1) * w + j], best[i * w + j + 1])
    }
  }
  const out: [number, number][] = []
  for (let i = 0, j = 0; i < n && j < m;) {
    if (a[a0 + i] === b[b0 + j]) out.push([a0 + i++, b0 + j++])
    else if (best[(i + 1) * w + j] >= best[i * w + j + 1]) i++
    else j++
  }
  return out
}

/** Lines that are in both once, as far as they come in the same order. */
function once(a: string[], b: string[], a0: number, a1: number, b0: number, b1: number): [number, number][] {
  const count = (x: string[], from: number, to: number) => {
    const at = new Map<string, number>()
    for (let i = from; i < to; i++) at.set(x[i], at.has(x[i]) ? -1 : i)
    return at
  }
  const there = count(b, b0, b1)
  const found: [number, number][] = []
  for (const [line, i] of count(a, a0, a1)) {
    const j = there.get(line) ?? -1
    if (i >= 0 && j >= 0) found.push([i, j])
  }
  found.sort((x, y) => x[0] - y[0])
  // longest rising run of j (patience sorting)
  const tops: number[] = [], back: number[] = []
  found.forEach(([, j], k) => {
    let lo = 0, hi = tops.length
    while (lo < hi) { const mid = (lo + hi) >> 1; if (found[tops[mid]][1] < j) lo = mid + 1; else hi = mid }
    back[k] = lo ? tops[lo - 1] : -1
    tops[lo] = k
  })
  const out: [number, number][] = []
  for (let k = tops.length ? tops[tops.length - 1] : -1; k >= 0; k = back[k]) out.unshift(found[k])
  return out
}
