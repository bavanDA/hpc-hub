import { Unplug } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import { BUSY, stateLabel, WAITING, type Cluster, type Session } from '../../types/clusters'
import { startEstimate, useNow, waitingNote } from '../jobs/startTime'
import { sayStopFailed } from '../stopFailed'
import { AlertDialog } from '../ui/AlertDialog'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { dropped as isDropped, reconnectStep } from './dropped'
import { shortName } from './loginCopy'

type Switch = { id: string; name: string }

export function NotConnected({ cluster, session, what, compact }:
  { cluster: Cluster; session?: Session; what: string; compact?: boolean }) {
  const toast = useToast()
  const go = useGo()
  const [swap, setSwap] = useState<Switch | null>(null)
  const busy = !!session && BUSY.includes(session.state)
  // signed in, its job in the queue: say so, not "Connecting" (2026-12-08 report), and stop it as the card does
  const waiting = session?.state === WAITING
  const now = useNow(waiting && !!session?.waiting_start)
  const dropped = isDropped(session)

  const connect = async (force = false) => {
    try {
      const r = await call<{ switch?: Switch } | null>('clusters.connect', { cluster: cluster.id, switch: force })
      if (r?.switch) setSwap(r.switch)
    } catch (e) {
      const msg = (e as Error).message
      toast(msg, msg.includes('ettings') ? { kind: 'error', action: { label: t('clusters.notConnected.openClusters'), run: () => go('clusters') } }
        : { kind: 'error' })
    }
  }

  const stopWaiting = (params: Record<string, unknown> = {}): Promise<unknown> =>
    call('clusters.stop_waiting', { cluster: cluster.id, ...params })
      .catch((e) => sayStopFailed(toast, e, (job) => stopWaiting({ job })))
  const stop = () => waiting ? stopWaiting()
    : call('clusters.cancel', { cluster: cluster.id }).catch((e: Error) => toast(e.message))

  let body
  if (compact) {
    const name = shortName(cluster)
    const est = waiting ? startEstimate(session?.waiting_start, now) : ''
    body = (
      <div className="flex min-h-[52px] flex-wrap items-center gap-3 rounded-xl border border-line px-[18px] py-2.5">
        <span className="min-w-0 flex-1 text-dim">
          {waiting ? (est ? `${t('clusters.notConnected.waitingFor', { name })} · ${t('clusters.card.waitingEstimate', { when: est })}`
            : t('clusters.notConnected.waitingFor', { name }))
            : busy ? t('clusters.notConnected.connectingTo', { name }) : dropped ? (session?.reconnecting
            ? t('clusters.notConnected.droppedReconnecting', { name }) : t('clusters.notConnected.droppedReconnect', { name, step: reconnectStep(cluster) }))
            : t('clusters.notConnected.connectToSee', { name })}
        </span>
        {busy ? <Spinner size={14} /> : <Button size="sm" onClick={() => connect()}>
          {dropped ? t('clusters.notConnected.reconnect') : t('clusters.notConnected.connect')}</Button>}
      </div>
    )
  } else if (busy) {
    const name = shortName(cluster)
    const detail = session?.detail || (session && stateLabel(session.state))
    const note = waiting && (session?.waiting_start || session?.waiting_reason)
      ? waitingNote(session?.waiting_start, session?.waiting_reason, now) : ''
    body = <EmptyState icon={Unplug} text={note ? (detail ? `${detail} · ${note}` : note) : detail}
      title={waiting ? t('clusters.notConnected.waitingFor', { name }) : t('clusters.notConnected.connectingTitle', { name })}
      action={<Button onClick={stop}>
        <Spinner size={14} />{waiting ? t('clusters.card.stopWaiting') : t('clusters.signIn.stop')}</Button>} />
  } else if (dropped) {
    body = <EmptyState icon={Unplug} title={t('clusters.notConnected.droppedTitle', { name: cluster.name })}
      text={session?.reconnecting
        ? t('clusters.notConnected.lostReconnecting')
        : t('clusters.notConnected.lost', { step: reconnectStep(cluster) })}
      action={<Button kind="primary" onClick={() => connect()}>{t('clusters.notConnected.reconnect')}</Button>} />
  } else {
    body = <EmptyState icon={Unplug} title={t('clusters.notConnected.notConnectedTitle', { name: cluster.name })}
      text={t('clusters.notConnected.connectToSeeWhat', { what })}
      action={<Button kind="primary" onClick={() => connect()}>{t('clusters.notConnected.connect')}</Button>} />
  }
  return (
    <>
      {body}
      {swap && (
        <AlertDialog title={t('clusters.switchVpn.title', { name: shortName(swap) })}
          keep={t('clusters.switchVpn.stay', { name: shortName(swap) })}
          act={t('clusters.switchVpn.switch', { name: shortName(cluster) })} onClose={() => setSwap(null)}
          onAct={() => { setSwap(null); connect(true) }}>
          <p>{t('clusters.switchVpn.text', { name: shortName(swap) })}</p>
        </AlertDialog>
      )}
    </>
  )
}
