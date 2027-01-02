// The reading copy moves like the terminal it covers: by whole rows, so no line is cut at its edges.

/** How many whole rows fit in a height, three at least. */
export const rowsIn = (height: number, row: number) => Math.max(3, Math.floor(height / row))

const LINES = 1, PAGES = 2  // WheelEvent.deltaMode

/** What a turn of the wheel moves: whole rows, and the pixels left over for the next turn (a touchpad sends a few at a
 *  time). Turning round starts from nothing. */
export function wheelRows(left: number, delta: number, mode: number, row: number, page: number): { rows: number; left: number } {
  const px = mode === LINES ? delta * row : mode === PAGES ? delta * page : delta
  const sum = (Math.sign(left) === -Math.sign(px) ? 0 : left) + px
  const rows = Math.trunc(sum / row)
  return { rows: rows || 0, left: sum - rows * row }  // no -0
}

/** A turn of the wheel that is not for the rows: a zoom, or sideways, to read a long line to its end (with Shift, which
 * Chromium tells as an upright turn). */
export const leaves = (e: { ctrlKey: boolean; shiftKey: boolean; deltaX: number; deltaY: number }) =>
  e.ctrlKey || e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)
