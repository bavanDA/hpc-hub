// The bar at the top of a tab's own window: drag it and the window follows the pointer; over the main window's tab
// strip both windows say the tab is about to go back, and letting go there puts it back (window/merge.ts). The
// system's title bar moves the window too, but a drag by it tells the page nothing, not even when it ends.
import { GripHorizontal } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { t } from '../../../i18n'
import { noted } from '../../report/recent'
import { carried, DRAG, ZONE, type Drag, type Zone } from './spec'

type Held = { label: string; from: { x: number; y: number }; win: { x: number; y: number }; moving: boolean
  last?: { x: number; y: number } }

async function tauri() {
  const [{ getCurrentWindow }, { emit, listen }, { LogicalPosition }] = await Promise.all([
    import('@tauri-apps/api/window'), import('@tauri-apps/api/event'), import('@tauri-apps/api/dpi')])
  return { getCurrentWindow, emit, listen, LogicalPosition }
}

export function Grip({ title }: { title: string }) {
  const held = useRef<Held | null>(null)
  const [over, setOver] = useState(false)
  useEffect(() => {
    let un: (() => void) | undefined
    let gone = false
    tauri().then(async ({ getCurrentWindow, listen }) => {
      const label = getCurrentWindow().label
      const stop = await listen<Zone>(ZONE, (e) => { if (e.payload.label === label) setOver(e.payload.over) })
      if (gone) stop(); else un = stop
    }).catch(noted("Could not listen for the main window's answer to a drag"))
    return () => { gone = true; un?.() }
  }, [])

  const say = async (phase: Drag['phase'], x: number, y: number) => {
    const { getCurrentWindow, emit } = await tauri()
    await emit(DRAG, { label: getCurrentWindow().label, phase, x, y } satisfies Drag)
  }

  /** The window follows the pointer: one move at a time, the latest place wins. */
  const follow = async (h: Held, to: { x: number; y: number }) => {
    h.last = to
    if (h.moving) return
    h.moving = true
    try {
      const { getCurrentWindow, LogicalPosition } = await tauri()
      while (h.last && held.current === h) {
        const at = carried(h.win, h.from, h.last)
        h.last = undefined
        await getCurrentWindow().setPosition(new LogicalPosition(at.x, at.y))
      }
    } finally {
      h.moving = false
    }
  }

  return (
    <div onPointerDown={(e) => {
        if (e.button !== 0) return
        e.currentTarget.setPointerCapture(e.pointerId)
        const from = { x: e.screenX, y: e.screenY }
        tauri().then(async ({ getCurrentWindow }) => {
          const w = getCurrentWindow()
          const [at, scale] = await Promise.all([w.outerPosition(), w.scaleFactor()])
          held.current = { label: w.label, from, win: { x: at.x / scale, y: at.y / scale }, moving: false }
        }).catch(noted('Could not start moving the tab window'))
      }}
      onPointerMove={(e) => {
        const h = held.current
        if (!h || !e.currentTarget.hasPointerCapture(e.pointerId)) return
        void follow(h, { x: e.screenX, y: e.screenY })
        void say('move', e.screenX, e.screenY).catch(noted('Could not tell the main window about a drag'))
      }}
      onPointerUp={(e) => {
        if (!held.current) return
        held.current = null
        setOver(false)
        void say('drop', e.screenX, e.screenY).catch(noted('Could not tell the main window about a drop'))
      }}
      onPointerCancel={() => { held.current = null; setOver(false) }}
      className={`flex h-7 shrink-0 cursor-grab items-center gap-2 border-b px-3 text-xs select-none active:cursor-grabbing ${
        over ? 'border-accent bg-accent/10 text-text' : 'border-line text-dim'}`}>
      <GripHorizontal size={14} className="shrink-0" />
      <span className="truncate">{over ? t('terminals.window.dropIn') : t('terminals.window.grip', { title })}</span>
    </div>
  )
}
