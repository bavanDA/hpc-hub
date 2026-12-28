// Files, Transfers: the desktop's Transfers tab on a phone (app/src/pages/Globus.tsx). Copies through this phone on
// top, then the two Globus panes stacked, so the Transfer arrows point down and up, then the recent transfers. Stopping
// a running transfer asks first.
import { ArrowDown, ArrowUp, CircleAlert, RefreshCw, Settings } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { shortName } from '@shared/components/clusters/loginCopy'
import { join } from '@shared/components/files/format'
import { askTaken, type There } from '@shared/components/files/taken'
import { useTransfers } from '@shared/components/files/useTransfers'
import { CollectionPicker } from '@shared/components/globus/CollectionPicker'
import { SettingsDialog } from '@shared/components/globus/SettingsDialog'
import { SetUp } from '@shared/components/globus/SetUp'
import { SignIn } from '@shared/components/globus/SignIn'
import { TaskRow } from '@shared/components/globus/TaskRow'
import { usePane, type Pane as PaneState } from '@shared/components/globus/usePane'
import { useTasks } from '@shared/components/globus/useTasks'
import { Button as UiButton } from '@shared/components/ui/Button'
import { EmptyState } from '@shared/components/ui/EmptyState'
import { List } from '@shared/components/ui/List'
import { Spinner } from '@shared/components/ui/Spinner'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { CheckResult, GlobusCluster, GlobusStatus } from '@shared/types/globus'
import { TransferRow, useStopCopy } from '../parts/files/TransferRow'
import { Pane } from '../parts/globus/Pane'
import { SignInSheet } from '../parts/globus/SignInSheet'
import { Header } from '../parts/Header'
import { BackLayer, ConfirmDialog, IconBtn, useToast } from '../ui'

const POLL_MS = 10_000
const TITLE = 'text-xs font-semibold tracking-wide text-dim uppercase'

/** Copies that went through this phone; Globus copies are in Globus's own list below. */
function PhoneCopies() {
  const toast = useToast()
  const transfers = useTransfers((x) => {
    if (!x.error && !x.title.includes('this computer')) toast(x.note || t('phone.files.copyDone', { name: x.title.split(':')[0] }))
  })
  const [stopCopy, stopDialog] = useStopCopy(transfers.x)
  const items = transfers.items.filter((x) => x.how !== 'globus')
  if (!items.length) return null
  return (
    <section className="px-4 pt-3">
      <h3 className={`${TITLE} mb-1.5`}>{t('phone.transfers.throughPhone')}</h3>
      <div className="divide-y divide-line">{items.map((x) => <TransferRow key={x.id} t={x} flush onX={stopCopy} />)}</div>
      {stopDialog}
    </section>
  )
}

