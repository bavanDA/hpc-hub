// "Usage left" popover in the chat header: remaining weekly / 5-hour limits for Claude, Codex, Antigravity and Cursor,
// without spending any API quota. Opening the chat reads this agent's saved numbers; a click on Usage, /usage in the
// box, or Refresh shows what is known at once and asks each agent's own program now (usageStore.ts).
import { BarChart3, RefreshCw, X } from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { CHAT_AGENTS } from './agents'
import { partOf, readAll, readUsage, useUsage } from './usageStore'
import { agoText, buttonWindow, cardPlace, inUse, whenText, windowNow } from './usageTimes'

const IDS = CHAT_AGENTS.map((a) => a.id)
const OPEN_EVERY = 2 * 60_000  // while the card is open
const noBack = () => {}
const SAVED_EVERY = 5 * 60_000  // the button's own number, from the saved records

function barTone(left: number, resetSince: boolean): { text: string; bar: string } {
  if (resetSince) return { text: 'text-dim', bar: 'bg-ok-dot' }
  if (left <= 15) return { text: 'text-bad', bar: 'bg-bad-fill' }
  if (left <= 30) return { text: 'text-warn', bar: 'bg-amber-500' }
  return { text: 'text-ok-dot', bar: 'bg-ok-dot' }
}

