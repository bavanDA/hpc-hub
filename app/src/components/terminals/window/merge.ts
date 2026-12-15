// A tab's own window dragged by its grip onto the main window's tab strip puts the tab back, as a browser merges a
// window's tab into another. Asked for 2026-12-10: "I can be able to merge the new window to hpc hub like browser.
// if I drag window inside hpc-hub, it needs to show that it is about to merge".
//
// The tab window says where the pointer is as it drags (DRAG events, window/Grip.tsx). This side knows where the tab
// strip is on the screen, says back whether the pointer is over it (ZONE: both windows show it), and on the drop
// there brings the tab back.
import { getState } from '../tabStore'
import { DRAG, overStrip, ZONE, type Drag, type Rect, type Zone } from './spec'
import { bringBack } from './tabWindow'

let strip: (() => Rect | null) | null = null  // where the strip is in the page (TabStrip), asked when needed
let over: string | null = null  // the label of the window whose tab is about to come back
const listeners = new Set<() => void>()

/** The tab strip says where it is (its rectangle in the page, in CSS pixels). Answers how to stop saying. */
export function stripIs(fn: () => Rect | null): () => void {
  strip = fn
  return () => { if (strip === fn) strip = null }
}

/** The window whose tab is about to come back, while its drag is over the strip; fn runs when that changes. */
export const overLabel = () => over
export function onOver(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

function setOver(label: string | null) {
  if (over === label) return
  over = label
  listeners.forEach((fn) => fn())
}

/** The strip's place on the screen, in logical pixels as the pointer's screen position is. */
async function onScreen(): Promise<Rect | null> {
  const r = strip?.()
  if (!r) return null
  const { getCurrentWindow } = await import('@tauri-apps/api/window')
  const w = getCurrentWindow()
  const [at, scale] = await Promise.all([w.innerPosition(), w.scaleFactor()])
  return { x: at.x / scale + r.x, y: at.y / scale + r.y, w: r.w, h: r.h }
}

/** A tab window's drag: the pointer moved, or let go. */
export async function dragged(d: Drag): Promise<void> {
  const s = await onScreen()
  const on = !!s && overStrip(d.x, d.y, s)
  if (d.phase === 'move') {
    setOver(on ? d.label : null)
    const { emit } = await import('@tauri-apps/api/event')
    await emit(ZONE, { label: d.label, over: on } satisfies Zone)
    return
  }
  setOver(null)
  if (!on) return
  const tab = getState().tabs.find((t) => t.out === d.label)
  if (tab) bringBack(tab)
}

let hearing = false
/** The main window hears the tab windows' drags (from the first tab moved out). */
export async function hearDrags(): Promise<void> {
  if (hearing) return
  hearing = true
  const { listen } = await import('@tauri-apps/api/event')
  await listen<Drag>(DRAG, (e) => void dragged(e.payload))
}
