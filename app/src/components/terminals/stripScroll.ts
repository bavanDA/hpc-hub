// The tab strip's scrolling (TabStrip.tsx). 2026-12-12: "the scroll at the top for tabs are weird. Can you do
// better": the tabs keep their width, as VS Code's (shrinking them to fit left five tabs reading "Claude ...",
// 2026-12-14); the strip scrolls by the wheel, by an arrow at each end, and by a scrollbar that shows while the
// pointer is over it; the tab you pick comes into view.

/** A tab's width: its title up to the most, never under the least; the strip scrolls past that. */
export const TAB_MIN_PX = 120
export const TAB_MAX_PX = 220

/** How far the strip overflows on each side, from its scroll position; 0 and 0 when everything fits. */
export function overflow(scrollLeft: number, scrollWidth: number, clientWidth: number): { left: number; right: number } {
  const left = Math.max(0, Math.round(scrollLeft))
  const right = Math.max(0, Math.round(scrollWidth - clientWidth - scrollLeft))
  return { left, right }
}

/** How far a wheel over the strip scrolls it sideways, on top of what the browser does: a plain wheel's up and down
 * become left and right; sideways motion (a trackpad swipe, Shift+wheel) is the browser's own, which a wheel
 * handler can't stop, so 0 (review of PR 12: the strip went twice as far). */
export function wheelShift(deltaX: number, deltaY: number, shiftKey = false): number {
  return deltaX !== 0 || shiftKey ? 0 : deltaY
}

/** An arrow scrolls by most of the strip's width, so a tab seen before is still in sight. */
export const arrowStep = (clientWidth: number): number => Math.max(TAB_MIN_PX, Math.round(clientWidth * 0.8))

/** Where the strip scrolls so a tab's whole width shows; where it is when the tab is in sight already. */
export function intoView(scrollLeft: number, clientWidth: number, tabLeft: number, tabWidth: number): number {
  if (tabLeft < scrollLeft) return tabLeft
  if (tabLeft + tabWidth > scrollLeft + clientWidth) return tabLeft + tabWidth - clientWidth
  return scrollLeft
}
