import { ListFilter } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t, tn } from '../../i18n'
import type { Busy, BusyRow } from '../../types/usage'
import { PickMenu } from '../ui/PickMenu'
import { Pill } from '../ui/Pill'
import { hiddenQueues, noneUp, percent, rememberHiddenQueues, share, toggledQueue, tone } from './busy'

const BAR: Record<ReturnType<typeof tone>, string> = { ok: 'bg-ok-dot', warn: 'bg-warn-dot', bad: 'bg-bad-dot' }

/** Usage's Queues tab: the jobs running and waiting on the cluster, and a card per queue (a GPU queue: per GPU
 * type) with its cores or GPUs in use, its nodes and its jobs, as OnDemand's System Status (2026-12-12: "there is
 * a part for showing how much the system is busy by showing the busyness of different partitions"; "maybe it is
 * better to add it to Usage tab? because Jobs list can be very long"). The Queues list picks the queues shown. */
export function LoadTab({ cluster, busy, error }: { cluster: string; busy: Busy | null; error: string }) {
  const [hidden, setHidden] = useState(() => hiddenQueues(cluster))
  useEffect(() => setHidden(hiddenQueues(cluster)), [cluster])
  const toggle = (q: string) => { const next = toggledQueue(hidden, q); setHidden(next); rememberHiddenQueues(cluster, next) }
  const queues = [...new Set((busy?.rows ?? []).map((r) => r.queue))]
  const rows = (busy?.rows ?? []).filter((r) => !hidden.has(r.queue))
  const note = error ? t('clusters.usage.load.couldNotLoad', { error }) : !busy ? t('common.loading')
    : `${tn('clusters.usage.load.running', busy.running)} · ${tn('clusters.usage.load.waiting', busy.pending)}`
  return (
    <section className="flex flex-col gap-1.5">
      <div className="flex min-h-9 items-center gap-2 px-4">
        <p className="flex-1 text-sm text-dim">{note}</p>
        {queues.length > 0 && <PickMenu icon={ListFilter} label={t('clusters.usage.load.queues')}
          note={t('clusters.usage.load.queuesNote')} items={queues.map((q) => ({ key: q, title: q }))}
          hidden={hidden} onToggle={toggle} />}
      </div>
      {busy && !busy.rows.length && !error && <p className="px-4 text-sm text-dim">{t('clusters.usage.load.nothing')}</p>}
      {busy && busy.rows.length > 0 && !rows.length && (
        <p className="px-4 text-sm text-dim">{t('clusters.usage.load.allHidden')}</p>)}
      {rows.length > 0 && (
        <div className="grid grid-cols-1 gap-3 px-4 sm:grid-cols-2">
          {rows.map((r) => <QueueCard key={`${r.queue}|${r.gpu}`} row={r} />)}
        </div>
      )}
    </section>
  )
}

function QueueCard({ row: r }: { row: BusyRow }) {
  const s = share(r)
  const out = noneUp(r)  // every node offline: down, not full
  const unit = t(`clusters.usage.load.unit.${r.unit}`)
  return (
    <div className="rounded-xl border border-line bg-card px-4 py-3">
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate font-semibold">{r.queue}
          {r.gpu && <span className="ml-1.5 font-normal text-dim">{r.gpu}</span>}</span>
        <Pill kind={r.up && !out ? 'ok' : 'bad'}>
          {r.up && !out ? t('clusters.usage.load.up') : t('clusters.usage.load.down')}</Pill>
      </div>
      <p className="pt-0.5 text-sm">
        <b className="font-semibold">{r.used.toLocaleString()}</b> / <b className="font-semibold">{r.total.toLocaleString()}</b>
        {' '}{t('clusters.usage.load.inUse', { unit })}
        <span className="text-dim"> ({t('clusters.usage.load.available', { n: Math.max(0, r.total - r.used).toLocaleString() })})</span>
      </p>
      <div role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent(s)}
        aria-label={t('clusters.usage.load.meter', { queue: r.gpu ? `${r.queue} ${r.gpu}` : r.queue })}
        className="my-1.5 h-2 overflow-hidden rounded-full bg-pill">
        {!out && <div className={`h-full rounded-full transition-[width] duration-220 ${BAR[tone(s)]}`}
          style={{ width: `${s * 100}%` }} />}
      </div>
      <p className="flex justify-between gap-3 text-sm text-dim">
        <span>{out ? t('clusters.usage.load.noneUp') : t('clusters.usage.load.utilization', { percent: percent(s) })}</span>
        <span>{t('clusters.usage.load.nodes', { used: r.nodes_used, total: r.nodes_total })}
          {r.offline > 0 && <>, {tn('clusters.usage.load.offline', r.offline)}</>}</span>
      </p>
      <p className="text-sm text-dim">
        {t('clusters.usage.load.jobs', { running: r.running.toLocaleString(), waiting: r.pending.toLocaleString() })}</p>
    </div>
  )
}
