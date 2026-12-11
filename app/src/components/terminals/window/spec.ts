// A tab in a window of its own: what that window is told about its tab (in its address), and when a tab dragged
// by the mouse has left the window. Pure, so it is tested without a window.
import type { Tab } from '../tabs'

export type Spec = { window: number; cluster: string; session: string; kind: 'tmux' | 'screen'; node: string
  title: string; color: string }

type Told = Pick<Tab, 'cluster' | 'session' | 'kind' | 'node' | 'title' | 'color'>

/** The address of a tab's own window. */
export function address(tab: Told, n: number): string {
  const q = new URLSearchParams({ window: String(n), cluster: tab.cluster, session: tab.session, kind: tab.kind,
    node: tab.node, title: tab.title, color: tab.color })
  return `index.html?${q}`
}

/** What an address says, or null when it is not a tab's own window (the main one). */
export function specOf(search: string): Spec | null {
  const q = new URLSearchParams(search)
  const n = Number(q.get('window')) || 0
  const [cluster, session] = [q.get('cluster') ?? '', q.get('session') ?? '']
  if (n < 1 || !cluster || !session) return null
  return { window: n, cluster, session, kind: q.get('kind') === 'screen' ? 'screen' : 'tmux', node: q.get('node') ?? '',
    title: q.get('title') || session, color: q.get('color') ?? '' }
}

/** The pointer let go of a tab at (x, y) in a window w wide and h high: was that outside the window? */
export const outside = (x: number, y: number, w: number, h: number) => x < 0 || y < 0 || x > w || y > h

export const SIZE = { width: 920, height: 640 }

export const DRAG_PX = 6  // a press that moved less than this is a click, not a drag
const GHOST = { width: 260, height: 36 }

/** Where the ghost of a dragged tab shows, by the pointer at (x, y): a little below and right of it, and always inside
 * the window (w by h), since nothing of the page can show beyond it. So the ghost follows the pointer to the edge and
 * waits there while the pointer is outside, the sign that the drag is still on. */
export function ghostAt(x: number, y: number, w: number, h: number): { x: number; y: number } {
  const clamp = (v: number, hi: number) => Math.min(Math.max(v, 4), Math.max(4, hi))
  return { x: clamp(x + 12, w - GHOST.width - 4), y: clamp(y + 12, h - GHOST.height - 4) }
}

/** Where the new window goes when the tab was dropped at a point of the screen: under the pointer, its title bar
 * in the hand. Never off the screen's top or left. */
export function placeAt(at: { x: number; y: number }): { x: number; y: number } {
  return { x: Math.max(0, Math.round(at.x - 120)), y: Math.max(0, Math.round(at.y - 16)) }
}
