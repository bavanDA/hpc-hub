import { ChevronDown, ChevronRight, ListFilter, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'

import { useCall } from '../../hooks'
import { t, tn } from '../../i18n'
import { call } from '../../rpc'
import type { Load, LoadRow } from '../../types/jobs'
import { IconButton } from '../ui/IconButton'
import { Pill } from '../ui/Pill'
import { Spinner } from '../ui/Spinner'
import { hiddenQueues, loadOpen, percent, rememberHiddenQueues, rememberLoadOpen, share, toggledQueue, tone } from './load'
import { PickMenu } from './PickMenu'

const REFRESH_MS = 60_000  // the backend reads every node: a minute between looks (jobs.load keeps it as long)
const BAR: Record<ReturnType<typeof tone>, string> = { ok: 'bg-ok-dot', warn: 'bg-warn-dot', bad: 'bg-bad-dot' }

/** How busy the cluster is, under the Jobs list (2026-12-12: "put how busy the cluster below the list of my
 * job"): the jobs running and waiting, and a bar per queue (a GPU queue: per GPU type) with its cores or GPUs in
 * use and its nodes. As OnDemand's System Status (2026-12-12: "there is a part for showing how much the system is
 * busy by showing the busyness of different partitions"). The Queues list picks the queues shown. */
export function LoadSection({ cluster }: { cluster: string }) {
  const { data, error, loading, reload } = useCall<Load>('jobs.load', { cluster })
  const [open, setOpen] = useState(() => loadOpen())
  const toggle = () => { setOpen(!open); rememberLoadOpen(!open) }
  const [hidden, setHidden] = useState(() => hiddenQueues(cluster))
  useEffect(() => setHidden(hiddenQueues(cluster)), [cluster])
  const toggleQueue = (q: string) => { const next = toggledQueue(hidden, q); setHidden(next); rememberHiddenQueues(cluster, next) }
  const queues = [...new Set((data?.rows ?? []).map((r) => r.partition))]
  const rows = (data?.rows ?? []).filter((r) => !hidden.has(r.partition))
  useEffect(() => {
    const timer = setInterval(() => document.visibilityState === 'visible' && reload(), REFRESH_MS)
    return () => clearInterval(timer)
  }, [reload])
  return (
    <section className="px-4 pt-1 pb-3" aria-label={t('clusters.jobs.load.title')}>
      <div className="flex items-center gap-2 pb-1">
        <button type="button" onClick={toggle} aria-expanded={open}
          className="flex h-9 flex-1 items-center gap-1 text-left text-xs font-semibold tracking-wide text-dim uppercase hover:text-text">
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          {t('clusters.jobs.load.title')}
          {data && <span className="ml-2 font-normal normal-case tracking-normal">
            {tn('clusters.jobs.load.running', data.running)} · {tn('clusters.jobs.load.waiting', data.pending)}</span>}
        </button>
        {open && queues.length > 0 && <PickMenu icon={ListFilter} label={t('clusters.jobs.load.queues')}
          note={t('clusters.jobs.load.queuesNote')} items={queues.map((q) => ({ key: q, title: q }))}
          hidden={hidden} onToggle={toggleQueue} />}
        {loading ? <span className="grid size-9 place-items-center"><Spinner /></span>
          : <IconButton icon={RefreshCw} label={t('clusters.jobs.load.refresh')}
            onClick={() => void callFresh(cluster).then(reload)} />}
      </div>
      {open && error && <p className="pb-2 text-sm text-bad">{t('clusters.jobs.load.couldNotRead', { error })}</p>}
      {open && data && !data.rows.length && !error && <p className="pb-2 text-sm text-dim">{t('clusters.jobs.load.nothing')}</p>}
      {open && data && data.rows.length > 0 && !rows.length && (
        <p className="pb-2 text-sm text-dim">{t('clusters.jobs.load.allHidden')}</p>)}
      {open && rows.length > 0 && (
        <div className="grid gap-x-6 gap-y-3 @min-[900px]:grid-cols-2 @min-[1400px]:grid-cols-3">
          {rows.map((r) => <QueueRow key={`${r.partition}|${r.gpu}`} row={r} />)}
        </div>
      )}
    </section>
  )
}

/** The refresh button reads now, not the copy the backend kept (jobs.load fresh). */
const callFresh = (cluster: string) =>
  call('jobs.load', { cluster, fresh: true }).catch(() => undefined)  // quiet: reload() shows the failure

function QueueRow({ row: r }: { row: LoadRow }) {
  const s = share(r)
  const unit = t(`clusters.jobs.load.unit.${r.unit}`)
  return (
    <div className="rounded-xl border border-line bg-card px-4 py-3">
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate font-semibold">{r.partition}
          {r.gpu && <span className="ml-1.5 font-normal text-dim">{r.gpu}</span>}</span>
        <Pill kind={r.up ? 'ok' : 'bad'}>{r.up ? t('clusters.jobs.load.up') : t('clusters.jobs.load.down')}</Pill>
      </div>
      <p className="pt-0.5 text-sm">
        <b className="font-semibold">{r.used.toLocaleString()}</b> / <b className="font-semibold">{r.total.toLocaleString()}</b>
        {' '}{t('clusters.jobs.load.inUse', { unit })}
        <span className="text-dim"> ({t('clusters.jobs.load.available', { n: Math.max(0, r.total - r.used).toLocaleString() })})</span>
      </p>
      <div role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent(s)}
        aria-label={t('clusters.jobs.load.meter', { queue: r.gpu ? `${r.partition} ${r.gpu}` : r.partition })}
        className="my-1.5 h-2 overflow-hidden rounded-full bg-pill">
        <div className={`h-full rounded-full transition-[width] duration-220 ${BAR[tone(s)]}`} style={{ width: `${s * 100}%` }} />
      </div>
      <p className="flex justify-between gap-3 text-sm text-dim">
        <span>{t('clusters.jobs.load.utilization', { percent: percent(s) })}</span>
        <span>{t('clusters.jobs.load.nodes', { used: r.nodes_used, total: r.nodes_total })}
          {r.offline > 0 && <>, {tn('clusters.jobs.load.offline', r.offline)}</>}</span>
      </p>
    </div>
  )
}
