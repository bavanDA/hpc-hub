// The view stays on what you read while the chat around it changes: earlier messages read back and put above, a row
// above that turns out taller than guessed (rowWindow.ts), a picture that loads. It moves by as much as the row at
// the top of the view moved, never by what came in below meanwhile. The web view's own anchoring is off on the list.
import { rowAt } from './rowWindow'

/** The row at the top of the view, and where it began in what scrolls. */
export type Place = { id: string; at: number }

/** above: how far down the first row begins in what scrolls (the notes over the rows). */
export function placeOf(items: readonly { id: string }[], tops: Float64Array, scrollTop: number, above: number): Place | null {
  if (!items.length) return null
  const i = rowAt(tops, scrollTop - above)
  return { id: items[i].id, at: above + tops[i] }
}

/** How far to scroll so that row shows where it showed: 0 once it is gone, or when there was none. */
export function kept(p: Place | null, index: ReadonlyMap<string, number>, tops: Float64Array, above: number): number {
  const i = p ? index.get(p.id) : undefined
  return p && i !== undefined ? above + tops[i] - p.at : 0
}
