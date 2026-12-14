// Agent selector pill in the chat header: shows the active agent and lets you start or switch to another agent
// right in the same cluster and folder.
import { Check, ChevronDown } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { AGENT_NAMES } from '../../types/terminals'
import { iconOf, STARTABLE } from '../agents/startable'
import { useClusters } from '../clusters/store'
import type { Tab } from '../terminals/tabs'
import { useTools } from '../tools/useTools'
import { chatAgentOf } from './agents'

export function AgentSwitcher({ tab, cwd }: { tab: Tab; cwd: string }) {
  const { clusters } = useClusters()
  const tools = useTools()
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const current = chatAgentOf(tab.session)
  const cluster = clusters?.find((c) => c.id === tab.cluster)
  const clusterName = cluster?.name ?? tab.cluster

  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', esc)
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc) }
  }, [open])

  if (!current) return null
  const CurrentIcon = iconOf(current.id)

  const pick = (key: string) => {
    setOpen(false)
    void tools.open(tab.cluster, clusterName, key, cwd)
  }

  return (
    <>
      <div ref={box} className="relative shrink-0">
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
          aria-label={t('terminals.chat.view.switchAgent')}
          title={open ? undefined : t('terminals.chat.view.switchAgent')}
          onPointerDown={(e) => e.currentTarget.removeAttribute('title')}
          className={`flex h-7 items-center gap-1.5 rounded-full border border-line-strong bg-pill px-2.5 text-xs font-semibold
            transition-colors hover:bg-hover ${open ? 'bg-selected' : ''}`}>
          <CurrentIcon size={13} className="shrink-0" />
          <span>{current.name}</span>
          <ChevronDown size={12} className={`shrink-0 text-dim transition-transform ${open ? 'rotate-180' : ''}`} />
        </button>
        {open && (
          <div role="menu" aria-label={t('terminals.chat.view.switchAgent')}
            className="menu-in absolute top-full left-0 z-30 mt-1.5 min-w-[200px] rounded-xl bg-raised p-1 shadow-[var(--shadow-menu)]">
            {STARTABLE.map((id) => {
              const Icon = iconOf(id)
              const active = id === current.id
              return (
                <button key={id} type="button" role="menuitem" onClick={() => pick(`agent:${id}`)}
                  className="flex h-9 w-full items-center gap-2.5 rounded-lg px-2.5 text-left text-sm hover:bg-hover">
                  <Icon size={15} className="shrink-0 text-dim" />
                  <span className="flex-1 truncate font-medium">{AGENT_NAMES[id]}</span>
                  {active && <Check size={14} className="shrink-0 text-accent" />}
                </button>
              )
            })}
            <div className="mt-1 border-t border-line pt-1">
              {(() => {
                const AskIcon = iconOf('ask')
                return (
                  <button type="button" role="menuitem" onClick={() => pick('ask')}
                    className="flex h-9 w-full items-center gap-2.5 rounded-lg px-2.5 text-left text-sm hover:bg-hover">
                    <AskIcon size={15} className="shrink-0 text-dim" />
                    <span className="flex-1 truncate">{t('terminals.tools.open.askAll')}</span>
                  </button>
                )
              })()}
            </div>
          </div>
        )}
      </div>
      {tools.dialog}
    </>
  )
}
