import { MessageSquare, SquareTerminal, X } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import '@xterm/xterm/css/xterm.css'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { ChatTitle } from '../chat/ChatTitle'
import { ChatView } from '../chat/ChatView'
import { FileView } from '../chat/FileView'
import { openSpot } from '../chat/openSpot'
import { chatAgentOf } from '../chat/agents'
import { lastView, rememberView } from '../chat/tabs'
import { agentOver } from '../chat/ending'
import { toTerminal } from '../chat/looked'
import { chatState } from '../chat/useChat'
import { setActiveCluster } from '../clusters/active'
import { parent } from '../files/format'
import { Button } from '../ui/Button'
import { IconButton } from '../ui/IconButton'
import { useToast } from '../useToast'
import { dismiss } from './banners'
import { HistoryFrame } from './history/HistoryFrame'
import { MenuItem } from './MenuItem'
import { MonitorBar } from './MonitorBar'
import { park } from './park'
import { onPathClick } from './pathClick'
import { Popover } from './Popover'
import { start, type Tab } from './tabs'
import { DeadBar } from './workspace/DeadBar'
import { EndDock } from './workspace/EndCard'
import { isDead } from './workspace/marks'
import { useTabFacts } from './workspace/useMark'
import { copy, paste, rightClickPastes } from './xterm'

/** One tab's terminal. A Claude or ChatGPT tab can show as a chat too (Chat | Terminal); plain: only ever the
 * terminal (the Code page's panel, 2026-11-22 owner: "the terminal should be just terminal, not terminal and
 * chat"). */
