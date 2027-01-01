import { Bot, EyeOff, ListChecks, MoreVertical, PanelLeftClose, Plus, RefreshCw, X } from 'lucide-react'
import { useState } from 'react'

import { t, tn } from '../../i18n'
import { AGENT_NAMES } from '../../types/terminals'
import { iconOf, STARTABLE } from '../agents/startable'
import { Menu, type MenuItem } from '../projects/Menu'
import { Button } from '../ui/Button'
import { IconButton } from '../ui/IconButton'
import { useToast } from '../useToast'
import { CloseDialog } from './CloseDialog'
import { ClusterSessions } from './ClusterSessions'
import type { Listed, Live } from './data'
import { ListNote } from './ListNote'
import { NewTerminalMenu } from './NewTerminalMenu'
import { PanelHead } from './PanelHead'
import { closeRows, isOver, rowsOf, type RowData } from './rows'
import { close, type Tab } from './tabs'
import { useStore } from './workspace/store'

export function SessionList({ live, listings, tabs, current, onRefresh, onNew, onAgent, onHide }: {
  live: Live[]; listings: Record<string, Listed>; tabs: Tab[]; current: string | null
  onRefresh: () => void; onNew: (c?: Live) => void; onAgent?: (cluster: string, name: string, key: string) => void; onHide?: () => void
}) {
  const agentGroups: MenuItem[][] = live.map((c) => [...STARTABLE, 'ask' as const].map((a) => ({
    label: live.length > 1 ? `${a === 'ask' ? t('terminals.tools.open.askAll') : AGENT_NAMES[a]} · ${c.name}`
      : (a === 'ask' ? t('terminals.tools.open.askAll') : AGENT_NAMES[a]),
    icon: iconOf(a),
    onClick: () => onAgent?.(c.id, c.name, a === 'ask' ? 'ask' : `agent:${a}`),
  })))
  const toast = useToast()
  const { spaces, runs } = useStore()
  const rows = Object.fromEntries(live.map((c) => [c.id, rowsOf(c.id, listings[c.id]?.listing, tabs, spaces[c.id], runs[c.id])]))
  const all = live.flatMap((c) => rows[c.id])
  const [picked, setPicked] = useState<Set<string> | null>(null)
  const [asking, setAsking] = useState<RowData[] | null>(null)
  const chosen = all.filter((r) => picked?.has(r.key))
  const pick = (keys: string[], on: boolean) => setPicked((had) => {
    const next = new Set(had)
    for (const k of keys) if (on) next.add(k); else next.delete(k)
    return next
  })
  const shut = (some: RowData[]) => {
    setAsking(null)
    setPicked(null)
    void closeRows(some).then(({ closed, errors }) => {
      if (errors.length) toast(t('terminals.many.failed', { error: errors.join(' ') }), { kind: 'error' })
      else toast(tn('terminals.many.closed', closed))
      onRefresh()
    })
  }
  // ended ones close at once: nothing runs in them. With a running one, it asks first
  const ask = (some: RowData[]) => (some.every(isOver) ? shut(some) : setAsking(some))
  const closing = (some: RowData[]): MenuItem[][] => {
    const over = some.filter(isOver)
    return [[
      { label: t('terminals.many.select'), icon: ListChecks, onClick: () => setPicked(new Set()) },
      ...(over.length ? [{ label: t('terminals.many.closeEnded', { n: over.length }), icon: X, onClick: () => shut(over) }] : []),
      { label: t('terminals.many.closeAll'), icon: X, danger: true, onClick: () => ask(some) },
    ]]
  }
  const shownTabs = tabs.filter((x) => x.session && !x.ended)
  const hide = shownTabs.length ? [[{ label: t('terminals.many.hideOpen'), icon: EyeOff,
    onClick: () => shownTabs.forEach((x) => close(x.key)) }]] : []
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PanelHead title={t('terminals.sessions.title')}>
        <IconButton icon={RefreshCw} label={t('common.refresh')} size={16} onClick={onRefresh} />
        {onAgent && live.length > 0 && (
          <Menu groups={agentGroups} label={t('terminals.sessions.startAgent')} trigger={<Bot size={16} />}
            className="grid size-9 shrink-0 place-items-center rounded-md text-dim transition-colors duration-90 hover:bg-hover hover:text-text active:bg-pressed" />
        )}
        {all.length > 0 && !picked && (
          <Menu groups={[...closing(all), ...hide]} label={t('terminals.many.more')} trigger={<MoreVertical size={16} />}
            className="grid size-9 shrink-0 place-items-center rounded-md text-dim transition-colors duration-90 hover:bg-hover hover:text-text active:bg-pressed" />
        )}
        <NewTerminalMenu live={live} onNew={onNew} className="grid size-9 shrink-0 place-items-center rounded-md text-dim transition-colors duration-90 hover:bg-hover hover:text-text active:bg-pressed">
          <Plus size={18} /></NewTerminalMenu>
        {onHide && <IconButton icon={PanelLeftClose} label={t('terminals.sessions.hide')} onClick={onHide} />}
      </PanelHead>
      <div className="min-h-0 flex-1 overflow-auto pb-2">
        {!live.length && <ListNote>{t('terminals.sessions.connect')}</ListNote>}
        {/* a cluster with no sessions isn't listed; one that could not be read is, with why */}
        {live.filter((c) => rows[c.id].length || listings[c.id]?.error || (listings[c.id]?.listing && !listings[c.id].listing!.has_tmux)).map((c) => (
          <ClusterSessions key={c.id} cluster={c} listed={listings[c.id]} rows={rows[c.id]} current={current}
            onRefresh={onRefresh} picked={picked} onPick={pick} menu={closing(rows[c.id])} />
        ))}
        {live.length > 0 && !all.length && live.every((c) => listings[c.id]?.listing?.has_tmux) && <ListNote>{t('terminals.sessions.none')}</ListNote>}
        {live.length > 0 && !all.length && live.some((c) => !listings[c.id]) && <ListNote>{t('common.loading')}</ListNote>}
      </div>
      {picked ? (
        <div className="flex items-center gap-2 border-t border-line px-3 py-2.5">
          <span role="status" className="min-w-0 flex-1 text-sm">{t('terminals.many.selected', { n: chosen.length })}</span>
          <Button onClick={() => setPicked(null)}>{t('terminals.many.cancel')}</Button>
          <Button kind="primary" disabled={!chosen.length} onClick={() => ask(chosen)}>{t('terminals.many.close')}</Button>
        </div>
      ) : <p className="px-4 pb-3 text-sm text-dim">{t('terminals.sessions.keepRunning')}</p>}
      {asking && <CloseDialog rows={asking} onClose={() => setAsking(null)} onAct={shut} />}
    </div>
  )
}
