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

// A tab's own window dragged by its grip (Grip.tsx) tells the main window where the pointer is (DRAG); the main window
// answers whether that is over its tab strip (ZONE), where letting go puts the tab back (merge.ts).
export const DRAG = 'tab-window:drag'
export const ZONE = 'tab-window:zone'
export type Drag = { label: string; phase: 'move' | 'drop'; x: number; y: number }  // x, y: on the screen
export type Zone = { label: string; over: boolean }
export type Rect = { x: number; y: number; w: number; h: number }

/** The pointer at (x, y) on the screen is over the strip, a rectangle on the screen. */
export const overStrip = (x: number, y: number, s: Rect) => x >= s.x && y >= s.y && x <= s.x + s.w && y <= s.y + s.h

/** Where a window held at the pointer goes when the pointer moved from one place on the screen to another. */
export function carried(win: { x: number; y: number }, from: { x: number; y: number }, to: { x: number; y: number }) {
  return { x: Math.round(win.x + to.x - from.x), y: Math.round(win.y + to.y - from.y) }
}
const GHOST = { width: 260, height: 36 }

/** Where the ghost of a dragged tab shows, by the pointer at (x, y): a little below and right of it, and always inside
 * the window (w by h), since nothing of the page can show beyond it. So the ghost follows the pointer to the edge and
 * waits there while the pointer is outside, the sign that the drag is still on. */
export function ghostAt(x: number, y: number, w: number, h: number): { x: number; y: number } {
  const clamp = (v: number, hi: number) => Math.min(Math.max(v, 4), Math.max(4, hi))
  return { x: clamp(x + 12, w - GHOST.width - 4), y: clamp(y + 12, h - GHOST.height - 4) }
}

/** Where the new window goes when the tab was dropped at a point of the screen: under the pointer, its title bar
 * in the hand. Never off the main screen's top or left; on a screen left of or above it the places are negative. */
export function placeAt(at: { x: number; y: number }): { x: number; y: number } {
  const to = (v: number, back: number) => v < 0 ? Math.round(v - back) : Math.max(0, Math.round(v - back))
  return { x: to(at.x, 120), y: to(at.y, 16) }
}
