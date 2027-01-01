// Sessions (2026-12-02 owner: "sessions instead of chat"; it was Chats): the phone's Terminals page without a terminal (2026-12-01 owner: "I don't want to have a terminal on the
// phone, the terminal is very hard to use"). Your agent sessions on each connected cluster, each opening as its chat
// (the desktop's Chat view), the open ones as tabs along the top. Other sessions (a shell, VS Code, Ask all) are
// listed below them, to rename or stop, and open in HPC Hub on your computer. New chat starts an agent: pick it, then
// its folder and node. Everything open stays mounted (App.tsx), so a chat keeps reading while you look elsewhere.
import { MessagesSquare, Plus, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'

import { iconOf, STARTABLE } from '@shared/components/agents/startable'
import { shortName } from '@shared/components/clusters/loginCopy'
import { chatAgentOf } from '@shared/components/chat/agents'
import { useListings, useLive, type Live } from '@shared/components/terminals/data'
import { ListNote } from '@shared/components/terminals/ListNote'
import { withKept, withOpened } from '@shared/components/terminals/sessionText'
import { tabKey } from '@shared/components/terminals/tabKey'
import { setNotify } from '@shared/components/terminals/tabNotify'
import { select } from '@shared/components/terminals/tabStore'
import type { Tab } from '@shared/components/terminals/tabs'
import { useTabs } from '@shared/components/terminals/useTabs'
import { rowMark, runMark } from '@shared/components/terminals/workspace/marks'
import { BringBackBanners, SameTag } from '@shared/components/terminals/workspace/Notes'
import { useStore } from '@shared/components/terminals/workspace/store'
import { t } from '@shared/i18n'
import { usePageParams } from '@shared/nav'
import { AGENT_NAMES } from '@shared/types/terminals'
import { useBackLayer } from '../nav'
import { useStart } from '../parts/agents/useStart'
import { Header } from '../parts/Header'
import { NodeWindowHost } from '../parts/NodeSheet'
import { chatAgent } from '../parts/terminal/chatView'
import { TabBar } from '../parts/terminal/TabBar'
import { TerminalPane } from '../parts/terminal/TerminalPane'
import { TerminalRow } from '../parts/terminal/TerminalRow'
import { Button, Dialog, EmptyState, IconBtn, Row, Section, useToast } from '../ui'

export function Terminals({ shown }: { shown: boolean }) {
  const toast = useToast()
  useEffect(() => setNotify(toast), [toast])
  const live = useLive()
  const { listings, refresh } = useListings(live)
  const all = useTabs()
  const tabs = all.tabs.filter((x) => chatAgent(x))  // only chats show on the phone
  const open = tabs.find((x) => x.key === all.current)
  const params = usePageParams()
  const start = useStart()
  const [picking, setPicking] = useState<{ cluster: string; folder: string } | null>(null)

  // go('terminals', { cluster, new: '1', folder? }) from a cluster card or a project: New chat on that cluster. Each
  // go() brings new params, so the same button opens it again after it was closed
  useEffect(() => {
    if (shown && params.new) setPicking({ cluster: params.cluster ?? '', folder: params.folder ?? '' })
  }, [shown, params])

  // Back from a chat shows the list first. One effect later than nav.tsx's own layer, so this one is above it.
  const [backToList, setBackToList] = useState(false)
  useEffect(() => setBackToList(shown && !!open), [shown, open])
  useBackLayer(() => { select(null); refresh() }, backToList)

  const newChat = () => {
    if (!live.length) return toast(t('phone.sessions.connectFirst'))
    setPicking({ cluster: '', folder: '' })
  }

  return (
    <div className="phone-chats flex h-full flex-col">
      <Header title={t('phone.sessions.title')} />
      {open && <TabBar tabs={tabs} current={open.key} onChanged={refresh} />}
      <div className="relative min-h-0 flex-1">
        {tabs.map((x) => <TerminalPane key={x.key} tab={x} shown={shown && x.key === open?.key} />)}
        {!open && (
          <div className="absolute inset-0 flex flex-col overflow-y-auto bg-window pb-6">
            <div className="flex min-h-14 shrink-0 items-center gap-2 pr-3 pl-4">
              <h2 className="flex-1 font-semibold">{t('phone.sessions.agents')}</h2>
              <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={refresh} />
              <Button kind="primary" icon={Plus} onClick={newChat}>{t('phone.sessions.newSession')}</Button>
            </div>
            <BringBackBanners cluster={null} />
            {!live.length && <div className="h-[50vh]"><EmptyState icon={MessagesSquare}
              title={t('phone.sessions.noneTitle')} text={t('phone.sessions.noneText')} />
            </div>}
            {live.map((c) => <ClusterChats key={c.id} cluster={c} listed={listings[c.id]} tabs={tabs}
              onRefresh={refresh} />)}
          </div>
        )}
      </div>
      {picking && <NewChat live={live} cluster={picking.cluster} onClose={() => setPicking(null)}
        onPick={(c, agent) => { setPicking(null); void start.open(c.id, c.name, `agent:${agent}`, picking.folder) }} />}
      {start.sheet}
      <NodeWindowHost />
    </div>
  )
}

function ClusterChats({ cluster, listed, tabs, onRefresh }: {
  cluster: Live; listed?: ReturnType<typeof useListings>['listings'][string]; tabs: Tab[]; onRefresh: () => void
}) {
  const listing = listed?.listing
  const { spaces, runs } = useStore()
  const space = spaces[cluster.id]
  // the tabs the cluster keeps whose session died with its node, or ended, are listed too
  const items = withKept(withOpened(listing?.sessions ?? [], tabs, cluster.id), space?.tabs ?? [])
  const chats = items.filter((s) => chatAgentOf(s.name))
  const others = items.filter((s) => !chatAgentOf(s.name))
  const row = (s: (typeof items)[number], chat: boolean) => {
    const tab = tabs.find((x) => x.key === tabKey(cluster.id, s.name))
    const kept = space?.tabs.find((k) => k.session === s.name)
    const mark = rowMark(!!listing?.sessions.some((x) => x.name === s.name), tab, kept,
      runMark(runs[cluster.id], s.name))
    return <TerminalRow key={s.name} cluster={cluster.id} s={s} nodes={listing?.nodes ?? null} onRefresh={onRefresh}
      chat={chat} open={!!tab} mark={mark} kept={kept} job={kept ? space?.jobs[kept.job] : undefined} />
  }
  return (
    <div className="mb-2">
      <h3 className="flex items-center gap-2 border-b border-line px-4 pt-4 pb-1.5 text-xs font-semibold tracking-wide
        text-dim uppercase">{shortName(cluster)}<SameTag cluster={cluster.id} /></h3>
      {!listing && listed?.error && <ListNote>{listed.error}</ListNote>}
      {!listing && !listed?.error && <ListNote>{t('common.loading')}</ListNote>}
      {listing && !listing.has_tmux && !items.length && <ListNote>{t('phone.sessions.noTmux')}</ListNote>}
      {listing && listing.has_tmux && !chats.length && <ListNote>{t('phone.sessions.noAgents')}</ListNote>}
      {chats.map((s) => row(s, true))}
      {others.length > 0 && <>
        <p className="px-4 pt-4 pb-1.5 text-sm text-dim">{t('phone.sessions.others')}</p>
        {others.map((s) => row(s, false))}
      </>}
    </div>
  )
}

/** New chat: which agent, and on which cluster when more than one is connected. Its own window (folder, node,
 *  chats to continue) comes next, as on the desktop. */
function NewChat({ live, cluster, onPick, onClose }: { live: Live[]; cluster: string
  onPick: (c: Live, agent: string) => void; onClose: () => void }) {
  const where = live.filter((c) => !cluster || c.id === cluster)
  const shown = where.length ? where : live
  return (
    <Dialog title={t('phone.sessions.newSession')} onClose={onClose}>
      {!shown.length && <p className="px-5 pb-4 text-dim">{t('phone.sessions.connectFirstDot')}</p>}
      {shown.map((c) => (
        <Section key={c.id} title={shown.length > 1 || cluster ? shortName(c) : undefined}>
          {STARTABLE.map((a) => <Row key={a} icon={iconOf(a)} label={AGENT_NAMES[a]} opens
            onPress={() => onPick(c, a)} />)}
        </Section>
      ))}
    </Dialog>
  )
}
