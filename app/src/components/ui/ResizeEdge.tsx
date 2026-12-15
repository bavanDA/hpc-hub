import { useMemo, useState } from 'react'

import { t } from '../../i18n'
import { clampWidth, hoverArm, keyStep, saveWidth, savedWidth, type Panel } from './width'

/** A side panel's remembered width, and the edge that changes it; put the edge inside the panel (it is `relative`). */
export function useWidth(panel: Panel) {
  const [width, setWidth] = useState(() => savedWidth(panel, window.innerWidth))
  const [dragging, setDragging] = useState(false)
  const [armed, setArmed] = useState(false)  // after a 0.5 s rest on the edge, or when it has the keyboard's focus
  const arm = useMemo(() => hoverArm(setArmed), [])
  const set = (w: number) => { const c = clampWidth(panel, w, window.innerWidth); setWidth(c); saveWidth(panel, c) }
  const drag = (e: React.PointerEvent) => {
    if (!armed) return  // a click on the edge before the wait is a click on what is under it
    e.preventDefault()
    const from = e.clientX, start = width
    setDragging(true)
    const move = (m: PointerEvent) => setWidth(clampWidth(panel, start + m.clientX - from, window.innerWidth))
    const up = (m: PointerEvent) => {
      setDragging(false)
      setArmed(false)
      set(start + m.clientX - from)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }
  const edge = (
    <div role="separator" aria-orientation="vertical" aria-label={t('app.resize')} tabIndex={0}
      aria-valuenow={width} onPointerDown={drag} onDoubleClick={() => { if (armed) set(panel.usual) }}
      onPointerEnter={arm.enter} onPointerLeave={() => { if (!dragging) arm.leave() }}
      onFocus={() => setArmed(true)} onBlur={() => setArmed(false)}
      onKeyDown={(e) => { const d = keyStep(e.key, e.shiftKey); if (d) { e.preventDefault(); set(width + d) } }}
      // 12 px to land on, 6 each side of the panel's line (2026-12-14: "I need to hover exactly over the vertical
      // line to be able to see the width control"); once awake, a 4 px line in its middle shows it
      // (2026-12-15: "make the pixel to 4 px for ... a thin 2 px line")
      className={`absolute inset-y-0 -right-[6px] z-10 w-[12px] outline-none ${armed || dragging
        ? 'cursor-col-resize after:absolute after:inset-y-0 after:left-[4px] after:w-[4px] after:bg-accent' : ''}`} />
  )
  return { width, dragging, edge }
}
