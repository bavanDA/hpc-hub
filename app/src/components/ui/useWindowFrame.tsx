import { type CSSProperties, type PointerEvent as ReactPointerEvent, type MouseEvent as ReactMouseEvent, useCallback, useEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { outsideViewport, popOutBounds, type WindowBounds } from './fileWindowSpec'
import {
  canDragFrom, clearRect, clampRect, defaultRect, edgeCursor, loadRect, moveRect, resizeRect, saveRect,
  type Edge, type FrameSpec, type Rect, type Viewport,
} from './windowFrame'

const HANDLES: { edge: Edge; className: string }[] = [
  { edge: 'n', className: 'absolute -top-1 left-3 right-3 z-20 h-2 cursor-ns-resize touch-none' },
  { edge: 's', className: 'absolute -bottom-1 left-3 right-3 z-20 h-2 cursor-ns-resize touch-none' },
  { edge: 'w', className: 'absolute top-3 bottom-3 -left-1 z-20 w-2 cursor-ew-resize touch-none' },
  { edge: 'e', className: 'absolute top-3 bottom-3 -right-1 z-20 w-2 cursor-ew-resize touch-none' },
  { edge: 'nw', className: 'absolute -top-1.5 -left-1.5 z-30 size-3.5 cursor-nwse-resize touch-none' },
  { edge: 'ne', className: 'absolute -top-1.5 -right-1.5 z-30 size-3.5 cursor-nesw-resize touch-none' },
  { edge: 'sw', className: 'absolute -bottom-1.5 -left-1.5 z-30 size-3.5 cursor-nesw-resize touch-none' },
  { edge: 'se', className: 'absolute -bottom-1.5 -right-1.5 z-30 size-3.5 cursor-nwse-resize touch-none' },
]

function viewport(): Viewport {
  if (typeof window === 'undefined') return { width: 1280, height: 800 }
  return { width: window.innerWidth, height: window.innerHeight }
}

/** Movable and resizable frame state for an overlay window. Double-click the header to restore default size and center.
 *  When onDragOut is given, dragging the header outside the main window pops the preview into a native OS window. */
export function useWindowFrame(
  spec: FrameSpec,
  enabled = true,
  onDragOut?: (bounds: Required<WindowBounds>) => void,
) {
  const initial = useRef<{ rect: Rect; custom: boolean } | null>(null)
  if (!initial.current) initial.current = loadRect(spec, viewport())

  const [rect, setRect] = useState<Rect>(initial.current.rect)
  const [dragging, setDragging] = useState(false)
  const customRef = useRef(initial.current.custom)
  const rectRef = useRef(rect)
  rectRef.current = rect
  const dragOutRef = useRef(onDragOut)
  dragOutRef.current = onDragOut
  const stopRef = useRef<(() => void) | null>(null)

  useEffect(() => () => { stopRef.current?.() }, [])

  useEffect(() => {
    if (!enabled) return
    const sync = () => {
      const vp = viewport()
      setRect((prev) => {
        const next = customRef.current ? clampRect(spec, prev, vp) : defaultRect(spec, vp)
        return prev.x === next.x && prev.y === next.y && prev.width === next.width && prev.height === next.height
          ? prev : next
      })
    }
    sync()
    window.addEventListener('resize', sync)
    return () => window.removeEventListener('resize', sync)
  }, [enabled, spec])

  const startDrag = useCallback((e: ReactPointerEvent, mode: 'move' | Edge) => {
    if (!enabled || e.button !== 0) return
    e.preventDefault()
    e.stopPropagation()
    stopRef.current?.()

    const fromX = e.clientX
    const fromY = e.clientY
    const start = rectRef.current
    const grabX = fromX - start.x
    const grabY = fromY - start.y
    const prevCursor = document.body.style.cursor
    const prevSelect = document.body.style.userSelect
    let moved = false
    let popped = false
    let latest = start

    document.body.style.cursor = mode === 'move' ? 'grabbing' : edgeCursor(mode)
    document.body.style.userSelect = 'none'
    setDragging(true)

    const tryPopOut = (m: PointerEvent) => {
      if (popped || mode !== 'move' || !dragOutRef.current) return false
      if (!outsideViewport(m.clientX, m.clientY, viewport())) return false
      popped = true
      finish()
      dragOutRef.current(popOutBounds(m.screenX, m.screenY, grabX, grabY, start))
      return true
    }

    const onMove = (m: PointerEvent) => {
      if (tryPopOut(m)) return
      const dx = m.clientX - fromX
      const dy = m.clientY - fromY
      if (!moved && (dx !== 0 || dy !== 0)) moved = true
      const vp = viewport()
      latest = mode === 'move' ? moveRect(spec, start, dx, dy, vp) : resizeRect(spec, start, mode, dx, dy, vp)
      rectRef.current = latest
      setRect(latest)
    }

    const onUp = (m: PointerEvent) => {
      if (tryPopOut(m)) return
      finish()
    }

    const finish = () => {
      stopRef.current = null
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', finish)
      window.removeEventListener('blur', finish)
      document.body.style.cursor = prevCursor
      document.body.style.userSelect = prevSelect
      setDragging(false)
      if (moved && !popped) {
        customRef.current = true
        saveRect(spec, latest)
      }
    }

    stopRef.current = finish
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', finish)
    window.addEventListener('blur', finish)
  }, [enabled, spec])

  const reset = useCallback(() => {
    customRef.current = false
    clearRect(spec)
    const next = defaultRect(spec, viewport())
    rectRef.current = next
    setRect(next)
  }, [spec])

  const onHeaderPointerDown = useCallback((e: ReactPointerEvent) => {
    if (!canDragFrom(e.target as HTMLElement | null)) return
    startDrag(e, 'move')
  }, [startDrag])

  const onHeaderDoubleClick = useCallback((e: ReactMouseEvent) => {
    if (!enabled || !canDragFrom(e.target as HTMLElement | null)) return
    reset()
  }, [enabled, reset])

  const style: CSSProperties | undefined = enabled
    ? { left: rect.x, top: rect.y, width: rect.width, height: rect.height }
    : undefined

  const dragProps = enabled
    ? { onPointerDown: onHeaderPointerDown, onDoubleClick: onHeaderDoubleClick }
    : {}

  const label = t('app.resizeWindow')
  const handles = enabled ? (
    <>
      {HANDLES.map(({ edge, className }) => (
        <div key={edge} role="separator" aria-label={label} data-resize={edge}
          onPointerDown={(e) => startDrag(e, edge)} className={className} />
      ))}
      <svg aria-hidden="true" viewBox="0 0 10 10"
        className="pointer-events-none absolute right-1 bottom-1 z-20 size-2.5 text-dim/45">
        <path d="M9 1L1 9M9 5L5 9" stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" />
      </svg>
    </>
  ) : null

  return { rect, dragging, style, dragProps, handles, reset }
}
