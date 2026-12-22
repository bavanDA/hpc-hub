// LaTeX math as agents and people write it, made into what remark-math reads, line for line (Split's scroll
// in step counts on the lines staying where they are):
//   \( … \)  inside a line (Codex)              becomes $…$
//   \[ … \]  on lines of its own or inside one   becomes $$…$$
//   $…$      only as Pandoc reads it, so "$5 and $10" and "echo $HOME" stay text: every other $ is escaped
// Code (fenced, indented four spaces, and `spans`) is never touched.

import { nextOf } from '../../text'

const FENCE = /^ {0,3}(`{3,}|~{3,})/
const ITEM = /^ {0,3}([-*+]|\d{1,9}[.)])(\s|$)/

/** Where runs of ` start, by how many there are in the run, from the first to the last. */
function tickRuns(text: string): Map<number, number[]> {
  const runs = new Map<number, number[]>()
  for (const m of text.matchAll(/`+/g)) {
    const same = runs.get(m[0].length)
    if (same) same.push(m.index)
    else runs.set(m[0].length, [m.index])
  }
  return runs
}

/** Where a code span ends that opens with n ticks before a place, or -1. The places asked for only go up. */
function spans(text: string): (n: number, from: number) => number {
  const runs = tickRuns(text), seen = new Map<number, number>()  // seen: the runs of n ticks already behind
  return (n, from) => {
    const starts = runs.get(n) ?? []
    let k = seen.get(n) ?? 0
    while (k < starts.length && starts[k] <= from) k++
    seen.set(n, k)
    return k < starts.length ? starts[k] + n : -1
  }
}

type Next = (from: number) => number

/** Where Pandoc's $…$ ends that opens at i, or -1: no space inside next to the $, no digit or $ right after it. */
function dollarEnd(text: string, i: number, dollar: Next, newline: Next): number {
  if (!text[i + 1] || /[\s$]/.test(text[i + 1]) || (i > 0 && /[\\$\w]/.test(text[i - 1]))) return -1
  const shut = dollar(i + 2), line = newline(i + 1)
  if (shut < 0 || (line >= 0 && line < shut) || /[\s\\]/.test(text[shut - 1])) return -1
  return /[\w$]/.test(text[shut + 1] ?? '') ? -1 : shut + 1
}

/** A run of prose with its math in $ and $$. At each place the first that fits wins: a code span, display math, inline
 *  math, $$…$$, an escaped $, Pandoc's $…$, any other $. It goes over the text once: a \[ or a ` with no end doesn't
 *  look through all of the rest each time. */
function prose(text: string): string {
  const display = nextOf(text, '\\]'), inline = nextOf(text, '\\)'), line = nextOf(text, /[\n\r\u2028\u2029]/)
  const dollars = nextOf(text, '$$'), dollar = nextOf(text, '$'), newline = nextOf(text, '\n')
  const span = spans(text)
  let out = '', done = 0, ticks = 0  // ticks: where the run of ` at hand ends
  /** by takes the place of the piece from i to end. */
  const put = (i: number, end: number, by: string) => {
    out += text.slice(done, i) + by
    done = end
    return end
  }
  for (let i = 0; i < text.length;) {
    const two = text.slice(i, i + 2)
    if (two[0] === '`') {
      if (i >= ticks) for (ticks = i + 1; text[ticks] === '`';) ticks++
      const end = ticks < text.length ? span(ticks - i, ticks) : -1
      i = end < 0 ? i + 1 : end
    } else if (two === '\\[') {
      const end = display(i + 3), inside = end < 0 ? '' : text.slice(i + 2, end)
      if (end < 0) i++
      else i = inside.trim() ? put(i, end + 2, `$$${inside}$$`) : end + 2
    } else if (two === '\\(') {
      const end = inline(i + 3), cut = line(i + 2)  // on one line
      const inside = end < 0 || (cut >= 0 && cut < end) ? null : text.slice(i + 2, end).trim()
      if (inside === null) i++
      else i = inside ? put(i, end + 2, `$${inside}$`) : end + 2
    } else if (two === '\\$') i += 2
    else if (two[0] === '$') {
      const shut = two === '$$' ? dollars(i + 3) : -1
      const end = shut < 0 ? dollarEnd(text, i, dollar, newline) : shut + 2
      i = end < 0 ? put(i, i + 1, '\\$') : end  // $$…$$ and $…$ stay as they are
    } else i++
  }
  return out + text.slice(done)
}

const indent = (line: string) => /^[ \t]*/.exec(line)![0].replace(/\t/g, '    ').length

/** Markdown with its math in remark-math's $ and $$, and every $ that isn't math escaped. */
export function texDelims(md: string): string {
  if (!md.includes('$') && !md.includes('\\(') && !md.includes('\\[')) return md
  const out: string[] = []
  let run: string[] = []
  let fence = ''        // the open fence (``` or ~~~, as long as it was written), '' outside one
  let indented = false  // in a block of code indented by four spaces
  let list = false      // in a list, where four spaces are the item's text, not code
  let blank = true      // the line before was empty (or there was none)
  const flush = () => { if (run.length) out.push(prose(run.join('\n'))); run = [] }
  const code = (line: string) => { flush(); out.push(line) }
  for (const line of md.split('\n')) {
    const f = FENCE.exec(line)?.[1]
    const empty = !line.trim()
    if (fence) {
      code(line)
      if (f && f[0] === fence[0] && f.length >= fence.length && !line.trim().slice(f.length).trim()) fence = ''
    } else if (f) {
      fence = f
      code(line)
    } else if ((indented || (blank && !list)) && !empty && indent(line) >= 4) {
      indented = true
      code(line)
    } else if (indented && empty) {
      code(line)
    } else {
      indented = false
      if (ITEM.test(line)) list = true
      else if (!empty && blank && indent(line) < 2) list = false
      run.push(line)
    }
    blank = empty
  }
  flush()
  return out.join('\n')
}
