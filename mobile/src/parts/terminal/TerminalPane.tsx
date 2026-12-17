// One open agent session on the phone, as its chat: the desktop's ChatView in its phone layout, what happened to its
// connection (the desktop's banners, Reconnect included), and the monitoring bar. The phone shows no terminal
// (2026-12-01 owner: "I don't want to have a terminal on the phone, the terminal is very hard to use"): the session's
// xterm stays attached out of sight, so the tab keeps its connection, and only the chat is on screen.
import { X } from 'lucide-react'
import { useEffect } from 'react'

import '@xterm/xterm/css/xterm.css'

import { dismiss } from '@shared/components/terminals/banners'
import { ChatView } from '@shared/components/chat/ChatView'
import { chatState } from '@shared/components/chat/useChat'
import { MonitorBar } from '@shared/components/terminals/MonitorBar'
import { park } from '@shared/components/terminals/park'
import { start, type Tab } from '@shared/components/terminals/tabs'
import { DeadBar } from '@shared/components/terminals/workspace/DeadBar'
import { EndDock } from '@shared/components/terminals/workspace/EndCard'
import { isDead } from '@shared/components/terminals/workspace/marks'
import { useTabFacts } from '@shared/components/terminals/workspace/useMark'
import { t } from '@shared/i18n'
import { useGo } from '@shared/nav'
import { useBackLayer } from '../../nav'
import { Button, IconBtn } from '../../ui'

export function TerminalPane({ tab, shown }: { tab: Tab; shown: boolean }) {
  const go = useGo()

  useEffect(() => {
    // the xterm lives in the page but out of the window (park.ts), so xterm draws nothing
    // at a laptop window's size, so the agent's own screen (which the chat reads) is laid out as it is there
    Object.assign(tab.el.style, { position: 'fixed', top: '0', left: '-10000px', width: '800px', height: '480px',
      pointerEvents: 'none' })
    document.body.append(tab.el)
    park(tab.el, true)
    if (!tab.term.element) tab.term.open(tab.el)
    tab.term.options.fontSize = 12
    start(tab)
    requestAnimationFrame(() => { if (tab.term.element) tab.fit.fit() })
    return () => {
      tab.el.remove()
      park(tab.el, false)
      Object.assign(tab.el.style, { position: '', top: '', left: '', width: '', height: '', pointerEvents: '' })
    }
  }, [tab])

  // its session isn't running (its node gone, ended, or coming back): a card says so, the bar under it too
  const facts = useTabFacts(tab)
  const card = isDead(facts.mark) || facts.mark === 'waiting' || facts.mark === 'starting'
  const cwd = chatState(tab.key).cwd
  const where = <span className="block truncate text-sm text-dim">{[tab.node, cwd].filter(Boolean).join(' · ')}</span>

  return (
    <div className={`absolute inset-0 flex flex-col bg-view ${shown ? '' : 'invisible'}`}>
      {tab.banners.filter((b) => !(card && b.id === tab.lost)).map((b) => (
        <div key={b.id} className="flex min-h-11 shrink-0 items-center gap-2 border-b border-line bg-accent/15 py-1 pr-1
          pl-4">
          <span className="min-w-0 flex-1 text-sm break-words">
            {b.text}
            {b.meta && <span className="ml-1.5 text-dim">· {b.meta}</span>}
          </span>
          {b.button && <Button small kind="primary" className="shrink-0"
            onClick={b.cluster ? () => go('clusters', { cluster: b.cluster! }) : b.action}>{b.button}</Button>}
          <IconBtn icon={X} label={t('phone.sessions.pane.dismiss')} small iconSize={14} onClick={() => dismiss(tab, b.id)} />
        </div>
      ))}
      <div className="relative min-h-0 flex-1">
        <ChatView tab={tab} shown={shown} phone useBack={useBackLayer} toggle={null} title={where}
          over={isDead(facts.mark)} onTerminal={() => {}} />
        {card && <EndDock tab={tab} facts={facts} />}
      </div>
      {tab.session && tab.cluster && <div className="phone-monitor">
        {card ? <DeadBar facts={facts} />
          : <MonitorBar cluster={tab.cluster} session={tab.session} node={tab.node} shown={shown} />}</div>}
    </div>
  )
}
