// One cluster on the phone: the desktop's card (components/ClusterCard.tsx), the status under the name so gear and
// ⋮ fit on one line. Once connected: the node and the actions. Sign in in ⋮ opens the Sign-in window.
import { Bot, ChevronDown, Code, Cpu, Folder, MoreVertical, Plug, Power, ScanQrCode, Server, Settings, Smartphone,
  MessagesSquare, Unplug, type LucideIcon } from 'lucide-react'
import { useEffect, useState } from 'react'

import { agentIcon } from '@shared/components/agents/AgentIcon'
import { PairPhoneDialog } from '@shared/components/app/PairPhoneDialog'
import { leftText, useTimeLeft } from '@shared/components/app/watch'
import { ClusterAction } from '@shared/components/ClusterAction'
import { shortName } from '@shared/components/clusters/loginCopy'
import { LogView } from '@shared/components/clusters/LogView'
import { ReportLink } from '@shared/components/report/ReportLink'
import { sayStopFailed } from '@shared/components/stopFailed'
import { ClusterBringNote } from '@shared/components/terminals/workspace/Notes'
import { IconTile } from '@shared/components/ui/IconTile'
import { Spinner } from '@shared/components/ui/Spinner'
import { t, tx } from '@shared/i18n'
import { useGo } from '@shared/nav'
import { call } from '@shared/rpc'
import { BUSY, DUO, stateLabel, WAITING, type Cluster, type Session } from '@shared/types/clusters'
import { BackLayer, Button, ConfirmDialog, IconBtn, Menu, StatusDot, useToast, type MenuItem, type Tone } from '../ui'
import { SettingsWindow } from './clusters/SettingsWindow'
import { NodeSheet } from './NodeSheet'

type Open = '' | 'settings' | 'login' | 'compute' | 'request' | 'phone' | 'release' | 'disconnect'

const AGENTS: [string, string, LucideIcon][] = [['claude', 'Claude', agentIcon('claude')],
  ['codex', 'ChatGPT', agentIcon('codex')], ['agy', 'Antigravity', agentIcon('agy')],
  ['cursor', 'Cursor', agentIcon('cursor')]]  // each opens as a chat; Ask all needs a terminal, so it is the computer's

function status(s: Session, vpnOnly: boolean): [string, Tone] {
  if (s.state === 'Connected') {
    return [t(vpnOnly ? 'phone.clusters.card.status.vpnOnly' : 'phone.clusters.card.status.connected'), 'connected']
  }
  if (s.state === 'Error') return [t('phone.clusters.card.status.didntConnect'), 'error']
  if (s.state === 'Disconnected') return [t('phone.clusters.card.status.notConnected'), 'off']
  return [s.state === DUO ? t('phone.clusters.card.status.approveDuo')
    : s.state === WAITING ? t('phone.clusters.card.status.gettingNode') : stateLabel(s.state), 'busy']
}

