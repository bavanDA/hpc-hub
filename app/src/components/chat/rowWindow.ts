// Which rows of a long chat are drawn: those near the screen, and a few that must stay (the end you follow, a row a
// jump goes to, the ones a selection or the keyboard is in). Every row was in the page before, so one letter in Find
// or one more open chat cost as much as the whole conversation (2026-12-22: "chat is very slow"). The rows left out
// are empty space as tall as they were when drawn, or as a guess says until then. Only numbers here; the page is
// Rows.tsx's.
import type { Item } from './model'

/** Rows from (counted from 0) up to, not with, to. */
export type Run = { from: number; to: number }

export const ROW_GAP = 14  // Rows.tsx's pb-3.5, part of each row's height

const LINE = 24

/** About how tall a row will be, before it was ever drawn. Only the scroll bar shows how far off it is: the view stays
 * on its row when the real height comes (keepPlace.ts). */
export function guess(it: Item): number {
  if (it.kind === 'tool') return ROW_GAP + (it.todos ? 46 + it.todos.length * 24 : 42) + (it.plan ? textual(it.plan, 100) + 25 : 0)
  if (it.kind === 'note' && it.text.includes('\n')) return ROW_GAP + 22 + it.text.split('\n').length * 19.5  // Printed.tsx's
  if (it.kind === 'command' || it.kind === 'note') return ROW_GAP + 20
  return ROW_GAP + (it.kind === 'user' ? textual(it.text, 75) + 22 : textual(it.text, 100))
}

function textual(text: string, wide: number): number {
  let breaks = 0
  for (let at = text.indexOf('\n'); at >= 0; at = text.indexOf('\n', at + 1)) breaks++
  return (breaks + Math.ceil(text.length / wide) || 1) * LINE
}

/** Where each row begins, from the first row's top; one more at the end: how tall they are together. */
export function topsOf(items: readonly Item[], tall: (it: Item) => number): Float64Array {
  const tops = new Float64Array(items.length + 1)
  for (let i = 0; i < items.length; i++) tops[i + 1] = tops[i] + tall(items[i])
  return tops
}

/** The row at y (from the first row's top); the first or the last for a y before or after them all. */
export function rowAt(tops: Float64Array, y: number): number {
  let low = 0, high = Math.max(tops.length - 2, 0)
  while (low < high) {
    const mid = (low + high + 1) >> 1
    if (tops[mid] <= y) low = mid
    else high = mid - 1
  }
  return low
}

/** The rows that show anything between two heights. */
export function between(tops: Float64Array, top: number, bottom: number): Run {
  const n = tops.length - 1
  if (n < 1) return { from: 0, to: 0 }
  return { from: rowAt(tops, top), to: rowAt(tops, bottom) + 1 }
}

/** The runs in order, cut to the n rows there are, those that touch made one. */
export function joined(runs: Run[], n: number): Run[] {
  const out: Run[] = []
  const inside = runs.map((r) => ({ from: Math.max(0, r.from), to: Math.min(n, r.to) })).filter((r) => r.from < r.to)
  for (const r of inside.sort((a, b) => a.from - b.from)) {
    const last = out.at(-1)
    if (last && r.from <= last.to) last.to = Math.max(last.to, r.to)
    else out.push(r)
  }
  return out
}

export const holds = (runs: readonly Run[], want: Run) =>
  want.from >= want.to || runs.some((r) => r.from <= want.from && r.to >= want.to)
