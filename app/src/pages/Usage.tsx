import { CircleAlert, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'

import { useActiveCluster } from '../components/clusters/active'
import { useAllClusters, useOfferAllClusters } from '../components/clusters/allClusters'
import { NoSlurm } from '../components/clusters/NoSlurm'
import { NotConnected } from '../components/clusters/NotConnected'
import { noSlurm } from '../components/clusters/server'
import { Segments } from '../components/e/Segments'
import { Select } from '../components/jobs/Select'
import { EmptyState } from '../components/ui/EmptyState'
import { IconButton } from '../components/ui/IconButton'
import { Spinner } from '../components/ui/Spinner'
import { LimitsTab } from '../components/usage/LimitsTab'
import { LoadTab } from '../components/usage/LoadTab'
import { Overview } from '../components/usage/Overview'
import { StorageTab } from '../components/usage/StorageTab'
import { busiest } from '../components/usage/summary'
import { SuTab } from '../components/usage/SuTab'
import { useRemote } from '../components/usage/useRemote'
import { viewOf, type View } from '../components/usage/view'
import { t } from '../i18n'
import { useGo, usePageParams } from '../nav'
import type { Account, Busy, Guide, People, Storage } from '../types/usage'

const periods = () => [['7', t('clusters.usage.page.last7')], ['30', t('clusters.usage.page.last30')],
  ['90', t('clusters.usage.page.last90')], ['365', t('clusters.usage.page.lastYear')]] as const
const tabs = () => [['overview', t('clusters.usage.page.tabOverview')], ['su', t('clusters.usage.page.tabSu')],
  ['storage', t('clusters.usage.page.tabStorage')], ['load', t('clusters.usage.page.tabLoad')],
  ['limits', t('clusters.usage.page.tabLimits')]] as const

export function Usage() {
  const { clusters, sessions, cluster, session, connected, error: clustersError, setCluster } = useActiveCluster()
  useOfferAllClusters()
  const { all, setAll } = useAllClusters()
  const params = usePageParams()
  const go = useGo()
  const [tab, setTab] = useState<View>(() => viewOf(params.tab))  // a tab asked for: the chat's Limits button
  const [days, setDays] = useState<string>('30')
  const [pick, setPick] = useState('')
  const [tick, setTick] = useState(0)
  useEffect(() => { if (params.cluster) setAll(false) }, [params.cluster, setAll])  // opened for one cluster
  const bare = noSlurm(cluster, session)  // a server you added without Slurm: nothing to read
  const id = !all && connected && cluster && !bare ? cluster.id : ''
  const single = !all && tab !== 'overview'

  const accounts = useRemote<Account[]>('usage.accounts', id && single ? { cluster: id } : null, tick)
  const list = accounts.data ?? []
  const account = list.find((a) => a.account === pick) ?? busiest(list)
  const name = account?.account ?? ''
  const ready = id && single && accounts.data
  const people = useRemote<People>('usage.people',
    ready && name ? { cluster: id, account: name, days: Number(days) } : null, tick)
  const storage = useRemote<Storage>('usage.storage', ready ? { cluster: id, account: name } : null, tick)
  // the refresh button reads the cluster again now; else (a visit) the backend's copy of the last minute serves
  const load = useRemote<Busy>('usage.busy', id && single && tab === 'load' ? { cluster: id } : null, tick,
    { fresh: true })
  const guide = useRemote<Guide>('clusters.limits', id && single && tab === 'limits' ? { cluster: id } : null, tick)
  // what was read last time, from this computer: shown at once while Slurm is asked again
  const savedGuide = useRemote<Guide>('clusters.limits', id && single && tab === 'limits'
    ? { cluster: id, saved: true } : null)
  const noAccounts = tab === 'load' || tab === 'limits'  // what these show doesn't depend on the group

  if (clustersError) return <EmptyState icon={CircleAlert} title={t('clusters.usage.page.couldNotLoadClusters')}
    text={clustersError} report />
  if (!clusters || !cluster) return <div className="grid h-full place-items-center"><Spinner size={24} /></div>

  const open = (to: string, view: View, group?: string) => {
    setAll(false)
    setCluster(to)
    setTab(view)
    if (group) setPick(group)
  }

  if (all) {
    return (
      <div className="h-full overflow-auto scheme-light-dark">
        <Overview clusters={clusters.filter((c) => !noSlurm(c, sessions[c.id]))} sessions={sessions} onOpen={open} />
      </div>
    )
  }

  const off = !connected || bare
  const loading = accounts.loading || people.loading || storage.loading || load.loading || guide.loading
  let body
  if (bare) body = <NoSlurm cluster={cluster} />
  else if (off) body = <NotConnected cluster={cluster} session={session} what="usage" />
  else if (tab === 'overview') {
    body = <Overview clusters={[cluster]} sessions={sessions} onOpen={open} inset />
  } else if (!noAccounts && accounts.error) {
    body = <EmptyState icon={CircleAlert} title={t('clusters.usage.page.couldNotReadAccounts')} text={accounts.error}
      report />
  } else if (!noAccounts && !accounts.data) body = <div className="grid h-full place-items-center"><Spinner size={24} /></div>
  else body = (
    <div className={`flex ${tab === 'load' ? '' : 'max-w-[900px]'} ${tab === 'load' ? 'min-h-0 flex-1' : ''} flex-col gap-6 px-4 pt-2 pb-6`}>
      {tab === 'su' && <SuTab account={account} people={people.data} error={people.error} loading={people.loading}
        period={periods().find(([d]) => d === days)![1]}
        onPerson={(user) => go('jobs', { cluster: cluster.id, user })} />}
      {tab === 'storage' && <StorageTab storage={storage.data} error={storage.error}
        onBackup={() => go('backup', { cluster: cluster.id })} />}
      {tab === 'load' && <LoadTab cluster={cluster.id} busy={load.data} error={load.error} />}
      {tab === 'limits' && <LimitsTab guide={guide.data ?? (savedGuide.data?.known ? savedGuide.data : null)}
        error={guide.error} />}
    </div>
  )

  return (
    <div className="flex h-full flex-col">
      {!off && <div className="flex shrink-0 flex-wrap items-center gap-2 px-4 py-3">
        <div className="mr-2 w-[480px] max-w-full shrink">
          <Segments label={t('clusters.usage.page.show')} value={tab} onChange={setTab} options={tabs()} /></div>
        {single && !noAccounts && <Select label={t('clusters.usage.page.groupToBill')} value={name}
          onChange={setPick} disabled={!list.length} options={list.length
            ? list.map((a) => [a.account, a.account] as const) : [['', t('clusters.usage.page.noAccount')] as const]} />}
        {tab === 'su' && <Select label={t('clusters.usage.page.period')} value={days} onChange={setDays}
          options={periods()} />}
        <span className="flex-1" />
        {single && (loading && (accounts.data || noAccounts)
          ? <span className="grid size-9 shrink-0 place-items-center"><Spinner /></span>
          : <IconButton icon={RefreshCw} label={t('common.refresh')} onClick={() => setTick(tick + 1)}
            disabled={!connected} />)}
      </div>}
      <div className={`min-h-0 flex-1 ${tab === 'load' && !off ? 'flex flex-col overflow-hidden' : 'overflow-auto'} scheme-light-dark`}>{body}</div>
    </div>
  )
}
