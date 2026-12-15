// Dragging the Code tree's rows onto a folder. While it goes on the tree is not drawn again: the label, the lit folder
// and the scrolling are set on the page directly, once a frame, and a clear sheet over the window keeps everything
// under the pointer still (rows lighting up, their path tips, the PDF beside the tree). 2026-12-08 owner: "super
// laggy and slow"; 2026-12-11: "it is very lagging", and the list didn't scroll at its edges.
import { useEffect, useRef, useState, type PointerEvent as Press, type ReactNode, type RefObject } from 'react'

import { t, tn } from '../../../i18n'
import { basename, parent } from '../../files/format'
import { canMove, edgeScroll, farEnough, rowAt } from './treeMove'

type Point = { x: number; y: number }

/** Lights the folder a drop would go to (its row, or the whole tree for the open folder), and no other. */
function light(box: HTMLElement, dir: string | null) {
  box.querySelectorAll('[data-lit]').forEach((r) => r.removeAttribute('data-lit'))
  box.toggleAttribute('data-lit', !!dir && box.dataset.drop === dir)
  if (!dir || box.dataset.drop === dir) return
  for (const r of box.querySelectorAll<HTMLElement>('[data-dir]')) if (r.dataset.path === dir) { r.setAttribute('data-lit', ''); return }
}

/** The folder a drop at this point goes to: by where the rows are, as the sheet covers them. null outside the tree. */
function folderAt(box: HTMLElement, at: Point): string | null {
  const b = box.getBoundingClientRect()
  if (at.x < b.left || at.x >= b.right || at.y < b.top || at.y >= b.bottom) return null
  const rows = box.querySelectorAll<HTMLElement>('[data-drop]')
  const i = rowAt(rows.length, (n) => rows[n].getBoundingClientRect(), at.y)
  return (i < 0 ? box : rows[i]).dataset.drop ?? null
}

export function useRowDrag({ box, taking, onMove }: {
  box: RefObject<HTMLDivElement | null>
  taking: (path: string) => string[]                 // what a press on this row drags
  onMove: (paths: string[], dir: string) => void
}): { press: (ev: Press, path: string) => void; justEnded: () => boolean; element: ReactNode } {
  const [moving, setMoving] = useState<string[] | null>(null)
  const ghost = useRef<HTMLDivElement>(null)
  const into = useRef<HTMLDivElement>(null)
  const ended = useRef(0)  // the click that follows a drag's release isn't a click on the row
  const end = useRef<(() => void) | null>(null)
  useEffect(() => () => end.current?.(), [])  // the tree went away in the middle of one
  const done = useRef(onMove)
  useEffect(() => { done.current = onMove })

  const press = (ev: Press, path: string) => {
    const el = box.current
    if (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || !el) return
    const from = { x: ev.clientX, y: ev.clientY }
    const paths = taking(path)
    let at = from, on = false, frame = 0, before = 0, last: string | null = null
    const show = (time: number) => {
      const speed = edgeScroll(at, el.getBoundingClientRect())
      const was = el.scrollTop
      if (speed) el.scrollTop += speed * Math.min(before ? time - before : 16, 50)
      before = time
      if (ghost.current) ghost.current.style.transform = `translate(${at.x + 12}px, ${at.y + 8}px)`
      const dir = folderAt(el, at)
      const lit = canMove(paths, dir, parent) ? dir : null
      if (lit !== last) {
        last = lit
        light(el, lit)
        if (into.current) into.current.textContent = lit ? t('code.tree.moveInto', { dir: basename(lit) || lit }) : ''
      }
      const goes = el.scrollTop !== was  // held at an edge: on to the next frame, with the pointer still
      frame = goes ? requestAnimationFrame(show) : 0
      if (!goes) before = 0
    }
    const draw = () => { if (!frame) frame = requestAnimationFrame(show) }
    const move = (m: PointerEvent) => {
      at = { x: m.clientX, y: m.clientY }
      if (!on) {
        if (!farEnough(from, at)) return
        on = true
        setMoving(paths)
      }
      draw()
    }
    const wheel = (w: WheelEvent) => { if (on) { el.scrollTop += w.deltaY; draw() } }  // the sheet takes the wheel
    const stop = (m: PointerEvent | null) => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      window.removeEventListener('keydown', esc)
      window.removeEventListener('wheel', wheel)
      end.current = null
      if (frame) cancelAnimationFrame(frame)
      if (!on) return
      setMoving(null)
      light(el, null)
      ended.current = Date.now()
      const dir = m ? folderAt(el, { x: m.clientX, y: m.clientY }) : null
      if (canMove(paths, dir, parent)) done.current(paths.filter((x) => parent(x) !== dir), dir)
    }
    const up = (m: PointerEvent) => stop(m)
    const cancel = () => stop(null)
    const esc = (k: KeyboardEvent) => { if (k.key === 'Escape') stop(null) }
    end.current?.()
    end.current = cancel
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    window.addEventListener('keydown', esc)
    window.addEventListener('wheel', wheel, { passive: true })
  }

  const element = moving && <>
    <div aria-hidden className="fixed inset-0 z-40 cursor-grabbing" />
    <div ref={ghost} aria-hidden className="pointer-events-none fixed top-0 left-0 z-50 max-w-[360px] rounded-md bg-raised
      px-2 py-1 text-sm shadow-[var(--shadow-menu)] will-change-transform">
      <div className="truncate">{t('code.tree.moving', { what: moving.length === 1 ? basename(moving[0])
        : tn('code.files.items', moving.length) })}</div>
      <div ref={into} className="truncate text-xs text-dim" />
    </div>
  </>
  return { press, justEnded: () => Date.now() - ended.current < 300, element }
}