/** asked: counts the times /usage was typed in the box; each opens the card. shown: the chat is the one in view. */
export function UsagePopover({ cluster, agentId, agentName, phone, asked = 0, shown = true, useBack = noBack }:
  { cluster: string; agentId: string; agentName: string; phone?: boolean; asked?: number; shown?: boolean
    useBack?: (onBack: () => void, active: boolean) => void }) {
  const [open, setOpen] = useState(false)
  const [place, setPlace] = useState<ReturnType<typeof cardPlace>>()
  const [, setTick] = useState(0)  // "5 min ago" and "resets today" go on while nothing new is read
  const box = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const parts = useUsage(cluster)

  const refresh = useCallback(() => readAll(cluster, IDS), [cluster])
  const show = useCallback(() => { setOpen(true); refresh() }, [refresh])
  const close = useCallback(() => {
    if (box.current?.contains(document.activeElement)) button.current?.focus()  // the keys aren't left on a gone card
    setOpen(false)
  }, [])
  useBack(close, open && !!phone)

  const seen = useRef(asked)
  useEffect(() => { if (asked !== seen.current) { seen.current = asked; show() } }, [asked, show])

  useEffect(() => {
    if (!shown) return
    void readUsage(cluster, agentId, false)
    const again = setInterval(() => { if (!document.hidden) void readUsage(cluster, agentId, false) }, SAVED_EVERY)
    return () => clearInterval(again)
  }, [cluster, agentId, shown])

  useEffect(() => {
    if (!open || !shown) return
    let last = Date.now()
    const use = () => {
      const back = !inUse(last)
      last = Date.now()
      if (back) refresh()  // at once, not at the next step
    }
    const uses = ['pointermove', 'keydown', 'touchstart', 'focus']
    uses.forEach((e) => window.addEventListener(e, use, { capture: true, passive: true }))
    const again = setInterval(() => { if (!document.hidden && inUse(last)) refresh() }, OPEN_EVERY)
    const tick = setInterval(() => setTick((n) => n + 1), 20_000)
    return () => {
      clearInterval(again); clearInterval(tick)
      uses.forEach((e) => window.removeEventListener(e, use, { capture: true }))
    }
  }, [open, shown, refresh])

  useLayoutEffect(() => {
    if (!open || phone) return
    const fit = () => {
      if (button.current) setPlace(cardPlace(button.current.getBoundingClientRect(), { width: innerWidth, height: innerHeight }))
    }
    fit()
    window.addEventListener('resize', fit)
    const moved = new ResizeObserver(fit)  // the chat's top bar wraps, or unwraps, after the window's own resize
    if (box.current?.parentElement) moved.observe(box.current.parentElement)
    return () => { window.removeEventListener('resize', fit); moved.disconnect() }
  }, [open, phone])

  useEffect(() => {
    if (!open || !shown) return
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close() } }
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', esc, true)  // first, so this Esc closes the card and nothing else
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc, true) }
  }, [open, shown, close])

  const mine = partOf(parts, agentId).card
  const primary = buttonWindow(mine?.windows.map(windowNow))
  const label = primary && !primary.reset_since
    ? t('terminals.chat.usage.buttonLeft', { name: agentName, pct: primary.left })
    : t('terminals.chat.usage.button')
  const tip = mine?.as_of ? t('terminals.chat.usage.tipRead', { when: agoText(mine.as_of) }) : t('terminals.chat.usage.tip')
  const each = IDS.map((id) => ({ id, name: CHAT_AGENTS.find((a) => a.id === id)?.name ?? id, ...partOf(parts, id) }))
  const loading = each.some((p) => p.busy > 0)
  // an agent with nothing known has a row only once it couldn't be read; until then one line stands for them all
  const noneRead = !loading && each.every((p) => p.failed && !p.card)  // the connection, not one agent
  const rows = noneRead ? [] : each.filter((p) => p.card || (p.failed && !p.busy))
  const unknown = each.some((p) => !p.card && !p.read && p.busy > 0)

  const body = (
    <>
      <div className="mb-3 flex items-center gap-2">
        <h3 className="flex-1 text-base font-semibold">{t('terminals.chat.usage.title')}</h3>
        <button type="button" onClick={refresh} disabled={loading}
          aria-label={t('terminals.chat.usage.refresh')} title={t('terminals.chat.usage.refresh')}
          className="grid size-7 place-items-center rounded-md text-dim hover:bg-hover hover:text-text disabled:opacity-50">
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
        </button>
        <button type="button" onClick={close} aria-label={t('common.close')}
          className="grid size-7 place-items-center rounded-md text-dim hover:bg-hover hover:text-text">
          <X size={15} />
        </button>
      </div>
      <div aria-live="polite" aria-busy={loading}
        className={`flex min-h-0 flex-col gap-2.5 overflow-y-auto ${phone ? 'max-h-[65vh]' : 'flex-1'}`}>
        {!rows.length && !loading && (
          <p className="py-4 text-center text-sm text-dim">{t(noneRead ? 'terminals.chat.usage.failedAll' : 'terminals.chat.usage.noneFound')}</p>)}
        {rows.map((part) => {
          const active = part.id === agentId
          const a = part.card
          const meta = [a?.plan, a?.as_of ? t('terminals.chat.usage.asOf', { when: agoText(a.as_of) }) : '']
            .filter(Boolean).join(' · ')
          const windows = (a?.windows ?? []).map(windowNow)
          const untouched = a?.untouched ?? []
          return (
            <div key={part.id} className={`shrink-0 rounded-xl border px-3.5 py-2.5 ${active
              ? 'border-accent/45 bg-card' : 'border-line bg-card'}`}>
              <div className="flex items-baseline gap-2">
                <b className="font-semibold">{part.name}</b>
                {part.busy > 0 && <RefreshCw size={11} className="shrink-0 animate-spin self-center text-dim"
                  aria-label={t('terminals.chat.usage.checking')} />}
                <span className="flex-1" />
                {meta && <span className="text-right text-xs text-dim">{meta}</span>}
              </div>
              {part.failed && !part.busy && (
                <p className="mt-1 text-xs text-warn">
                  {t(windows.length ? (a?.since ?? 0) > (a?.as_of ?? 0) ? 'terminals.chat.usage.failedBefore' : 'terminals.chat.usage.failedOld' : 'terminals.chat.usage.failed', { name: part.name })}</p>
              )}
              {windows.length > 0 ? (
                <div className="mt-2 flex flex-col gap-2.5">
                  {windows.map((w, i) => {
                    const tone = barTone(w.left, w.reset_since)
                    const pct = w.reset_since ? 100 : w.left
                    const right = w.resets_at
                      ? t(w.reset_since ? 'terminals.chat.usage.newWindow' : 'terminals.chat.usage.resets',
                        { when: whenText(w.resets_at) })
                      : ''
                    return (
                      <div key={`${w.label}-${i}`} className="flex flex-col gap-1">
                        <div className="flex flex-wrap items-baseline gap-x-2 text-xs whitespace-nowrap">
                          <span title={w.label} className="max-w-full min-w-0 truncate font-medium text-text">{w.label}</span>
                          <span className={`font-semibold ${tone.text}`}>
                            {w.reset_since ? t('terminals.chat.usage.resetSince')
                              : t('terminals.chat.usage.pctLeft', { pct: w.left })}</span>
                          {right && <span className="ml-auto text-dim">{right}</span>}
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-inset">
                          <div className={`h-full rounded-full transition-all duration-300 ${tone.bar}`}
                            style={{ width: `${pct}%` }} />
                        </div>
                      </div>
                    )
                  })}
                </div>
              ) : a && !part.failed && !part.busy && untouched.length === 0 ? (
                <p className="mt-1.5 text-xs text-dim">
                  {a.no_limits ? t('terminals.chat.usage.noLimits', { name: part.name })
                    : part.id === 'cursor' ? t('terminals.chat.usage.noLocal', { name: part.name })
                    : t('terminals.chat.usage.noRecord')}</p>
              ) : null}
              {untouched.length > 0 && (
                <p className="mt-2 text-xs text-dim">
                  {t('terminals.chat.usage.notStarted', { items: untouched.join(', ') })}</p>
              )}
            </div>
          )
        })}
        {unknown && (
          <p className={`text-center text-xs text-dim ${rows.length ? 'py-1' : 'py-4'}`}>
            {t(rows.length ? 'terminals.chat.usage.checkingMore' : 'terminals.chat.usage.checking')}</p>)}
        <p className="mt-0.5 text-xs leading-relaxed text-dim">{t('terminals.chat.usage.footer')}</p>
      </div>
    </>
  )

  return (
    <div ref={box} className="relative shrink-0">
      <button ref={button} type="button" onClick={() => { if (open) close(); else show() }}
        aria-expanded={open} title={open ? undefined : tip}
        onPointerDown={(e) => e.currentTarget.removeAttribute('title')}
        className={`flex shrink-0 items-center gap-1.5 rounded-lg border border-line-strong px-2.5 text-sm text-dim
          transition-colors hover:bg-hover hover:text-text ${open ? 'bg-selected text-text' : ''}
          ${phone ? 'h-9 whitespace-nowrap active:bg-pressed' : 'h-8'}`}>
        <BarChart3 size={14} aria-hidden className="group-data-tiny/bar:hidden" />
        <span className="group-data-narrow/bar:sr-only">{label}</span>
        {primary && !primary.reset_since && <span aria-hidden className="hidden group-data-narrow/bar:inline">{primary.left}%</span>}
      </button>
      {open && phone && (
        <div className="fixed inset-0 z-50 flex flex-col justify-end bg-scrim"
          style={{ bottom: 'var(--kb, 0px)' }} onClick={close}>
          <div role="dialog" aria-label={t('terminals.chat.usage.title')} onClick={(e) => e.stopPropagation()}
            className="chat-in rounded-t-2xl border-t border-line bg-raised p-4 pb-[calc(var(--bottom,0px)+16px)]
              shadow-[var(--shadow-dialog)]">
            <div className="mx-auto mb-2 h-1 w-9 rounded-full bg-line-strong" />
            {body}
          </div>
        </div>
      )}
      {open && !phone && (
        <div role="dialog" aria-label={t('terminals.chat.usage.title')}
          style={place} className="menu-in absolute top-full right-0 z-30 mt-1.5 flex w-[420px] flex-col rounded-2xl
            border border-line bg-raised p-4 shadow-[var(--shadow-menu)]">
          {body}
        </div>
      )}
    </div>
  )
}
