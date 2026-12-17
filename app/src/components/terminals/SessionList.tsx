import { Bot, PanelLeftClose, Plus, RefreshCw } from 'lucide-react'

import { t } from '../../i18n'
import { AGENT_NAMES } from '../../types/terminals'
import { iconOf, STARTABLE } from '../agents/startable'
import { Menu, type MenuItem } from '../projects/Menu'
import { IconButton } from '../ui/IconButton'
import { ClusterSessions } from './ClusterSessions'
import type { Listed, Live } from './data'
import { ListNote } from './ListNote'
import { PanelHead } from './PanelHead'
import type { Tab } from './tabs'

export function SessionList({ live, listings, tabs, current, onRefresh, onNew, onAgent, onHide }: {
  live: Live[]; listings: Record<string, Listed>; tabs: Tab[]; current: string | null
  onRefresh: () => void; onNew: () => void; onAgent?: (cluster: string, name: string, key: string) => void; onHide?: () => void
}) {
  const agentGroups: MenuItem[][] = live.map((c) => [...STARTABLE, 'ask' as const].map((a) => ({
    label: live.length > 1 ? `${a === 'ask' ? t('terminals.tools.open.askAll') : AGENT_NAMES[a]} · ${c.name}`
      : (a === 'ask' ? t('terminals.tools.open.askAll') : AGENT_NAMES[a]),
    icon: iconOf(a),
    onClick: () => onAgent?.(c.id, c.name, a === 'ask' ? 'ask' : `agent:${a}`),
  })))
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PanelHead title={t('terminals.sessions.title')}>
        <IconButton icon={RefreshCw} label={t('common.refresh')} size={16} onClick={onRefresh} />
        {onAgent && live.length > 0 && (
          <Menu groups={agentGroups} label={t('terminals.sessions.startAgent')} trigger={<Bot size={16} />}
            className="grid size-9 shrink-0 place-items-center rounded-md text-dim transition-colors duration-90 hover:bg-hover hover:text-text active:bg-pressed" />
        )}
        <IconButton icon={Plus} label={t('terminals.newTerminal.title')} onClick={onNew} />
        {onHide && <IconButton icon={PanelLeftClose} label={t('terminals.sessions.hide')} onClick={onHide} />}
      </PanelHead>
      <div className="min-h-0 flex-1 overflow-auto pb-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {!live.length && <ListNote>{t('terminals.sessions.connect')}</ListNote>}
        {live.map((c) => (
          <ClusterSessions key={c.id} cluster={c} listed={listings[c.id]} tabs={tabs} current={current}
            onRefresh={onRefresh} />
        ))}
      </div>
      <p className="px-4 pb-3 text-sm text-dim">
        {t('terminals.sessions.keepRunning')}
      </p>
    </div>
  )
}
