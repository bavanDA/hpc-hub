// Moving files inside the Code page's tree by dragging them onto a folder (2026-12-08 owner: "when I hold a file, I
// should be able to move it"). Pointer events, not the browser's drag and drop: with Tauri's file drop on (files
// dragged in from this computer), the browser's own drag and drop doesn't reach the page on Windows.

/** How far the pointer goes before a press on a row becomes a drag (a smaller move is still a click). */
export const DRAG_PX = 5

export const farEnough = (from: { x: number; y: number }, to: { x: number; y: number }) =>
  Math.abs(to.x - from.x) > DRAG_PX || Math.abs(to.y - from.y) > DRAG_PX

/** A move into dir does something and is allowed: not where they all are already, not into one of them or inside it. */
export function canMove(paths: string[], dir: string | null, parentOf: (p: string) => string): dir is string {
  if (!dir || !paths.length) return false
  if (paths.every((p) => parentOf(p) === dir)) return false
  return !paths.some((p) => dir === p || dir.startsWith(p.endsWith('/') ? p : p + '/'))
}

/** What a press on path drags: the picked rows when it is one of them, else that row alone. */
export const dragged = (path: string, picked: string[] | undefined) => (picked?.includes(path) ? picked : [path])

/** Near the list's top or bottom edge (or past it) a drag scrolls the list: pixels a millisecond, up is below 0, and
 *  quicker the closer to the edge. 0 in the middle and beside the list. 2026-12-11 owner: "the files should scroll". */
export const EDGE_PX = 48
export const EDGE_SPEED = 1.1

export function edgeScroll(at: { x: number; y: number },
  box: { left: number; right: number; top: number; bottom: number }): number {
  if (at.x < box.left || at.x >= box.right) return 0
  const zone = Math.min(EDGE_PX, (box.bottom - box.top) / 3)
  if (zone <= 0) return 0
  const up = (box.top + zone - at.y) / zone, down = (at.y - (box.bottom - zone)) / zone
  const near = Math.min(1, Math.max(up, down))
  return near <= 0 ? 0 : (up > down ? -1 : 1) * EDGE_SPEED * near * near
}

/** Which of count rows, listed from top to bottom, is at this height; -1 when none is. Asks a few rows, not all. */
export function rowAt(count: number, where: (i: number) => { top: number; bottom: number }, y: number): number {
  let from = 0, to = count - 1
  while (from <= to) {
    const i = (from + to) >> 1
    const r = where(i)
    if (y < r.top) to = i - 1
    else if (y >= r.bottom) from = i + 1
    else return i
  }
  return -1
}
