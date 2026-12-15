import { ChevronLeft, ChevronRight, X } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { useToast } from '../useToast'
import { SessionMenu } from './SessionMenu'
import { close, type Tab } from './tabs'
import { arrowStep, intoView, overflow, wheelShift } from './stripScroll'
import { select } from './tabStore'
import { isDead } from './workspace/marks'
import { LiveIcon } from './workspace/LiveIcon'
import { StateMark } from './workspace/StateMark'
import { useTabFacts } from './workspace/useMark'
import { onOver, overLabel, stripIs } from './window/merge'
import { DRAG_PX, ghostAt, outside } from './window/spec'
import { canMoveOut, moveOut } from './window/tabWindow'

export function TabStrip({ tabs, current, onChanged }:
  { tabs: Tab[]; current: string | null; onChanged: () => void }) {
  const toast = useToast()
  const tab = tabs.find((x) => x.key === current)
  // a tab held by the pointer, and the ghost of it that follows the pointer once it is dragged (2026-12-10: with
  // nothing moving on the screen, a drag felt like nothing until the window appeared on release)
  const held = useRef<{ key: string; x: number; y: number } | null>(null)
  const [ghost, setGhost] = useState<{ title: string; x: number; y: number; out: boolean } | null>(null)
  const letGo = () => { held.current = null; setGhost(null) }
  // a tab's own window dragged over the strip: the strip says where it is, and shows the tab is about to come back
  const strip = useRef<HTMLDivElement>(null)
  const [coming, setComing] = useState(() => overLabel() !== null)
  useEffect(() => {
    const stop = stripIs(() => {
      const r = strip.current?.getBoundingClientRect()
      return r ? { x: r.x, y: r.y, w: r.width, h: r.height } : null
    })
    const un = onOver(() => setComing(overLabel() !== null))
    return () => { stop(); un() }
  }, [])
  // closing a session's tab only hides it: say so, so nobody thinks the work was stopped
  const shut = (x: Tab) => {
    close(x.key)
    if (x.session && !x.ended) toast(t('terminals.tabs.stillRunning', { title: x.title }))
  }
  // a tab keeps its width, as VS Code's do (2026-12-14, tried shrinking them to fit: five tabs became "Claude ..."
  // three times over, "the scroll got worse"); the row scrolls: by the wheel, by an arrow at each end that says more
  // tabs are past it, and by its scrollbar, which shows while the pointer is over the strip (index.css); the tab
  // picked comes into view (2026-12-12: "the scroll at the top for tabs are weird"; 2026-12-14: "in vscode, it
  // shows scroll when we hover over it and there is a triangle at the end of tabs to show it continues")
  const row = useRef<HTMLDivElement>(null)
  const [over, setOver] = useState({ left: 0, right: 0 })
  const measure = () => { const el = row.current; if (el) setOver(overflow(el.scrollLeft, el.scrollWidth, el.clientWidth)) }
  useLayoutEffect(() => {
    const el = row.current
    if (!el) return
    measure()
    const watch = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    watch?.observe(el)
    return () => watch?.disconnect()
  }, [tabs.length])
  useLayoutEffect(() => {
    const el = row.current
    const me = el?.querySelector<HTMLElement>('[data-current="true"]')
    if (!el || !me) return
    el.scrollTo({ left: intoView(el.scrollLeft, el.clientWidth, me.offsetLeft, me.offsetWidth), behavior: 'smooth' })
  }, [current])
  const slide = (dir: -1 | 1) => { const el = row.current; if (el) el.scrollBy({ left: dir * arrowStep(el.clientWidth), behavior: 'smooth' }) }
  return (
    <div ref={strip} className="relative flex h-11 shrink-0 items-center gap-1 border-b border-line pr-2">
      {coming && (
        <div className="pointer-events-none absolute inset-0 z-40 grid place-items-center border-2 border-dashed
          border-accent bg-window/90 text-sm">{t('terminals.window.dropHere')}</div>
      )}
      {over.left > 0 && <Arrow dir={-1} onClick={slide} />}
      <div ref={row} onScroll={measure}
        onWheel={(e) => { const d = wheelShift(e.deltaX, e.deltaY, e.shiftKey); if (d) e.currentTarget.scrollBy({ left: d }) }}
        // relative: the row, not the strip with its arrows, is its tabs' offsetParent, so a tab's offsetLeft is where
        // it sits in what scrolls (review of PR 12: with the left arrow showing, a picked tab stayed cut off)
        className="relative flex h-full min-w-0 flex-1 overflow-x-auto">
        {tabs.map((x) => (
          <div key={x.key} onClick={() => select(x.key)} title={x.session || x.title} data-current={x.key === current}
            // dragged out of the window, the tab gets a window of its own. Not from its close button: a held
            // pointer would take that button's click
            onPointerDown={(e) => {
              if (e.button === 0 && canMoveOut(x) && !(e.target as Element).closest('button')) {
                e.currentTarget.setPointerCapture(e.pointerId)
                held.current = { key: x.key, x: e.clientX, y: e.clientY }
              }
            }}
            onPointerMove={(e) => {
              const h = held.current
              if (!h || h.key !== x.key || !e.currentTarget.hasPointerCapture(e.pointerId)) return
              if (!ghost && Math.hypot(e.clientX - h.x, e.clientY - h.y) < DRAG_PX) return
              const [w, hh] = [window.innerWidth, window.innerHeight]
              setGhost({ title: x.title, ...ghostAt(e.clientX, e.clientY, w, hh), out: outside(e.clientX, e.clientY, w, hh) })
            }}
            onPointerUp={(e) => {
              if (canMoveOut(x) && e.currentTarget.hasPointerCapture(e.pointerId)
                && outside(e.clientX, e.clientY, window.innerWidth, window.innerHeight)) {
                void moveOut(x, { x: e.screenX, y: e.screenY })
              }
              letGo()
            }}
            onPointerCancel={letGo}
            className={`flex h-full max-w-[220px] min-w-[120px] shrink-0 items-center gap-2 border-b-2 pr-1 pl-3 ${
              x.key === current ? 'border-accent font-semibold' : 'border-transparent text-dim hover:bg-hover'}`}>
            <TabLabel tab={x} />
            <button aria-label={t('common.close')} title={x.session ? t('terminals.tabs.closeKeeps') : t('common.close')}
              onClick={(e) => { e.stopPropagation(); shut(x) }}
              className="grid size-6 shrink-0 place-items-center rounded text-dim hover:bg-hover hover:text-text">
              <X size={14} /></button>
          </div>
        ))}
      </div>
      {over.right > 0 && <Arrow dir={1} onClick={slide} />}
      {tab?.session && (
        <SessionMenu key={tab.key} onChanged={onChanged}
          target={{ cluster: tab.cluster, name: tab.session, kind: tab.kind, node: tab.node, title: tab.title }} />
      )}
      {ghost && (
        <div aria-hidden style={{ left: ghost.x, top: ghost.y }}
          className={`pointer-events-none fixed z-50 max-w-[260px] truncate rounded-xl border border-line bg-window px-3
            py-1.5 text-sm shadow-lg ${ghost.out ? 'border-accent' : ''}`}>
          {ghost.out ? t('terminals.window.dropOut') : ghost.title}
        </div>
      )}
    </div>
  )
}

/** An arrow at an end of the strip, there only while tabs are out of sight past it. */
function Arrow({ dir, onClick }: { dir: -1 | 1; onClick: (dir: -1 | 1) => void }) {
  const Icon = dir < 0 ? ChevronLeft : ChevronRight
  return (
    <button type="button" onClick={() => onClick(dir)}
      aria-label={dir < 0 ? t('terminals.tabs.scrollLeft') : t('terminals.tabs.scrollRight')}
      className="grid h-full w-6 shrink-0 place-items-center text-dim hover:bg-hover hover:text-text">
      <Icon size={16} />
    </button>
  )
}

/** A tab's icon with its live dot, its name, and under it how its session stands (Node gone, Ended, Starting). */
function TabLabel({ tab }: { tab: Tab }) {
  const { mark } = useTabFacts(tab)
  return (
    <>
      <LiveIcon mark={mark} session={tab.session} />
      <span className="flex min-w-0 flex-1 flex-col leading-4">
        <span className={`truncate ${isDead(mark) ? 'text-faint' : tab.ended ? 'text-dim' : ''}`}>{tab.title}</span>
        <StateMark mark={mark} small />
      </span>
    </>
  )
}
