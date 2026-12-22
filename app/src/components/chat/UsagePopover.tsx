// "Usage left" popover in the chat header: remaining weekly / 5-hour limits for Claude, Codex, Antigravity and Cursor,
// read from each CLI's own local records on the cluster without spending any API quota. Opening the chat reads those
// records only; a click on Usage (or Refresh) asks Claude Code's own /usage now, in a separate process on the cluster.
import { BarChart3, RefreshCw, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { agoText, buttonWindow, whenText } from './usageTimes'

export type UsageWindow = { label: string; left: number; resets_at: number; reset_since: boolean }
export type AgentUsage = {
  id: string
  name: string
  plan: string
  as_of: number
  windows: UsageWindow[]
  untouched: string[]
}
export type UsageReport = { agents: AgentUsage[] }

function barTone(left: number, resetSince: boolean): { text: string; bar: string } {
  if (resetSince) return { text: 'text-dim', bar: 'bg-ok-dot' }
  if (left <= 15) return { text: 'text-bad', bar: 'bg-bad-fill' }
  if (left <= 30) return { text: 'text-warn-dot', bar: 'bg-amber-500' }
  return { text: 'text-ok-dot', bar: 'bg-ok-dot' }
}

export function UsagePopover({ cluster, agentId, agentName, phone }:
  { cluster: string; agentId: string; agentName: string; phone?: boolean }) {
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [data, setData] = useState<UsageReport | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const latest = useRef(0)

  // fresh: Claude's numbers from Claude Code's /usage now, not its cached copy (a click; opening the chat reads only)
  const refresh = useCallback((fresh: boolean) => {
    if (!cluster) return
    const ask = ++latest.current  // a slower earlier answer never replaces a newer one
    setLoading(true)
    call<UsageReport>('chat.agent_usage', { cluster, fresh })
      .then((r) => { if (ask === latest.current) setData(r) })
      .catch(() => { if (ask === latest.current) setData((d) => d ?? { agents: [] }) })  // quiet: optional summary
      .finally(() => { if (ask === latest.current) setLoading(false) })
  }, [cluster])

  useEffect(() => { setData(null); refresh(false) }, [refresh])

  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', esc)
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc) }
  }, [open])

  if (!cluster) return null
  const mine = data?.agents.find((a) => a.id === agentId)
  const primary = buttonWindow(mine?.windows)
  const label = primary && !primary.reset_since
    ? t('terminals.chat.usage.buttonLeft', { name: agentName, pct: primary.left })
    : t('terminals.chat.usage.button')

  const body = (
    <>
      <div className="mb-3 flex items-center gap-2">
        <h3 className="flex-1 text-base font-semibold">{t('terminals.chat.usage.title')}</h3>
        <button type="button" onClick={() => refresh(true)} disabled={loading}
          aria-label={t('terminals.chat.usage.refresh')} title={t('terminals.chat.usage.refresh')}
          className="grid size-7 place-items-center rounded-md text-dim hover:bg-hover hover:text-text disabled:opacity-50">
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
        </button>
        <button type="button" onClick={() => setOpen(false)} aria-label={t('common.close')}
          className="grid size-7 place-items-center rounded-md text-dim hover:bg-hover hover:text-text">
          <X size={15} />
        </button>
      </div>
      <div className="flex max-h-[65vh] flex-col gap-2.5 overflow-y-auto">
        {loading && !data ? (
          <p className="py-4 text-center text-sm text-dim">{t('terminals.chat.usage.checking')}</p>
        ) : !data?.agents.length ? (
          <p className="py-4 text-center text-sm text-dim">{t('terminals.chat.usage.noneFound')}</p>
        ) : data.agents.map((a) => {
          const active = a.id === agentId
          const meta = [a.plan, a.as_of ? t('terminals.chat.usage.asOf', { when: agoText(a.as_of) }) : '']
            .filter(Boolean).join(' · ')
          return (
            <div key={a.id} className={`rounded-xl border px-3.5 py-2.5 ${active
              ? 'border-accent/45 bg-card' : 'border-line bg-card'}`}>
              <div className="flex items-baseline gap-2">
                <b className="font-semibold">{a.name}</b>
                <span className="flex-1" />
                {meta && <span className="text-xs text-dim">{meta}</span>}
              </div>
              {a.windows.length > 0 ? (
                <div className="mt-2 flex flex-col gap-2.5">
                  {a.windows.map((w, i) => {
                    const tone = barTone(w.left, w.reset_since)
                    const pct = w.reset_since ? 100 : w.left
                    const right = w.resets_at
                      ? t(w.reset_since ? 'terminals.chat.usage.newWindow' : 'terminals.chat.usage.resets',
                        { when: whenText(w.resets_at) })
                      : ''
                    return (
                      <div key={`${w.label}-${i}`} className="flex flex-col gap-1">
                        <div className="flex items-baseline gap-2 text-xs">
                          <span className="font-medium text-text">{w.label}</span>
                          <span className={`font-semibold ${tone.text}`}>
                            {w.reset_since ? t('terminals.chat.usage.resetSince')
                              : t('terminals.chat.usage.pctLeft', { pct: w.left })}</span>
                          <span className="flex-1" />
                          {right && <span className="text-dim">{right}</span>}
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-inset">
                          <div className={`h-full rounded-full transition-all duration-300 ${tone.bar}`}
                            style={{ width: `${pct}%` }} />
                        </div>
                      </div>
                    )
                  })}
                </div>
              ) : a.untouched.length === 0 ? (
                <p className="mt-1.5 text-xs text-dim">
                  {a.id === 'cursor' ? t('terminals.chat.usage.noLocal', { name: a.name })
                    : t('terminals.chat.usage.noRecord')}</p>
              ) : null}
              {a.untouched.length > 0 && (
                <p className="mt-2 text-xs text-dim">
                  {t('terminals.chat.usage.notStarted', { items: a.untouched.join(', ') })}</p>
              )}
            </div>
          )
        })}
      </div>
      <p className="mt-3 text-xs leading-relaxed text-dim">{t('terminals.chat.usage.footer')}</p>
    </>
  )

  return (
    <div ref={box} className="relative shrink-0">
      <button type="button" onClick={() => { if (!open) refresh(true); setOpen(!open) }}
        aria-expanded={open} title={open ? undefined : t('terminals.chat.usage.tip')}
        onPointerDown={(e) => e.currentTarget.removeAttribute('title')}
        className={`flex shrink-0 items-center gap-1.5 rounded-lg border border-line-strong px-2.5 text-sm text-dim
          transition-colors hover:bg-hover hover:text-text ${open ? 'bg-selected text-text' : ''}
          ${phone ? 'h-9 whitespace-nowrap active:bg-pressed' : 'h-8'}`}>
        <BarChart3 size={14} aria-hidden />
        <span className="group-data-narrow/bar:sr-only">{label}</span>
        {primary && !primary.reset_since && <span aria-hidden className="hidden group-data-narrow/bar:inline">{primary.left}%</span>}
      </button>
      {open && phone && (
        <div className="fixed inset-0 z-50 flex flex-col justify-end bg-scrim"
          style={{ bottom: 'var(--kb, 0px)' }} onClick={() => setOpen(false)}>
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
          className="menu-in absolute top-full right-0 z-30 mt-1.5 w-[380px] max-w-[92vw] rounded-2xl border border-line
            bg-raised p-4 shadow-[var(--shadow-menu)]">
          {body}
        </div>
      )}
    </div>
  )
}
