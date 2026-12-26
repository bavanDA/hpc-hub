// Agents › Running: every agent session on your connected clusters (Claude, ChatGPT, Antigravity, Cursor, Ask all),
// each with its agent's logo. Tap one to open its chat; one with no chat (Ask all) opens on the computer. The three
// dots rename or stop it.
import { Bot, Copy, ExternalLink, MoreVertical, Pencil, RefreshCw, Square } from 'lucide-react'
import { useState } from 'react'

import { iconOf } from '@shared/components/agents/startable'
import { chatAgentOf } from '@shared/components/chat/agents'
import { openLink } from '@shared/components/app/openLink'
import { shortName } from '@shared/components/clusters/loginCopy'
import { useListings, useLive } from '@shared/components/terminals/data'
import { RenameDialog } from '@shared/components/terminals/RenameDialog'
import type { Renamed, Stopped } from '@shared/components/terminals/SessionMenu'
import { tabKey } from '@shared/components/terminals/tabKey'
import { close, openSession, update } from '@shared/components/terminals/tabs'
import { getTab } from '@shared/components/terminals/tabStore'
import { copyText } from '@shared/components/terminals/xterm'
import { Spinner } from '@shared/components/ui/Spinner'
import { t } from '@shared/i18n'
import { useGo } from '@shared/nav'
import { call } from '@shared/rpc'
import { AGENT_NAMES, type TmuxSession } from '@shared/types/terminals'
import { BackLayer, ConfirmDialog, EmptyState, IconBtn, ItemRow, List, Menu, PageBar, useToast } from '../../ui'
import { StartMenu } from './StartMenu'

/** "Claude · thesis" -> "thesis": the agent's name is on the line below. */
function title(s: TmuxSession): string {
  const text = s.title || s.name
  const agent = `${AGENT_NAMES[s.agent]} · `
  return text.startsWith(agent) ? text.slice(agent.length) : text
}

export function Running({ onStart }: { onStart: (cluster: string, name: string, key: string) => void }) {
  const toast = useToast()
  const live = useLive()
  const { listings, refresh } = useListings(live)
  const go = useGo()
  const rows: { cluster: string; name: string; s: TmuxSession }[] = []
  for (const c of live) {
    for (const s of listings[c.id]?.listing?.sessions ?? []) {
      if (s.agent && s.agent !== 'term' && AGENT_NAMES[s.agent]) rows.push({ cluster: c.id, name: shortName(c), s })
    }
  }
  const loading = live.some((c) => !listings[c.id])

  return (
    <>
      <PageBar>
        <span className="min-w-0 flex-1 text-dim">{live.length ? '' : t('phone.agents.running.connectFirst')}</span>
        {loading && <Spinner />}
        <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={refresh} />
        <StartMenu onStart={onStart} />
      </PageBar>
      <div className="min-h-0 flex-1 overflow-y-auto pb-6">
        {!rows.length && !loading && <div className="h-[50vh]"><EmptyState icon={Bot}
          title={t('phone.agents.running.noneTitle')} text={t('phone.agents.running.noneText')} /></div>}
        {rows.length > 0 && <List>
          {rows.map(({ cluster, name, s }) => (
            <ItemRow key={`${cluster}/${s.name}`} icon={iconOf(s.agent)} label={title(s)}
              onPress={() => { if (!chatAgentOf(s.name)) return toast(t('phone.agents.running.onComputer'))
                openSession(cluster, s); go('terminals') }}
              sub={[AGENT_NAMES[s.agent], name, s.node, s.attached ? t('phone.sessions.row.openElsewhere') : '']
                .filter(Boolean).join(' · ')}
              trailing={<SessionMenu cluster={cluster} s={s} onChanged={refresh} />} />
          ))}
        </List>}
      </div>
    </>
  )
}

/** The three dots of a session: the desktop's menu, and an agent's remote control or ChatGPT's pairing code. */
function SessionMenu({ cluster, s, onChanged }: { cluster: string; s: TmuxSession; onChanged: () => void }) {
  const toast = useToast()
  const [dialog, setDialog] = useState<'rename' | 'stop' | null>(null)
  const target = { cluster, name: s.name, kind: s.kind, node: s.node, title: s.title || s.name }
  const key = tabKey(cluster, s.name)
  const run = (method: string, extra: Record<string, unknown>, after: (got: unknown) => void = () => {}) => {
    call(method, { cluster, session: s.name, node: s.node, ...extra })
      .then(after)
      .catch((e: Error) => toast(t('phone.sessions.menu.failed', { error: e.message })))
      .finally(onChanged)
  }
  const remote = s.remote ?? ''
  const pair = remote.startsWith('code:') ? remote.slice(5) : ''
  const others = pair
    ? [{ label: t('phone.sessions.menu.copyPairing'), icon: Copy, onClick: () => copyText(pair).then((ok) =>
        toast(ok ? t('phone.sessions.menu.pairingCopied', { code: pair }) : t('common.couldNotCopy'))) }]
    : remote.startsWith('http')
      ? [{ label: t('phone.sessions.menu.openClaude'), icon: ExternalLink, onClick: () => { openLink(remote)
          .catch((err) => toast(t('phone.sessions.menu.couldNotOpen', { error: String(err) }))) } }]
      : []
  return (
    <>
      <Menu label={t('phone.sessions.menu.more')} trigger={<MoreVertical size={18} />}
        className="grid size-9 place-items-center rounded-md text-dim active:bg-pressed" groups={[others, [
          { label: t('common.rename'), icon: Pencil, onClick: () => setDialog('rename') },
          { label: t('phone.sessions.menu.stopSession'), icon: Square, danger: true, onClick: () => setDialog('stop') },
        ]]} />
      {dialog === 'rename' && (
        <BackLayer onBack={() => setDialog(null)}>
          <RenameDialog target={target} onClose={() => setDialog(null)}
            onRename={(label, chat) => run('terminals.rename', { label, kind: s.kind, chat }, (got) => {
          update(key, { title: label })
          const { note } = got as Renamed
          if (note) toast(note, { stay: true })
        })} />
        </BackLayer>
      )}
      {dialog === 'stop' && (
        <ConfirmDialog title={t('phone.sessions.menu.stopTitle', { title: target.title })} danger
          keep={t('phone.sessions.menu.keepRunning')} confirm={t('phone.sessions.menu.stopSession')}
          text={t('phone.sessions.menu.stopsText')} onClose={() => setDialog(null)}
          onConfirm={() => {
            if (getTab(key)) close(key)
            run('terminals.stop', { kind: s.kind }, (got) => {
              const note = (got as Stopped)?.note
              if (note) toast(note)
            })
          }} />
      )}
    </>
  )
}
