// The tab strip's drag, read from the source (a drag needs a window to be felt).
import { describe, expect, it } from 'vitest'

import strip from './TabStrip.tsx?raw'

// 2026-12-10, tried on Windows: "when we drag in browser, we see that it is moving and feel it with mouse. in here we
// don't see it until we release the drag"
describe('a dragged tab shows', () => {
  it('as a ghost that follows the pointer once the press has moved', () => {
    expect(strip).toContain("if (!ghost && Math.hypot(e.clientX - h.x, e.clientY - h.y) < DRAG_PX) return")
    expect(strip).toContain("setGhost({ title: x.title, ...ghostAt(e.clientX, e.clientY, w, hh), out: outside(e.clientX, e.clientY, w, hh) })")
  })

  it('says what letting go does once the pointer is outside the window', () => {
    expect(strip).toContain("{ghost.out ? t('terminals.window.dropOut') : ghost.title}")
  })

  it('goes when the pointer is let go or the press is cancelled', () => {
    expect(strip).toContain("  const letGo = () => { held.current = null; setGhost(null) }")
    expect(strip).toContain("onPointerCancel={letGo}")
    const up = strip.indexOf("void moveOut(x, { x: e.screenX, y: e.screenY })")
    expect(up).toBeGreaterThan(0)
    expect(strip.indexOf("letGo()", up)).toBeGreaterThan(up)  // after the move out, on every release
  })
})