/** primary: this card's Connect is the screen's main button (one per screen); the others are plain. */
export function ClusterCard({ cluster: c, session: s, log, primary = false }:
  { cluster: Cluster; session: Session; log: string[]; primary?: boolean }) {
  const toast = useToast()
  const go = useGo()
  const [open, setOpen] = useState<Open>('')
  const [hint, setHint] = useState('')
  const [stopping, setStopping] = useState(false)
  const busy = BUSY.includes(s.state)
  useEffect(() => { if (!busy) setStopping(false) }, [busy])
  const idle = s.state === 'Disconnected' || s.state === 'Error'
  const connected = s.connected ?? s.state === 'Connected'
  const vpnOnly = s.state === 'Connected' && !connected
  const left = useTimeLeft(c.id, s.job ?? '')
  const short = shortName(c)
  const [word, tone] = status(s, vpnOnly)
  const close = () => setOpen('')
  const [asked, setAsked] = useState(false)  // the node window opened once for this pick
  useEffect(() => {
    if (s.pick_node && !asked) { setAsked(true); setOpen('request') }
    if (!s.pick_node && asked) setAsked(false)
  }, [s.pick_node, asked])

  // Release node whose cancel failed: said with Try again, and the node stays on the card
  const run = (method: string): Promise<unknown> =>
    call(method, { cluster: c.id }).catch((e) => sayStopFailed(toast, e, () => run(method)))
  // Stop waiting answers once the request has ended; its Try again cancels the job it couldn't
  const stopWaiting = (params: Record<string, unknown> = {}): Promise<unknown> =>
    call('clusters.stop_waiting', { cluster: c.id, ...params })
      .catch((e) => sayStopFailed(toast, e, (job) => stopWaiting({ job })))

  async function connect(vpn = false) {
    try {
      await call('clusters.connect', { cluster: c.id, vpn_only: vpn, switch: true })
    } catch (e) {
      const msg = (e as Error).message
      if (/username|settings/i.test(msg)) { setHint(msg); setOpen('login') } else toast(msg)
    }
  }

  const a = s.node ? s : null
  // Release node sits with Disconnect, both red (2026-12-01, the owner); the node's size is in the card's settings
  const more: MenuItem[][] = [
    [{ label: t('phone.clusters.card.signIn'), icon: ScanQrCode, onClick: () => { setHint(''); setOpen('login') } }],
    [{ label: t('phone.clusters.card.connectPhone'), icon: Smartphone, onClick: () => setOpen('phone') }],
    [...(idle && c.vpn.enabled
      ? [{ label: t('phone.clusters.card.connectVpnOnly'), icon: Plug, onClick: () => connect(true) }] : []),
      ...(connected && a ? [{ label: t(a.owned ? 'phone.clusters.card.releaseNode' : 'phone.clusters.card.stopUsingNode'),
        icon: Power, danger: true,
        onClick: () => (a.owned ? setOpen('release') : run('clusters.release_node')) }] : []),
      ...(s.state === 'Connected' ? [{ label: t('phone.clusters.card.disconnect'), icon: Unplug, danger: true,
        onClick: () => (a?.owned ? setOpen('disconnect') : run('clusters.disconnect')) }] : [])],
  ]
  const agents: MenuItem[][] = [AGENTS.map(([start, label, icon]) => ({ label, icon,
    onClick: () => go('agents', { cluster: c.id, start }) }))]
  const stop = t(s.state === 'Disconnecting' ? 'phone.clusters.card.disconnecting'
    : stopping ? 'phone.clusters.card.stopping'
    : s.state === WAITING ? 'phone.clusters.card.stopWaiting' : 'phone.clusters.card.stopSigningIn')

  return (
    <section aria-label={c.name} className="relative bg-card">
      <div className="flex items-center gap-2 pt-3 pr-2 pl-4">
        <span className="mr-1"><IconTile icon={Server} /></span>
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-lg leading-[22px] font-semibold">{c.name}</h2>
          <span className={`inline-flex items-center gap-1.5 text-sm font-semibold whitespace-nowrap
            ${tone === 'error' ? 'text-bad' : tone === 'off' ? 'text-dim' : ''}`}><StatusDot tone={tone} />{word}</span>
        </div>
        <IconBtn icon={Settings} label={t('phone.clusters.settingsOf', { name: short })}
          onClick={() => { setHint(''); setOpen('settings') }} />
        <Menu groups={more} label={t('phone.clusters.card.moreFor', { name: short })} trigger={<MoreVertical size={20} />}
          className="grid size-10 shrink-0 place-items-center rounded-md text-dim active:bg-pressed" />
      </div>

      <div className="flex flex-col gap-3 px-4 pt-3 pb-3.5">
        {(busy || (s.detail && !vpnOnly && !connected)) && (
          <div className={`flex items-center gap-2 break-words ${s.state === 'Error' ? 'text-bad' : ''}`}>
            {busy && <Spinner />}
            <span className={`min-w-0 ${s.state === DUO ? 'font-semibold' : ''}`}>{s.detail}</span>
            {s.state === 'Error' && s.detail && <ReportLink className="ml-auto py-1" error={`${c.name}: ${s.detail}`}
              cluster={c.id} />}
          </div>
        )}
        {s.state === WAITING && <p className="-mt-1 text-sm text-dim">
          {t('phone.clusters.card.waiting')}</p>}

        {connected && <>
          {s.state !== WAITING && <div className="flex items-center gap-2.5">
            <Cpu size={16} className="shrink-0 text-dim" />
            {a
              ? <span className="min-w-0 select-text">{tx('phone.clusters.card.onNode', { node: <b>{a.node}</b> })}{' '}
                <span className="text-dim">· {t(a.owned ? 'phone.clusters.card.job' : 'phone.clusters.card.jobElsewhere',
                  { job: a.job ?? '' })}{left !== null && ` · ${leftText(left)}`}</span></span>
              : <><span className="text-dim">{t('phone.clusters.card.noNode')}</span>
                  <button type="button" onClick={() => setOpen('request')} disabled={busy}
                    className="-my-3 min-h-11 px-1 font-semibold disabled:opacity-50">{t('phone.clusters.card.getOne')}</button></>}
          </div>}
          <ClusterBringNote cluster={c.id} node={a?.node ?? ''} />
          <div className="mx-auto grid w-full max-w-[320px] grid-cols-2 gap-2 [&>button]:w-full [&>button]:justify-center">
            <ClusterAction icon={MessagesSquare} label={t('phone.clusters.card.newChat')}
              onClick={() => go('terminals', { cluster: c.id, new: '1' })} />
            <ClusterAction icon={Code} label="VS Code" onClick={() => go('agents', { cluster: c.id, start: 'vscode' })} />
            <ClusterAction icon={Folder} label={t('phone.clusters.card.files')} onClick={() => go('files', { cluster: c.id })} />
            <Menu groups={agents} label={t('phone.clusters.card.agentsOn', { name: short })}
              trigger={<><Bot size={16} className="text-dim" />{t('phone.clusters.card.agents')}
              <ChevronDown size={16} className="text-dim" /></>}
              className="flex h-10 w-full items-center justify-center gap-2 rounded-lg bg-pill px-3.5 font-semibold active:bg-selected" />
          </div>
        </>}

        {(idle || busy || vpnOnly) && (
          <div className="flex items-center justify-end gap-2">
            {busy
              ? <Button disabled={stopping || s.state === 'Disconnecting'}
                  onClick={() => { setStopping(true); void (s.state === WAITING ? stopWaiting() : run('clusters.cancel')) }}>
                  {stopping && <Spinner />}{stop}</Button>
              : vpnOnly
                ? <>
                    <Button onClick={() => run('clusters.disconnect')}>{t('phone.clusters.card.disconnect')}</Button>
                    <Button kind="primary" className="min-w-[120px]" onClick={() => connect()}>{t('phone.clusters.card.connect')}</Button>
                  </>
                : (() => {
                    const needsKey = Boolean(c.key_page && !c.password_too && s.state === 'Error' && /permission denied/i.test(s.detail ?? ''))
                    return <>
                      {needsKey && (
                        <Button kind="primary" onClick={() => { setHint(''); setOpen('login') }}>
                          {t('phone.clusters.card.addSshKey')}</Button>
                      )}
                      <Button kind={primary && !needsKey ? 'primary' : 'plain'} className="min-w-[120px]" onClick={() => connect()}>
                        {t(s.state === 'Error' ? 'common.retry' : 'phone.clusters.card.connect')}</Button>
                    </>
                  })()}
          </div>
        )}
      </div>

      <div className="border-y border-line px-4 py-1"><LogView lines={log} /></div>

      {(open === 'settings' || open === 'login' || open === 'compute') && <SettingsWindow cluster={c} hint={hint}
        start={open === 'settings' ? '' : open} onClose={close} />}
      {open === 'request' && <NodeSheet cluster={c} onClose={close} />}
      {open === 'phone' && <BackLayer onBack={close}><PairPhoneDialog only={[c.id]} onClose={close} /></BackLayer>}
      {open === 'release' && a && <ConfirmDialog title={t('phone.clusters.card.releaseTitle', { node: a.node ?? '' })} danger
        keep={t('phone.clusters.card.keepIt')} confirm={t('phone.clusters.card.releaseNode')}
        onConfirm={() => run('clusters.release_node')} onClose={close}
        text={<><p>{t('phone.clusters.card.releaseStops')}</p><p>{t('phone.clusters.card.releaseStays')}</p></>} />}
      {open === 'disconnect' && a && <ConfirmDialog title={t('phone.clusters.card.disconnectTitle', { name: short })}
        keep={t('phone.clusters.card.stayConnected')} confirm={t('phone.clusters.card.disconnect')}
        text={t('phone.clusters.card.disconnectText', { node: a.node ?? '' })} onConfirm={() => run('clusters.disconnect')}
        onClose={close} />}
    </section>
  )
}
