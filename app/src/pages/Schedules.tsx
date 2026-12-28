import { AlarmClock, CircleAlert, Plus, RefreshCw } from 'lucide-react'
import { useState } from 'react'

import { useActiveCluster } from '../components/clusters/active'
import { ClustersWait } from '../components/clusters/ClustersWait'
import { NoSlurm } from '../components/clusters/NoSlurm'
import { NotConnected } from '../components/clusters/NotConnected'
import { noSlurm } from '../components/clusters/server'
import { Confirm } from '../components/e/Confirm'
import { EButton } from '../components/e/EButton'
import { EmptyState } from '../components/e/EmptyState'
import { EPage } from '../components/e/EPage'
import { IconBtn } from '../components/e/IconBtn'
import { List } from '../components/e/List'
import { isBackupCheck } from '../components/schedules/format'
import { LogDialog } from '../components/schedules/LogDialog'
import { ScheduleDialog } from '../components/schedules/ScheduleDialog'
import { ScheduleRow } from '../components/schedules/ScheduleRow'
import { useSchedules } from '../components/schedules/useSchedules'
import { Spinner } from '../components/ui/Spinner'
import { useToast } from '../components/useToast'
import { t } from '../i18n'
import { useGo } from '../nav'
import { call } from '../rpc'
import type { ScheduleStatus } from '../types/schedules'

type Open = { kind: 'edit'; st: ScheduleStatus | null } | { kind: 'log' | 'delete'; st: ScheduleStatus }

export function Schedules() {
  const toast = useToast()
  const { clusters, cluster: active, session, connected, error: clustersError } = useActiveCluster()
  const cluster = active?.id ?? ''
  const goPage = useGo()
  const bare = noSlurm(active, session)  // a server you added without Slurm: no schedules there
  const { list, setList, options, error, loading, load } = useSchedules(cluster, connected && !bare)
  const [busy, setBusy] = useState('')  // the schedule being switched, run or deleted
  const [open, setOpen] = useState<Open | null>(null)

  const name = active?.name ?? cluster
  const act = <T,>(st: ScheduleStatus, method: string, params: Record<string, unknown>, done: (r: T) => string) => {
    setBusy(st.name)
    call<T>(method, { cluster, name: st.name, ...params })
      .then((r) => { toast(done(r)); if (Array.isArray(r)) setList(r as ScheduleStatus[]); else load() })
      .catch((e: Error) => toast(t('app.schedulesPage.failed', { error: e.message })))
      .finally(() => setBusy(''))
  }
  const toggle = (st: ScheduleStatus, on: boolean) => act(st, 'schedules.toggle', { enabled: on },
    () => t(on ? 'app.schedulesPage.on' : 'app.schedulesPage.paused', { name: st.name }))
  const runNow = (st: ScheduleStatus) => act<{ job: string }>(st, 'schedules.run_now', {},
    (r) => r.job ? t('app.schedulesPage.startedJob', { name: st.name, job: r.job })
      : t('app.schedulesPage.started', { name: st.name }))
  const remove = (st: ScheduleStatus) => { setOpen(null); act(st, 'schedules.delete', {}, () => t('app.schedulesPage.deleted', { name: st.name })) }
  const saved = (l: ScheduleStatus[], n: string) => { setOpen(null); setList(l); toast(t('app.schedulesPage.saved', { name: n })) }

  let body
  if (!active && !error) body = <ClustersWait clusters={clusters} error={clustersError} className="h-64" />
  else if (active && bare) body = <div className="h-[60vh]"><NoSlurm cluster={active} /></div>
  else if (active && (!connected || error.startsWith('Connect to'))) body = <div className="h-[60vh]"><NotConnected
    cluster={active} session={session} what={t('app.schedulesPage.what')} /></div>
  else if (error) body = <EmptyState icon={CircleAlert} title={t('app.schedulesPage.couldNotLoad')} text={error} report />
  else if (!list) body = <div className="grid h-64 place-items-center"><Spinner size={24} /></div>
  else if (!list.length) body = <EmptyState icon={AlarmClock} title={t('app.schedulesPage.none')}
    text={t('app.schedulesPage.noneText', { name })} />
  else body = (
    <>
      <List>
        {list.map((st) => <ScheduleRow key={st.name} st={st} busy={busy === st.name}
          onToggle={(on) => toggle(st, on)} onRun={() => runNow(st)} onLog={() => setOpen({ kind: 'log', st })}
          onEdit={() => isBackupCheck(st) ? goPage('backup', { cluster }) : setOpen({ kind: 'edit', st })}
          onDelete={() => setOpen({ kind: 'delete', st })} />)}
      </List>
      <p className="px-5 pt-2 text-sm text-dim">{t('app.schedulesPage.runs')}</p>
    </>
  )

  return (
    <EPage width={820} actions={connected && !bare && <>
      {loading && list && <Spinner />}
      <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={load} />
      <EButton kind="primary" icon={Plus} disabled={!list || !options}
        onClick={() => setOpen({ kind: 'edit', st: null })}>{t('app.schedulesPage.new')}</EButton>
    </>}>
      {body}
      {open?.kind === 'edit' && options && <ScheduleDialog cluster={cluster} clusterName={name} options={options}
        editing={open.st} onClose={() => setOpen(null)} onSaved={saved} />}
      {open?.kind === 'log' && <LogDialog cluster={cluster} name={open.st.name} onClose={() => setOpen(null)} />}
      {open?.kind === 'delete' && (
        <Confirm title={t('app.schedulesPage.deleteAsk', { name: open.st.name })} keep={t('app.e.keepIt')}
          act={t('common.delete')} onClose={() => setOpen(null)}
          onAct={() => remove(open.st)}>
          <p>{t('app.schedulesPage.deleteText')}</p>
        </Confirm>
      )}
    </EPage>
  )
}