function Board({ status, left, right, tasks, tasksError, loadTasks, check, onSettings, onChoose, onConsent }: {
  status: GlobusStatus; left: PaneState; right: PaneState; tasks: ReturnType<typeof useTasks>['tasks']; tasksError: string
  loadTasks: () => void; check: () => void; onSettings: () => void; onChoose: (c: GlobusCluster) => void
  onConsent: (cluster: string) => void
}) {
  const toast = useToast()
  const [cancel, setCancel] = useState('')

  const transfer = (src: PaneState, dst: PaneState) => {
    const it = src.selected
    if (!it) return
    if (!dst.path) { toast(t('phone.transfers.openOtherFirst')); return }
    const send = (exists: string) => call<{ task_id: string }>('globus.transfer', { src_cluster: src.cluster,
      src_path: join(src.path, it.name), dst_cluster: dst.cluster, dst_path: join(dst.path, it.name),
      recursive: it.is_dir, exists })
    call<There[]>('globus.taken', { cluster: dst.cluster, folder: dst.path, names: [it.name] }).then(askTaken)
      .then(async (got) => {
        if (!got) return  // closed without an answer
        const { task_id } = await send(got.answers[it.name] ?? '')
        if (!task_id) { toast(t('code.files.taken.skippedAll')); return }
        toast(t('phone.transfers.sent', { name: it.name })); loadTasks()
      })
      .catch((e: Error) => { toast(t('phone.transfers.failed', { error: e.message })); check() })
  }
  const stop = (id: string) => call('globus.cancel', { task_id: id })
    .then(() => toast(t('phone.transfers.cancelled')))
    .catch((e: Error) => toast(t('phone.transfers.cancelFailed', { error: e.message })))
    .finally(loadTasks)
  const startPersonal = async (c: GlobusCluster) => {
    toast(t('phone.transfers.starting', { cluster: c.name }))
    try {
      await call('globus.start_personal', { cluster: c.id })
      toast(t('phone.transfers.running', { cluster: c.name }))
    } catch (e) {
      toast(t('phone.transfers.couldNotStart', { error: (e as Error).message }))
    }
  }
  const names = Object.fromEntries(status.clusters.filter((c) => c.collection_name)
    .map((c) => [c.collection_name, shortName(c)]))
  const pane = (p: PaneState) => <Pane pane={p} clusters={status.clusters} onChoose={onChoose} onStart={startPersonal}
    onConsent={onConsent} />

  return (
    <div className="flex flex-col gap-3 px-4 pt-3 pb-6">
      <div className="flex items-center gap-2">
        <p className="flex-1 text-sm text-dim">{t('phone.transfers.closeOk')}</p>
        <IconBtn icon={Settings} label={t('phone.transfers.settings')} onClick={onSettings} />
      </div>
      {pane(left)}
      <div className="flex gap-2">
        <UiButton kind={left.selected ? 'primary' : 'secondary'} disabled={!left.selected} className="flex-1"
          onClick={() => transfer(left, right)}>{t('phone.transfers.transfer')}<ArrowDown size={16} /></UiButton>
        <UiButton kind={right.selected ? 'primary' : 'secondary'} disabled={!right.selected} className="flex-1"
          onClick={() => transfer(right, left)}><ArrowUp size={16} />{t('phone.transfers.transfer')}</UiButton>
      </div>
      {pane(right)}
      <div className="flex items-center gap-2 pt-1">
        <h3 className={`${TITLE} flex-1`}>{t('phone.transfers.recent')}</h3>
        <IconBtn small icon={RefreshCw} label={t('common.refresh')} onClick={loadTasks} />
      </div>
      <div className="[&_.truncate]:whitespace-normal"><List>
        {tasksError ? <p className="p-4 text-center text-sm text-bad">{tasksError}</p>
          : !tasks?.length ? <p className="p-4 text-center text-dim">
            {tasks ? t('phone.transfers.none') : t('common.loading')}</p>
          : tasks.map((x) => <TaskRow key={x.task_id} t={x} onCancel={setCancel} names={names} />)}
      </List></div>
      {cancel && <ConfirmDialog danger keep={t('phone.files.transfer.keep')} confirm={t('phone.files.transfer.stop')}
        title={t('phone.transfers.stopTitle')} text={t('phone.files.transfer.stopText')} onClose={() => setCancel('')}
        onConfirm={() => stop(cancel)} />}
    </div>
  )
}

