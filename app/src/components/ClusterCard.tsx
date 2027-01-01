import { Bot, ChevronDown, Code, Cpu, Folder, MoreVertical, Plug, Power, Server, Settings, Smartphone, SquareTerminal, Trash2, Unplug, UserCog, Users, Wrench, type LucideIcon } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { t, tx } from '../i18n'
import { useGo } from '../nav'
import { call } from '../rpc'
import { BUSY, DUO, stateLabel, WAITING, type Cluster, type Session } from '../types/clusters'
import { agentIcon } from './agents/AgentIcon'
import { PairPhoneDialog } from './app/PairPhoneDialog'
import { openLink } from './app/openLink'
import { leftText, useTimeLeft } from './app/watch'
import { ClusterAction } from './ClusterAction'
import { dropped, lostWhy, reconnectStep } from './clusters/dropped'
import { showPeople } from './clusters/people/people'
import { openPeople } from './clusters/people/store'
import { useFolded } from './terminals/folded'
import { NodeWindow } from './terminals/workspace/NodeWindow'
import { ClusterBringNote } from './terminals/workspace/Notes'
import { shortName } from './clusters/loginCopy'
import { LogView } from './clusters/LogView'
import { resetCluster, resetItems } from './clusters/reset'
import { ResetDialog } from './clusters/ResetDialog'
import { isServer, machineLine, noSlurm } from './clusters/server'
import { dropCluster } from './clusters/store'
import { SettingsDialog } from './clusters/SettingsDialog'
import { ConfirmDialog } from './e/ConfirmDialog'
import { EButton } from './e/EButton'
import { StatusDot, type Tone } from './e/StatusDot'
import { useNow, waitingNote } from './jobs/startTime'
import { Menu, type MenuItem } from './projects/Menu'
import { sayStopFailed } from './stopFailed'
import { useTools } from './tools/useTools'
import { ReportLink } from './report/ReportLink'
import { ResearchSheet } from './research/ResearchSheet'
import { IconButton } from './ui/IconButton'
import { IconTile } from './ui/IconTile'
import { Spinner } from './ui/Spinner'
import { useToast } from './useToast'

type Open = null | 'settings' | 'login' | 'compute' | 'request' | 'phone' | 'release' | 'disconnect' | 'tools' | 'remove'
  | 'reset'
  | { switch: { id: string; name: string }; vpnOnly: boolean }

const AGENTS = (): [string, string, LucideIcon][] => [['agent:claude', 'Claude', agentIcon('claude')],
  ['agent:codex', 'ChatGPT', agentIcon('codex')],
  ['agent:agy', 'Antigravity', agentIcon('agy')], ['agent:cursor', 'Cursor', agentIcon('cursor')],
  ['ask', t('clusters.card.askAllAgents'), Users]]

function status(s: Session, vpnOnly: boolean): [string, Tone] {
  if (s.state === 'Connected') return [t(vpnOnly ? 'clusters.card.status.vpnOnly' : 'clusters.card.status.connected'),
    'connected']
  if (dropped(s)) {
    return s.reconnecting ? [t('clusters.card.status.waitingNetwork'), 'busy'] : [t('clusters.card.status.dropped'), 'error']
  }
  if (s.state === 'Error') return [t('clusters.card.status.didNotConnect'), 'error']
  if (s.state === 'Disconnected') return [t('clusters.card.status.notConnected'), 'off']
  return [s.state === DUO ? t('clusters.card.status.approveDuo') : s.state === WAITING
    ? t('clusters.card.status.gettingNode') : stateLabel(s.state), 'busy']
}

/** The job after the node: its number, whether it was started elsewhere, and the time left once known. */
function jobLine(job: string, owned: boolean, left: number | null) {
  const line = t(owned ? 'clusters.card.jobLine' : 'clusters.card.jobLineElsewhere', { job })
  return left === null ? line : t('clusters.card.withLeft', { line, left: leftText(left) })
}

