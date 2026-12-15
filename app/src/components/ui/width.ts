// Side panels whose edge can be dragged (2026-12-08 owner: the Code page's files, then the sidebar "as well"); each
// width is remembered under its own key.
export type Panel = { key: string; usual: number; min: number; most: number }  // most: a share of the window

export const CODE_FILES: Panel = { key: 'code.treeWidth', usual: 260, min: 180, most: 0.6 }
export const SIDEBAR: Panel = { key: 'app.sidebarWidth', usual: 220, min: 170, most: 0.35 }
// 2026-12-12: "the two tabs that are open, I should be able to modify their width": the Terminals page's Sessions
export const SESSIONS: Panel = { key: 'terminals.sessionsWidth', usual: 290, min: 220, most: 0.5 }

/** At least the panel's minimum, at most its share of the window (the page keeps the rest). */
export function clampWidth(p: Panel, w: number, windowWidth: number): number {
  const most = Math.max(p.min, Math.round(windowWidth * p.most))
  return Math.round(Math.max(p.min, Math.min(most, w)))
}

export function savedWidth(p: Panel, windowWidth: number, store: Pick<Storage, 'getItem'> | null = safeStorage()): number {
  const n = Number(store?.getItem(p.key))
  return clampWidth(p, Number.isFinite(n) && n > 0 ? n : p.usual, windowWidth)
}

export function saveWidth(p: Panel, w: number, store: Pick<Storage, 'setItem'> | null = safeStorage()) {
  try { store?.setItem(p.key, String(w)) } catch { /* quiet: no storage */ }
}

/** The edge wakes only after the pointer rests on it this long (2026-12-08 owner: "when I wait on that for more than
 * 3 seconds let me change it"; then "make it 1.5 seconds"; 2026-12-15: "make the 1.5 to 0.5 s"); passing over it on the way to the sidebar or the files
 * changes nothing. */
export const ARM_MS = 500

/** enter starts the wait, leave cancels it (and puts the edge back to sleep); onArm runs once the wait is over. */
export function hoverArm(onArm: (on: boolean) => void, ms = ARM_MS) {
  let timer: ReturnType<typeof setTimeout> | undefined
  return {
    enter() { clearTimeout(timer); timer = setTimeout(() => onArm(true), ms) },
    leave() { clearTimeout(timer); timer = undefined; onArm(false) },
  }
}

/** Arrow keys on the edge: 16 px a press, 64 with Shift. */
export function keyStep(key: string, shift: boolean): number {
  const step = shift ? 64 : 16
  return key === 'ArrowRight' ? step : key === 'ArrowLeft' ? -step : 0
}

function safeStorage(): Storage | null {
  try { return typeof localStorage === 'undefined' ? null : localStorage } catch { return null }  // quiet: no storage
}
