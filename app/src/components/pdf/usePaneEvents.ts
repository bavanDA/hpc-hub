import { useEffect, type RefObject } from 'react'

import type { Live } from './live'
import { spotAt } from './points'
import { FITS, places } from './zoom'

type Sync = ((page: number, x: number, y: number) => void) | undefined

/** Remembers zoom and scroll, fits again when the pane changes size, zooms on ctrl+wheel, SyncTeX on double click. */
export function usePaneEvents(scroller: RefObject<HTMLDivElement | null>, live: RefObject<Live | null>,
  restoring: RefObject<boolean>, mem: RefObject<{ memory?: string }>, sync: RefObject<Sync>, ready: boolean) {
  useEffect(() => {
    const el = scroller.current
    if (!el || !ready) return
    let scrollFrame = 0
    const save = () => {
      if (scrollFrame) return
      scrollFrame = requestAnimationFrame(() => {
        scrollFrame = 0
        const me = live.current
        if (mem.current.memory && me?.doc && !restoring.current) {
          places.set(mem.current.memory, { scale: me.viewer.currentScaleValue, top: el.scrollTop, left: el.scrollLeft })
        }
      })
    }
    // Debounce fit-width re-renders while dragging a split divider or resizing the window
    let resizeTimer = 0
    const resized = new ResizeObserver(() => {
      clearTimeout(resizeTimer)
      resizeTimer = window.setTimeout(() => {
        const v = live.current?.viewer
        const value = v?.currentScaleValue
        if (v?.pdfDocument && value && FITS.includes(value)) v.currentScaleValue = value
      }, 120)
    })
    resized.observe(el)
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return
      e.preventDefault()
      const v = live.current?.viewer
      if (!v) return
      const origin: [number, number] = [e.clientX, e.clientY]
      // Trackpad pinch emits small fractional deltas at 60Hz+; use smooth scaleFactor + drawingDelay CSS zoom preview
      if (e.deltaMode === 0 && Math.abs(e.deltaY) < 40) {
        const factor = Math.exp(-e.deltaY * 0.01)
        v.updateScale({ scaleFactor: Math.min(1.25, Math.max(0.8, factor)), origin, drawingDelay: 300 })
      } else {
        v.updateScale({ steps: e.deltaY < 0 ? 1 : -1, origin, drawingDelay: 300 })
      }
    }
    const dbl = (e: MouseEvent) => {
      const me = live.current
      if (!sync.current || !me) return
      const spot = spotAt(me.viewer, e.clientX, e.clientY, e.target)
      if (!spot) return
      window.getSelection()?.removeAllRanges()
      sync.current(spot.page, spot.x, spot.y)
    }
    el.addEventListener('scroll', save, { passive: true })
    el.addEventListener('wheel', wheel, { passive: false })
    el.addEventListener('dblclick', dbl)
    return () => {
      el.removeEventListener('scroll', save)
      el.removeEventListener('wheel', wheel)
      el.removeEventListener('dblclick', dbl)
      resized.disconnect()
      clearTimeout(resizeTimer)
      cancelAnimationFrame(scrollFrame)
    }
  }, [ready, mem, sync, scroller, live, restoring])
}
