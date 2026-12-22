import { CircleAlert, ListChecks, RefreshCw, Search } from 'lucide-react'
// import { Plus } from 'lucide-react'  // Job composer (disabled for now)
import { useEffect, useMemo, useRef, useState } from 'react'

import { useActiveCluster } from '../components/clusters/active'
import { NoSlurm } from '../components/clusters/NoSlurm'
import { NotConnected } from '../components/clusters/NotConnected'
import { noSlurm } from '../components/clusters/server'
import { CancelDialog } from '../components/jobs/CancelDialog'
import { CancelManyDialog } from '../components/jobs/CancelManyDialog'
import { ColumnsMenu } from '../components/jobs/ColumnsMenu'
import { COLUMNS, type Sort } from '../components/jobs/columns'
import { DetailsDialog } from '../components/jobs/DetailsDialog'
import { filterJobs, sortJobs, stateName } from '../components/jobs/format'
// import { JobComposerDialog } from '../components/jobs/JobComposerDialog'  // Job composer (disabled for now)
import { JobsFooter } from '../components/jobs/JobsFooter'
import { JobTable } from '../components/jobs/JobTable'
import { PickedBar } from '../components/jobs/PickedBar'
import { Select } from '../components/jobs/Select'
import { hiddenColumns, rememberHidden, toggled } from '../components/jobs/shownColumns'
import { useJobList } from '../components/jobs/useJobList'
import { RunsSection } from '../components/multirun/RunsSection'
// import { Button } from '../components/ui/Button'  // Job composer (disabled for now)
import { EmptyState } from '../components/ui/EmptyState'
import { IconButton } from '../components/ui/IconButton'
import { SkeletonRows } from '../components/ui/SkeletonRows'
import { Spinner } from '../components/ui/Spinner'
// import { useToast } from '../components/useToast'  // Job composer (disabled for now)
import { t } from '../i18n'
import { usePageParams } from '../nav'
import type { Job, Scope } from '../types/jobs'

const scopes = () => [['mine', t('clusters.jobs.page.scopeMine')], ['group', t('clusters.jobs.page.scopeGroup')],
  ['history', t('clusters.jobs.page.scopeHistory')], ['all', t('clusters.jobs.page.scopeAll')]] as const
const states = () => [['', t('clusters.jobs.page.anyState')],
  ...['RUNNING', 'PENDING', 'COMPLETED', 'FAILED', 'CANCELLED', 'TIMEOUT'].map((s) => [s, stateName(s)] as const)] as const

