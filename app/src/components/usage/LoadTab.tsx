import { ListFilter } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t, tn } from '../../i18n'
import type { Busy, BusyRow } from '../../types/usage'
import { PickMenu } from '../ui/PickMenu'
import { Pill } from '../ui/Pill'
import { closed, hiddenQueues, hot, noneUp, percent, rememberHiddenQueues, share, toggledQueue } from './busy'

/** Usage's Queues tab: the jobs running and waiting on the cluster, and a table with a line per queue (a GPU queue:
 * per GPU type) with its cores or GPUs in use, its nodes and its jobs, as OnDemand's System Status (2026-12-12: "there is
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
    <section className="flex min-h-0 flex-1 flex-col gap-1.5">
      <div className="flex min-h-9 shrink-0 items-center gap-2 px-4">
        <p className="flex-1 text-sm text-dim">{note}</p>
        {queues.length > 0 && <PickMenu icon={ListFilter} label={t('clusters.usage.load.queues')}
          note={t('clusters.usage.load.queuesNote')} items={queues.map((q) => ({ key: q, title: q }))}
          hidden={hidden} onToggle={toggle} />}
      </div>
      {busy && !busy.rows.length && !error && <p className="px-4 text-sm text-dim">{t('clusters.usage.load.nothing')}</p>}
      {busy && busy.rows.length > 0 && !rows.length && (
        <p className="px-4 text-sm text-dim">{t('clusters.usage.load.allHidden')}</p>)}
      {rows.length > 0 && (
        <div className="min-h-0 flex-1 overflow-auto border-y border-line scheme-light-dark">
          <table className="w-full border-collapse text-base tabular-nums">
            <thead className="sticky top-0 z-10 bg-window">
              <tr className="border-b border-line text-left text-xs whitespace-nowrap text-dim">
                <th className="py-2.5 pr-2 pl-4 font-semibold">{t('clusters.usage.load.queue')}</th>
                <th className={`${HEAD} w-[24%]`}>{t('clusters.usage.load.inUseHead')}</th>
                <th className={`${HEAD} text-right`}>{t('clusters.usage.load.usedHead')}</th>
                <th className={`${HEAD} text-right`}>{t('clusters.usage.load.freeHead')}</th>
                <th className={HEAD}>{t('clusters.usage.load.nodesHead')}</th>
                <th className="pr-4 pl-2 text-right font-semibold">{t('clusters.usage.load.jobsHead')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => <QueueRow key={`${r.queue}|${r.gpu}`} row={r}
                first={i === 0 || rows[i - 1].queue !== r.queue} />)}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

const HEAD = 'px-2 font-semibold'
const CELL = 'px-2 py-2 whitespace-nowrap'

/** One line of the table: a queue's first line names it and carries its jobs; a GPU queue's other GPU types follow
 * under it, set in, without the jobs again (2026-12-15: the cards said every GPU type's jobs again, "so ugly";
 * mockup A of hpc-hub-review/mockups/queues-tab.html). */
function QueueRow({ row: r, first }: { row: BusyRow; first: boolean }) {
  const s = share(r)
  const down = !r.up || noneUp(r)  // every node offline: down, not full
  const unit = t(`clusters.usage.load.unit.${r.unit}`)
  const label = t('clusters.usage.load.meter', { queue: r.gpu ? `${r.queue} ${r.gpu}` : r.queue })
  return (
    <tr className={`${first ? 'border-t border-line first:border-0' : ''} ${down ? 'text-faint' : ''}`}>
      <td className={`py-2 pr-2 whitespace-nowrap ${first ? 'pl-4' : 'pl-8 text-dim'}`}>
        {first ? <><span className="font-semibold">{r.queue}</span>
          {r.gpu && <span className="ml-1.5 text-dim">{r.gpu}</span>}</> : r.gpu}
        {!down && closed(r) && <span className="ml-2"><Pill kind="dim">{t('clusters.usage.load.noNewJobs')}</Pill></span>}
      </td>
      <td className={CELL}>
        {down ? <Pill kind="bad">{t('clusters.usage.load.down')}</Pill> : (
          <div className="flex items-center gap-3">
            <div role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent(s)} aria-label={label}
              className="h-1.5 min-w-20 flex-1 overflow-hidden rounded-full bg-pill">
              <div className={`h-full rounded-full transition-[width] duration-220 ${hot(s) ? 'bg-text' : 'bg-dim'}`}
                style={{ width: `${s * 100}%` }} />
            </div>
            <span className="w-10 text-right">{percent(s)}%</span>
          </div>
        )}
      </td>
      <td className={`${CELL} text-right`}>{down ? t('clusters.usage.load.noneUp')
        : t('clusters.usage.load.used', { used: r.used.toLocaleString(), total: r.total.toLocaleString(), unit })}</td>
      <td className={`${CELL} text-right`}>{down ? '' : Math.max(0, r.total - r.used).toLocaleString()}</td>
      <td className={`${CELL} text-dim`}>
        {down ? (r.offline > 0 ? tn('clusters.usage.load.offline', r.offline) : '') : <>
          {t('clusters.usage.load.nodes', { used: r.nodes_used, total: r.nodes_total })}
          {r.draining > 0 && <> · {tn('clusters.usage.load.draining', r.draining)}</>}
          {r.offline > 0 && <> · {tn('clusters.usage.load.offline', r.offline)}</>}</>}
      </td>
      <td className="py-2 pr-4 pl-2 text-right whitespace-nowrap text-dim">{first
        ? t('clusters.usage.load.jobs', { running: r.running.toLocaleString(), waiting: r.pending.toLocaleString() }) : ''}</td>
    </tr>
  )
}