export function TerminalView({ tab, shown, rail = false, plain = false }: { tab: Tab; shown: boolean; rail?: boolean
  plain?: boolean }) {
  const host = useRef<HTMLDivElement>(null)
  const toast = useToast()
  const go = useGo()
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null)
  if (menu && !shown) setMenu(null)  // another tab came to the front: its menu would stand over that one
  const agent = !plain && tab.cluster !== '' ? chatAgentOf(tab.session) : null  // Claude's, ChatGPT's (chat/agents.ts)
  const chats = !!agent
  const [view, setViewState] = useState<'chat' | 'terminal'>(() => chats ? lastView() : 'terminal')
  const setView = (v: 'chat' | 'terminal') => {
    if (v === 'terminal') toTerminal(tab.key)
    rememberView(v)
    setViewState(v)
    if (v === 'terminal') requestAnimationFrame(() => { tab.fit.fit(); tab.term.focus() })
  }
  const chat = chats && view === 'chat'
  const [slot, setSlot] = useState<HTMLElement | null>(null)  // in the tab's one top bar: the terminal's own jumps
  // its session isn't running (its node gone, ended, or coming back): a card says so, the bar under it too
  const facts = useTabFacts(tab)
  const dead = isDead(facts.mark)
  useEffect(() => { if (chats && dead) agentOver(tab, true) }, [chats, dead, tab, tab.key])  // the chat shown or not
  const card = dead || facts.mark === 'waiting' || facts.mark === 'starting'

  useEffect(() => {
    const box = host.current!
    box.append(tab.el)  // the same xterm comes back when you return to the page
    if (!tab.term.element) tab.term.open(tab.el)
    start(tab)
    const fit = () => {
      if (box.offsetWidth > 0 && box.offsetHeight > 0 && tab.term.element) tab.fit.fit()
    }
    const watch = new ResizeObserver(() => requestAnimationFrame(fit))
    watch.observe(box)
    // Right click is our Copy and Paste menu: don't let tmux open its own
    const right = (e: MouseEvent) => { if (e.button === 2) e.stopPropagation() }
    box.addEventListener('mousedown', right, true)
    box.addEventListener('mouseup', right, true)
    return () => {
      watch.disconnect()
      box.removeEventListener('mousedown', right, true)
      box.removeEventListener('mouseup', right, true)
      tab.el.remove()
    }
  }, [tab])

  // a file's path in it, clicked (makeTab.ts): the file shows over it, a folder opens in Code, as a chat's paths do
  const [viewing, setViewing] = useState<string | null>(null)
  useEffect(() => onPathClick(tab.key, (path) => { void openSpot(tab.cluster, '', { path }, go, toast, setViewing) }),
    [tab, go, toast])
  const closeView = () => { setViewing(null); tab.term.focus() }

  useEffect(() => { if (shown && !chat) tab.term.focus() }, [shown, tab, chat])
  // not on screen: out of the window, so xterm doesn't draw its output (park.ts); before paint, so it shows at once
  useLayoutEffect(() => park(tab.el, !shown || chat), [shown, tab, chat])

  const toggle = chats && (
    <div role="group" aria-label={t('terminals.view.view')} className="flex shrink-0 rounded-lg border border-line-strong p-0.5">
      {(['chat', 'terminal'] as const).map((v) => (
        <button key={v} aria-pressed={view === v} onClick={() => setView(v)} title={v === 'chat' ? t('terminals.view.chat') : t('terminals.view.terminal')}
          className={`h-7 rounded-md px-3 text-sm group-data-tiny/bar:px-2 ${view === v ? 'bg-selected font-semibold' : 'text-dim hover:bg-hover'}`}>
          {v === 'chat' ? <MessageSquare size={15} aria-hidden className="hidden group-data-tiny/bar:block" />
            : <SquareTerminal size={15} aria-hidden className="hidden group-data-tiny/bar:block" />}
          <span className="group-data-tiny/bar:sr-only">{v === 'chat' ? t('terminals.view.chat') : t('terminals.view.terminal')}</span></button>
      ))}
    </div>
  )
  const title = agent && <ChatTitle tab={tab} name={agent.name} cwd={chatState(tab.key).cwd} />

  const terminal = <div ref={host} className="min-h-0 flex-1 bg-view py-1 pl-2"
    onContextMenu={(e) => {
      e.preventDefault()
      if (rightClickPastes(e)) { paste(tab, toast); tab.term.focus() } else setMenu({ x: e.clientX, y: e.clientY })
    }} />

  return (
    <div className={`absolute inset-0 flex flex-col ${shown ? '' : 'invisible'}`}>
      {tab.banners.filter((b) => !(card && b.id === tab.lost)).map((b) => (
        <div key={b.id} className="flex min-h-11 shrink-0 items-center gap-3 border-b border-line bg-accent/15 py-1 pr-2 pl-4">
          <span className="min-w-0 flex-1 text-center text-sm">
            {b.text}
            {b.meta && <span className="ml-2 text-dim">· {b.meta}</span>}
          </span>
          {b.button && <Button kind="suggested" onClick={b.cluster
            ? () => { setActiveCluster(b.cluster!); go('clusters') } : b.action}>{b.button}</Button>}
          <IconButton icon={X} label={t('terminals.view.dismiss')} size={14} onClick={() => dismiss(tab, b.id)} />
        </div>
      ))}
      <div className="relative flex min-h-0 flex-1 flex-col">
        {/* one top bar for both views: the chat's. Over the terminal, only the bar of it shows */}
        {chats && <ChatView tab={tab} shown={shown && chat} terminal={!chat} barShown={shown} slot={setSlot} title={title} toggle={toggle}
          over={isDead(facts.mark)} onTerminal={() => setView('terminal')} />}
        {rail ? <HistoryFrame tab={tab} shown={shown} slot={chats ? slot : undefined}>{terminal}</HistoryFrame> : terminal}
        {card && <EndDock tab={tab} facts={facts} />}
      </div>
      {tab.session && tab.cluster && (card ? <DeadBar facts={facts} />
        : <MonitorBar cluster={tab.cluster} session={tab.session} node={tab.node} shown={shown} />)}
      {viewing && shown && <FileView cluster={tab.cluster} path={viewing} onClose={closeView}
        onCode={() => { setViewing(null); go('code', { cluster: tab.cluster, path: viewing }) }}
        onFolder={() => { setViewing(null); go('files', { cluster: tab.cluster, path: parent(viewing) }) }} />}
      {menu && shown && (
        <Popover key={`${menu.x},${menu.y}`} x={menu.x} y={menu.y} onClose={() => setMenu(null)}>
          <MenuItem onClick={() => { setMenu(null); copy(tab, toast) }}>{t('common.copy')}</MenuItem>
          <MenuItem onClick={() => { setMenu(null); paste(tab, toast); tab.term.focus() }}>{t('terminals.view.paste')}</MenuItem>
          <MenuItem onClick={() => { setMenu(null); tab.term.selectAll() }}>{t('terminals.view.selectAll')}</MenuItem>
        </Popover>
      )}
    </div>
  )
}