export function Transfers({ tabs }: { tabs?: ReactNode }) {
  const toast = useToast()
  const [status, setStatus] = useState<GlobusStatus | null>(null)
  const [error, setError] = useState('')
  const [login, setLogin] = useState<{ start: 'globus.login_url' | 'globus.consent_url'; cluster?: string } | null>(null)
  const [picking, setPicking] = useState<GlobusCluster | null>(null)
  const [settings, setSettings] = useState(false)

  const refresh = useCallback(() => call<GlobusStatus>('globus.status').then(setStatus).catch(() => {}), [])
  const left = usePane(refresh)
  const right = usePane(refresh)
  const panes = useRef<PaneState[]>([])
  panes.current = [left, right]
  const { tasks, error: tasksError, load: loadTasks } = useTasks(panes)
  const signedIn = !!status?.signed_in

  useEffect(() => {
    call<GlobusStatus>('globus.status').then(setStatus).catch((e: Error) => setError(e.message))
  }, [])

  // Find missing collections and ask each what it wants, so one sign-in can cover all of them
  const check = useCallback(() => {
    call<CheckResult>('globus.check').then((r) => {
      setStatus(r)
      r.changes.forEach((c) => toast(c.collection
        ? t('phone.transfers.uses', { name: c.name, collection: c.collection })
        : t('phone.transfers.noCollection', { name: c.name })))
      if (r.changes.length) panes.current.forEach((p) => p.reload())
    }).catch((e: Error) => toast(t('phone.transfers.error', { error: e.message })))
  }, [toast])

  // Signed in: open the two panes (clusters with a collection first), check, and watch transfers
  const firstClusters = useRef(false)
  useEffect(() => {
    if (!signedIn || !status) return
    if (!firstClusters.current) {
      firstClusters.current = true
      const order = [...status.clusters.filter((c) => c.collection_id), ...status.clusters]
      const first = order[0]?.id ?? ''
      panes.current[0].pick(first)
      panes.current[1].pick(order.find((c) => c.id !== first)?.id ?? first)
    } else panes.current.forEach((p) => p.reload())
    check()
    loadTasks()
    const timer = setInterval(loadTasks, POLL_MS)
    return () => clearInterval(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signedIn])

  const signedInNow = (s: GlobusStatus) => {
    const consent = login?.start === 'globus.consent_url'
    setLogin(null)
    setStatus(s)
    toast(consent ? t('phone.transfers.ready') : t('phone.transfers.signedIn'))
    if (consent) {  // a fresh sign-in starts everything through signedIn
      check()  // anything left (a second domain) shows again
      panes.current.forEach((p) => p.reload())
    }
  }

  let body
  if (error) body = <EmptyState icon={CircleAlert} title={t('phone.transfers.couldNotLoad')} text={error} report />
  else if (!status) body = <div className="grid h-40 place-items-center"><Spinner size={24} /></div>
  else if (!status.client_id) body = <SetUp onSaved={setStatus} />
  else if (!status.signed_in) body = <SignIn onSignIn={() => setLogin({ start: 'globus.login_url' })} />
  else body = <Board status={status} left={left} right={right} tasks={tasks} tasksError={tasksError}
    loadTasks={loadTasks} check={check} onSettings={() => setSettings(true)} onChoose={setPicking}
    onConsent={(cluster) => setLogin({ start: 'globus.consent_url', cluster })} />

  return (
    <div className="flex h-full flex-col">
      <Header title={t('phone.files.title')} />
      {tabs}
      <div className="min-h-0 flex-1 overflow-y-auto">
        <PhoneCopies />
        {body}
      </div>
      {settings && status && <BackLayer onBack={() => setSettings(false)}>
        <SettingsDialog status={status} onClose={() => setSettings(false)} onChange={setStatus}
          onSignIn={() => { setSettings(false); setLogin({ start: 'globus.login_url' }) }}
          onChoose={(c) => { setSettings(false); setPicking(c) }} /></BackLayer>}
      {login && <SignInSheet start={login.start} cluster={login.cluster} onClose={() => setLogin(null)} onDone={signedInNow} />}
      {picking && <BackLayer onBack={() => setPicking(null)}>
        <CollectionPicker cluster={picking} onClose={() => setPicking(null)}
          onPicked={(s) => {
            setStatus(s)
            setPicking(null)
            panes.current.filter((p) => p.cluster === picking.id).forEach((p) => p.reload())
            check()  // the new one may want its own Allow
          }} /></BackLayer>}
    </div>
  )
}
