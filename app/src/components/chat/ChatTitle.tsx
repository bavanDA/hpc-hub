// The chat's name at the top of a Claude or ChatGPT tab, with its node, the time the node has left, and the folder.
// Switching chats is the tab bar's job. The folder opens in Code (2026-12-08 owner: it should be clickable).
import { Clock } from 'lucide-react'

import { t } from '../../i18n'
import { useGo } from '../../nav'

import { useTimeLeft } from '../app/watch'
import { useClusters } from '../clusters/store'
import type { Tab } from '../terminals/tabs'
import { nodeLeft } from './nodeLeft'
import { useSessionPath } from './sessionPath'

const TONE = { '': 'text-dim', warn: 'text-warn-dot', bad: 'text-bad' }

export function ChatTitle({ tab, cwd, name = 'Claude' }: { tab: Tab; cwd: string; name?: string }) {
  const session = useClusters().sessions[tab.cluster]
  const seconds = useTimeLeft(tab.cluster, session?.job ?? '')
  const left = nodeLeft(tab.node, session, seconds)
  const go = useGo()
  const folder = useSessionPath(tab, cwd)  // its session's folder until the chat says its own
  return (
    // with less room the folder goes first, then the node, then the name: the time left is what you look for here
    <div className="@container min-w-0 flex-1">
    <div className="flex h-8 min-w-0 items-center gap-2 overflow-hidden px-2">
      <span className="size-2.5 shrink-0 rounded-full @max-[8.5rem]:hidden" style={{ background: tab.color || 'var(--color-orange)' }} />
      <b className="min-w-0 truncate font-semibold @max-[13rem]:hidden">{tab.title.startsWith(`${name} · `) ? tab.title.slice(name.length + 3) : tab.title}</b>
      {tab.node && <span className="shrink-0 text-sm text-dim @max-[18rem]:hidden">{tab.node}</span>}
      {left && <span title={left.tip} className={`flex shrink-0 items-center gap-1 text-sm whitespace-nowrap tabular-nums @max-[7rem]:hidden ${TONE[left.tone]}`}>
        <Clock size={13} aria-hidden />{left.text}</span>}
      {folder && <button type="button" onClick={() => go('code', { cluster: tab.cluster, folder })}
        title={t('code.markdown.openInCode', { path: folder })}
        className="min-w-0 flex-1 truncate text-left text-sm text-dim underline-offset-2 hover:text-text hover:underline @max-[26rem]:hidden">{folder}</button>}
    </div>
    </div>
  )
}