/** primary: this card's Connect is the page's main button (one per page); the others are plain. */
export function ClusterCard({ cluster: c, session: s, log, primary = false }:
  { cluster: Cluster; session: Session; log: string[]; primary?: boolean }) {
  const toast = useToast()
  const go = useGo()
  const tools = useTools()
  const [open, setOpen] = useState<Open>(null)
  const [folded, fold] = useFolded(c.id, 'hpchub-folded-clusters')
  const [hint, setHint] = useState('')
  const [stopping, setStopping] = useState(false)
  const busy = BUSY.includes(s.state)
  useEffect(() => { if (!busy) setStopping(false) }, [busy])
  const idle = s.state === 'Disconnected' || s.state === 'Error'
  const connected = s.connected ?? s.state === 'Connected'
  const vpnOnly = s.state === 'Connected' && !connected
  const left = useTimeLeft(c.id, s.job ?? '')
  const now = useNow(s.state === WAITING && !!s.waiting_start)
  const short = shortName(c)
  const [word, tone] = status(s, vpnOnly)
  const why = lostWhy(s)
  // a server you added: a Server label and what Check read on it, never its address (no hostname under a name).
  // Without Slurm there is no node to ask for: Terminal, Files and Agents run on the server itself.
  const server = isServer(c)
  const bare = noSlurm(c, s)
  const close = useCallback(() => setOpen(null), [])
  const [asked, setAsked] = useState(false)  // the window opened once for this pick
  useEffect(() => {
    if (s.pick_node && !asked) { setAsked(true); setOpen('request') }
    if (!s.pick_node && asked) setAsked(false)
  }, [s.pick_node, asked])

  // Release node whose cancel failed: said with Try again, and the node stays on the card
  const run = (method: string, params: Record<string, unknown> = {}): Promise<unknown> =>
    call(method, { cluster: c.id, ...params }).catch((e) => sayStopFailed(toast, e, () => run(method, params)))
  // Stop waiting answers once the request has ended; its Try again cancels the job it couldn't
  const stopWaiting = (params: Record<string, unknown> = {}): Promise<unknown> =>
    call('clusters.stop_waiting', { cluster: c.id, ...params })
      .catch((e) => sayStopFailed(toast, e, (job) => stopWaiting({ job })))

  async function connect(vpn = false, swap = false) {
    try {
      const r = await call<{ switch?: { id: string; name: string } } | null>('clusters.connect',
        { cluster: c.id, vpn_only: vpn, switch: swap })
      if (r?.switch) setOpen({ switch: r.switch, vpnOnly: vpn })
    } catch (e) {
      const msg = (e as Error).message
      if (msg.includes('settings')) { setHint(msg); setOpen('login') } else toast(msg)
    }
  }

  const a = s.node ? s : null
  // Release node sits with Disconnect, both red (2026-12-01, the owner); the node's size is in the card's settings
  const more: MenuItem[][] = [
    // People: a connected server where your account can use sudo (session admin)
    ...(showPeople(c, s) ? [[{ label: t('clusters.people.menu'), icon: UserCog, onClick: () => openPeople(c.id) }]] : []),
    ...(server ? [] : [[{ label: t('clusters.card.connectPhone'), icon: Smartphone, onClick: () => setOpen('phone') }]]),
    [...(idle && c.vpn.enabled ? [{ label: t('clusters.card.connectVpnOnly'), icon: Plug, onClick: () => connect(true) }] : []),
      ...(connected && a ? [{ label: a.owned ? t('clusters.card.releaseNode') : t('clusters.card.stopUsingNode'), icon: Power, danger: true,
        onClick: () => (a.owned ? setOpen('release') : run('clusters.release_node')) }] : []),
      ...(s.state === 'Connected' ? [{ label: t('clusters.card.disconnect'), icon: Unplug, danger: true,
        onClick: () => (a?.owned ? setOpen('disconnect') : run('clusters.disconnect')) }] : [])],
    // a server you added has Remove server instead, last
    server ? [{ label: t('clusters.server.remove'), icon: Trash2, danger: true, onClick: () => setOpen('remove') }]
      : resetItems(c, () => setOpen('reset')),
  ]
  const agents: MenuItem[][] = [AGENTS().map(([key, label, icon]) => ({ label, icon,
    onClick: () => tools.open(c.id, c.name, key) }))]
  const stop = s.state === 'Disconnecting' ? t('clusters.card.disconnecting')
    : stopping ? t('clusters.card.stopping')
    : s.state === WAITING ? t('clusters.card.stopWaiting') : t('clusters.signIn.stop')

  // what needs you (a sign-in, Duo, a wait, an error) shows even on a folded card
  const canFold = !busy && s.state !== 'Error' && !s.pick_node
  const shut = folded && canFold
  const foldLabel = t(shut ? 'clusters.card.showCard' : 'clusters.card.hideCard', { name: short })
  return (
    <section aria-label={c.name} className="flex flex-col rounded-xl bg-card shadow-[var(--shadow-card)]">
      <div className={`flex items-center gap-3 px-5 ${shut ? 'py-2.5' : 'pt-4'}`}>
        <IconTile icon={Server} />
        <h2 className="flex min-w-0 flex-1 items-center gap-2 text-lg leading-tight font-semibold">
          <span className="min-w-0 truncate">{c.name}</span>
          {server && <span className="shrink-0 rounded-full bg-pill px-2 py-px text-xs font-semibold text-dim">
            {t('clusters.server.label')}</span>}
          {shut && a && <span className="shrink-0 text-sm font-normal text-dim">
            {[a.node, left === null ? '' : leftText(left)].filter(Boolean).join(' · ')}</span>}</h2>
        <span className={`flex items-center gap-2 text-sm font-semibold whitespace-nowrap
          ${tone === 'error' ? 'text-bad' : tone === 'off' ? 'text-dim' : 'text-text'}`}>
          <StatusDot tone={tone} />{word}</span>
        <IconButton icon={Settings} label={t('clusters.card.settingsLabel', { name: short })} onClick={() => { setHint(''); setOpen('settings') }} />
        <Menu groups={more} label={t('clusters.card.moreLabel', { name: short })} trigger={<MoreVertical size={20} />}
          className="grid size-9 shrink-0 place-items-center rounded-full text-dim hover:bg-hover" />
        {canFold && <button type="button" onClick={fold} aria-expanded={!shut} aria-label={foldLabel} title={foldLabel}
          className="-ml-2 grid size-9 shrink-0 place-items-center rounded-full text-dim hover:bg-hover">
          <ChevronDown size={20} className={`transition-transform ${shut ? '' : 'rotate-180'}`} aria-hidden /></button>}
      </div>

      {!shut && <>{server && <p className="pt-1 pr-5 pl-[68px] text-sm text-dim">{machineLine(c.machine, !bare)}</p>}
      <div className="flex flex-col gap-3 px-5 pt-3 pb-4">
        {(busy || (s.detail && !vpnOnly)) && (
          <div className={`flex items-center gap-2 text-base ${s.state === 'Error' && !s.reconnecting ? 'text-bad' : ''}`}>
            {busy && <Spinner />}
            <span className={`min-w-0 break-words ${s.state === DUO ? 'font-semibold' : ''}`}>{dropped(s)
              ? t(s.reconnecting ? 'clusters.card.droppedReconnecting' : 'clusters.card.droppedDetail',
                { detail: s.detail ?? '', step: reconnectStep(c) })
              : s.detail}
              {s.state === 'Error' && s.detail_link && <> <button type="button" onClick={() => openLink(s.detail_link!)}
                className="underline underline-offset-2 hover:opacity-80">{t('clusters.card.details')}</button></>}</span>
            {s.state === 'Error' && s.detail && !s.needs_password && !dropped(s) && <ReportLink className="ml-auto" error={`${c.name}: ${s.detail}`}
              cluster={c.id} />}
          </div>
        )}
        {why && <p className="-mt-1 text-sm text-dim">{why}</p>}
        {s.state === WAITING && <p className="-mt-1 text-sm text-dim">
          {waitingNote(s.waiting_start, s.waiting_reason, now)}</p>}

        {connected && (
          <>
            {s.state !== WAITING && <>{!bare && <><div className="flex items-center gap-2.5 text-base">
              <Cpu size={16} className="shrink-0 text-dim" />
              {a
                ? <span className="select-text">{tx('clusters.card.onNode', { node: <b>{a.node}</b>,
                    job: <span className="text-dim">{jobLine(a.job ?? '', !!a.owned, left)}</span> })}</span>
                : <><span className="text-dim">{t('clusters.card.noNode')}</span>
                    <button type="button" onClick={() => setOpen('request')} disabled={busy}
                      className="font-semibold underline-offset-2 hover:underline disabled:opacity-50">{t('clusters.card.getOne')}</button></>}
            </div></>}</>}
            <ClusterBringNote cluster={c.id} node={a?.node ?? ''} />
            <div className="flex flex-wrap gap-2">
              <ClusterAction icon={SquareTerminal} label={t('clusters.card.terminal')} onClick={() => go('terminals', { cluster: c.id, new: '1' })} />
              {!bare && <ClusterAction icon={Code} label="VS Code" onClick={() => tools.open(c.id, c.name, 'vscode')} />}
              <ClusterAction icon={Folder} label={t('clusters.card.files')} onClick={() => tools.open(c.id, c.name, 'files')} />
              <Menu groups={agents} label={t('clusters.card.agentsLabel', { name: short })} trigger={<><Bot size={16} className="text-dim" />{t('clusters.card.agents')}
                <ChevronDown size={16} className="text-dim" /></>}
                className="flex h-10 items-center gap-2 rounded-lg bg-pill px-3.5 font-semibold hover:bg-selected" />
              <ClusterAction icon={Wrench} label={t('clusters.card.tools')} onClick={() => setOpen('tools')} />
            </div>
          </>
        )}

        {(idle || busy || vpnOnly) && (
          <div className="flex items-center justify-end gap-2">
            {busy
              ? <EButton disabled={stopping || s.state === 'Disconnecting'}
                  onClick={() => { setStopping(true); void (s.state === WAITING ? stopWaiting() : run('clusters.cancel')) }}>
                  {stopping && <Spinner />}{stop}</EButton>
              : vpnOnly
                ? <>
                    <EButton onClick={() => run('clusters.disconnect')}>{t('clusters.card.disconnect')}</EButton>
                    <EButton kind="primary" className="min-w-[120px]" onClick={() => connect()}>{t('clusters.card.connect')}</EButton>
                  </>
                : <EButton kind={primary ? 'primary' : 'plain'} className="min-w-[120px]" onClick={() => connect()}>
                    {dropped(s) ? t('clusters.card.reconnect') : s.state === 'Error' ? t('common.retry') : t('clusters.card.connect')}</EButton>}
          </div>
        )}
      </div>

      <div className="border-t border-line px-5 py-1"><LogView lines={log} /></div></>}

      {tools.dialog}
      {(open === 'settings' || open === 'login' || open === 'compute') && <SettingsDialog cluster={c} hint={hint}
        start={open === 'settings' ? '' : open} onClose={close} />}
      {open === 'request' && <NodeWindow cluster={c} onClose={close} />}
      {open === 'remove' && <ConfirmDialog title={t('clusters.server.removeTitle', { name: c.name })} danger
        keep={t('clusters.card.keepIt')} confirm={t('clusters.server.remove')} onClose={close}
        text={t('clusters.server.removeText')}
        onConfirm={() => call('servers.remove', { cluster: c.id })
          .then(() => { dropCluster(c.id); toast(t('clusters.server.removed', { name: c.name })) })
          .catch((e: Error) => toast(e.message))} />}
      {open === 'reset' && <ResetDialog cluster={c} onClose={close} onReset={() => void resetCluster(c, toast)} />}
      {open === 'phone' && <PairPhoneDialog only={[c.id]} onClose={close} />}
      {open === 'tools' && <ResearchSheet cluster={c.id} name={c.name} onClose={close} />}
      {open === 'release' && a && <ConfirmDialog title={t('clusters.card.releaseTitle', { node: a.node ?? '' })} danger
        keep={t('clusters.card.keepIt')} confirm={t('clusters.card.releaseNode')}
        onConfirm={() => run('clusters.release_node')} onClose={close}
        text={<><p>{t('clusters.card.releaseStops')}</p><p>{t('clusters.card.releaseStay')}</p></>} />}
      {open === 'disconnect' && a && <ConfirmDialog title={t('clusters.card.disconnectTitle', { name: short })}
        keep={t('clusters.card.stayConnected')} confirm={t('clusters.card.disconnect')}
        text={t('clusters.card.disconnectText', { node: a.node ?? '' })}
        onConfirm={() => run('clusters.disconnect')}
        onClose={close} />}
      {open && typeof open === 'object' && (
        <ConfirmDialog title={t('clusters.switchVpn.title', { name: shortName(open.switch) })} danger
          keep={t('clusters.switchVpn.stay', { name: shortName(open.switch) })}
          confirm={t('clusters.switchVpn.switch', { name: short })} onClose={close}
          onConfirm={() => connect(open.vpnOnly, true)}
          text={t('clusters.switchVpn.text', { name: shortName(open.switch) })} />
      )}
    </section>
  )
}