export function Jobs() {
  // const toast = useToast()  // Job composer (disabled for now)
  const { clusters, cluster, session, connected, setCluster, error: clustersError } = useActiveCluster()
  const params = usePageParams()  // from Usage: { cluster, user } shows that person's jobs
  const [scope, setScope] = useState<Scope>(params.user ? 'all' : 'mine')
  const [state, setState] = useState('')
  const [group, setGroup] = useState('')  // with My group: one of your groups, '' = all of them
  const [query, setQuery] = useState(params.user ?? '')
  useEffect(() => {
    if (params.cluster) setCluster(params.cluster)
    if (params.user) { setScope('all'); setQuery(params.user) }
  }, [params.cluster, params.user])  // eslint-disable-line react-hooks/exhaustive-deps
  const [sort, setSort] = useState<Sort>({ key: 'id', desc: true })
  // which columns are hidden (the Columns button), remembered on this computer
  const [hidden, setHidden] = useState(() => hiddenColumns(COLUMNS.map((c) => c.key)))
  const toggle = (key: Sort['key']) => { const next = toggled(hidden, key); setHidden(next); rememberHidden(next) }
  const [open, setOpen] = useState<Job | null>(null)
  const [cancel, setCancel] = useState<Job | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [cancelMany, setCancelMany] = useState(false)
  // const [compose, setCompose] = useState(false)  // Job composer (disabled for now)
  const lastGroups = useRef<string[]>([])  // kept while another view loads
  const bare = noSlurm(cluster, session)  // a server you added without Slurm: no jobs to read
  const { key, list, error, updated, loading, refresh } =
    useJobList(cluster?.id ?? '', scope, scope === 'group' ? group : '', connected && !bare)

  useEffect(() => setPicked(new Set()), [key])
  const chosen = (list?.jobs ?? []).filter((j) => j.cancellable && picked.has(j.job_id))  // gone ones drop out
  const shown = useMemo(() => sortJobs(filterJobs(list?.jobs ?? [], state, query), sort.key, sort.desc),
    [list, state, query, sort])

  if (clustersError) return <EmptyState icon={CircleAlert} title={t('clusters.jobs.page.couldNotLoadClusters')}
    text={clustersError} report />
  if (!clusters || !cluster) return <div className="grid h-full place-items-center"><Spinner size={24} /></div>

  const off = !connected || bare
  const groups = list?.groups ?? lastGroups.current
  if (list?.groups) lastGroups.current = list.groups
  const done = () => { setPicked(new Set()); refresh(true) }
  let body
  if (bare) body = <NoSlurm cluster={cluster} />
  else if (off) body = <NotConnected cluster={cluster} session={session} what="jobs" />
  else if (error) body = <EmptyState icon={CircleAlert} title={t('clusters.jobs.page.couldNotLoadJobs')} text={error}
    report />
  else if (!list) body = <SkeletonRows rows={6} height={44} />
  else if (!list.jobs.length) body = <EmptyState icon={ListChecks} title={t('clusters.jobs.page.noJobs')}
    text={t('clusters.jobs.page.noJobsText')} />
  else if (!shown.length) body = <EmptyState icon={Search} title={t('clusters.jobs.page.noMatching')}
    text={t('clusters.jobs.page.noMatchingText')} />
  else body = (
    // scrolls sideways itself, so the ⋮ column can stay pinned on the right
    <div className="overflow-x-auto">
      <JobTable jobs={shown} showUser={scope === 'all' || scope === 'group'} hidden={hidden} sort={sort} onSort={setSort}
        onOpen={setOpen} onCancel={setCancel} picked={picked} onPick={setPicked} />
    </div>
  )

  return (
    <div className="flex h-full flex-col">
      {/* pinned under the header: when the area around the page scrolled a little (owner, 2026-12-02, 0.2.7), the
          filters slid under the header; sticky keeps them in sight whatever scrolls it */}
      {!off && <div className="sticky top-0 z-20 flex shrink-0 items-center gap-2 bg-window px-4 py-3">
        <Select label={t('clusters.jobs.page.whichJobs')} value={scope} onChange={setScope} options={scopes()} />
        {scope === 'group' && groups.length > 1 && <Select label={t('clusters.jobs.page.group')} value={group}
          onChange={setGroup}
          options={[['', t('clusters.jobs.page.allMyGroups')], ...groups.map((g) => [g, g] as const)]} />}
        <Select label={t('clusters.jobs.page.state')} value={state} onChange={setState} options={states()} />
        <label className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-lg bg-soft px-3
          focus-within:ring-1 focus-within:ring-accent">
          <Search size={16} className="shrink-0 text-dim" />
          <input value={query} onChange={(e) => setQuery(e.target.value)}
            placeholder={t('clusters.jobs.page.search')}
            className="min-w-0 flex-1 bg-transparent outline-none placeholder:text-dim" />
        </label>
        <ColumnsMenu hidden={hidden} showUser={scope === 'all' || scope === 'group'} onToggle={toggle} />
        {loading ? <span className="grid size-9 shrink-0 place-items-center"><Spinner /></span>
          : <IconButton icon={RefreshCw} label={t('common.refresh')} onClick={() => refresh()} disabled={!connected} />}
        {/* Job composer (disabled for now):
        <Button kind="primary" onClick={() => setCompose(true)} title={t('clusters.jobs.composer.openTip')}
          aria-label={t('clusters.jobs.composer.newJob')}>
          <Plus size={16} />{t('clusters.jobs.composer.newJob')}
        </Button>
        */}
      </div>}
      {!off && chosen.length > 0 && <PickedBar chosen={chosen} onClear={() => setPicked(new Set())}
        onCancel={() => (chosen.length === 1 ? setCancel(chosen[0]) : setCancelMany(true))} />}
      <div className="@container min-h-0 flex-1 overflow-auto scheme-light-dark"><RunsSection />{body}</div>
      {!off && !error && <JobsFooter list={list} updated={updated} />}
      {open && <DetailsDialog cluster={cluster.id} job={open} onClose={() => setOpen(null)}
        onCancel={() => { setOpen(null); setCancel(open) }} />}
      {cancel && <CancelDialog cluster={cluster.id} job={cancel} appJob={list?.app_job ?? ''}
        onClose={() => setCancel(null)} onDone={done} />}
      {cancelMany && <CancelManyDialog cluster={cluster.id} jobs={chosen} appJob={list?.app_job ?? ''}
        onClose={() => setCancelMany(false)} onDone={done} />}
      {/* Job composer (disabled for now):
      {compose && <JobComposerDialog cluster={cluster} onClose={() => setCompose(false)}
        onSubmitted={(jobId) => { toast(t('clusters.jobs.composer.submitted', { id: jobId })); refresh(true) }} />}
      */}
    </div>
  )
}
