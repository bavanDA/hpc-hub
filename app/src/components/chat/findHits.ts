// Ctrl+F in the chat: how often what you look for is in each row, counted from the rows' texts. The marks in the page
// were counted before, so every row had to be in the page, and drawn again for each letter (10 s for 7,000 rows).
import { useEffect, useMemo, useRef, useState } from 'react'

import { markdownRuns } from '../markdown/runs'
import { isHookNote, sameItem, type Item } from './model'
import { splitFiles } from './pasteFile'
import { splitPictures } from './pasteImage'

/** The texts a row marks (ChatView.tsx's Hl, and a reply's Markdown), as it draws them. */
export function markedTexts(it: Item): string[] {
  if (it.kind === 'text') return markdownRuns(it.text)
  if (it.kind === 'tool') return it.todos ? [] : [it.target, it.code ?? '', it.detail, ...(it.plan ? markdownRuns(it.plan) : []), ...(it.diff ?? []).map((d) => d.text), it.result ?? '']
  if (it.kind === 'user') return [splitPictures(splitFiles(it.text).rest).words]
  if (it.kind === 'note' && isHookNote(it)) return it.text.includes('\n') ? [it.text.slice(it.text.indexOf('\n') + 1)] : []
  return [it.text]
}

const SEAM = '\0'  // between two texts: nothing you type goes over it

const fold = (it: Item) => markedTexts(it).join(SEAM).toLowerCase()

export function count(folded: string, query: string): number {
  const q = query.toLowerCase()
  let n = 0
  if (q) for (let at = folded.indexOf(q); at >= 0; at = folded.indexOf(q, at + q.length)) n++
  return n
}

/** Could this reply hold it once drawn? No: it isn't drawn again for a letter typed in Find. Markdown that writes a
 * character in another way (\_, &amp;) counts as maybe. */
export const mayHold = (markdown: string, query: string) =>
  !!query && (/[\\&]/.test(markdown) || markdown.toLowerCase().includes(query.toLowerCase()))

export type Spot = { id: string; k: number }  // the k-th match in that row
export type Hits = { query: string; rows: { id: string; n: number }[]; total: number; done: boolean }
export const NO_HITS: Hits = { query: '', rows: [], total: 0, done: true }

/** Which match of them all it is, from 0; -1 when it is not there any more. */
export function placeIn(hits: Hits, at: Spot | null): number {
  let before = 0
  for (const r of hits.rows) {
    if (at && r.id === at.id) return at.k < r.n ? before + at.k : -1
    before += r.n
  }
  return -1
}

/** The n-th match of them all. */
export function spotAt(hits: Hits, n: number): Spot | null {
  let left = n
  for (const r of hits.rows) {
    if (left < r.n) return { id: r.id, k: left }
    left -= r.n
  }
  return null
}

type Known = { it: Item; folded: string; query: string; n: number }

/** Counts in short turns, so typing never waits for it. known: each row's text, read once while the bar is open. */
export function counting(items: readonly Item[], query: string, known: Map<string, Known>) {
  const rows: Hits['rows'] = []
  let at = 0, total = 0
  return (until: () => boolean): Hits => {
    while (at < items.length) {
      const it = items[at++]
      let k = known.get(it.id)
      if (!k || !sameItem(k.it, it)) { k = { it, folded: fold(it), query: '', n: 0 }; known.set(it.id, k) }
      if (k.query !== query) { k.n = count(k.folded, query); k.query = query }
      if (k.n) { rows.push({ id: it.id, n: k.n }); total += k.n }
      if (until()) break
    }
    return { query, rows: [...rows], total, done: at >= items.length }
  }
}

const TURN_MS = 8
const SAY_MS = 150  // how often a count still going on shows

/** The matches of query in items, while on. Until the count of a changed chat is done, the last one stands. */
export function useHits(items: readonly Item[], query: string, on: boolean): Hits {
  const [hits, setHits] = useState(NO_HITS)
  const known = useRef(new Map<string, Known>())
  useEffect(() => {
    if (!on) { known.current.clear(); setHits(NO_HITS); return }
    const next = counting(items, query, known.current)
    let timer: ReturnType<typeof setTimeout>
    let said = 0
    const turn = () => {
      const end = performance.now() + TURN_MS
      const h = next(() => performance.now() >= end)
      if (h.done || (h.total && performance.now() - said > SAY_MS)) {
        said = performance.now()
        setHits((was) => h.done || was.query !== query || !was.done ? h : was)
      }
      if (!h.done) timer = setTimeout(turn)
    }
    turn()
    return () => clearTimeout(timer)
  }, [items, query, on])
  return useMemo(() => hits.query === query ? hits : { ...NO_HITS, query, done: false }, [hits, query])
}
