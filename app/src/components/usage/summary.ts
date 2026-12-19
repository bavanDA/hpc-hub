import { t } from '../../i18n'
import type { Cluster } from '../../types'
import type { Account, Partition, StorageRow } from '../../types/usage'
import { rowKind } from '../files/placeWords'
import { n } from './format'

/** "Wulver (NJIT)" -> "Wulver" */
export const fullName = (c: Cluster) => c.name.split(' (')[0]

export const busiest = <T extends Account>(list: T[]): T | null =>
  list.reduce<T | null>((a, b) => (!a || b.used > a.used ? b : a), null)

/** 1463 of 2048 GB -> '1.4 of 2 TB'; small ones stay in GB. */
export function storageSize(r: StorageRow): string {
  const tb = (gb: number) => Number((gb / 1024).toFixed(1)).toString()
  const big = (gb: number) => Math.round(gb) >= 1000  // as n() shows it: 999.6 GB is 1 TB, never "1,000 GB"
  if (!r.quota) {
    return big(r.used) ? t('clusters.usage.summary.tbUsed', { used: tb(r.used) })
      : t('clusters.usage.summary.gbUsed', { used: n(r.used) })
  }
  return big(r.quota) ? t('clusters.usage.summary.tbOf', { used: tb(r.used), quota: tb(r.quota) })
    : t('clusters.usage.summary.gbOf', { used: n(r.used), quota: n(r.quota) })
}

/** "general 94% busy, 102 waiting": the up queue with the most jobs waiting, or quiet when none wait. */
export function queueText(parts: Partition[]): string {
  const top = parts.filter((p) => p.up).reduce<Partition | null>((b, p) => (!b || p.pending > b.pending ? p : b), null)
  if (!top || !top.pending) return t('clusters.usage.summary.quiet')
  const vars = { name: top.name, waiting: n(top.pending), busy: Math.round((100 * top.cpus_used) / (top.cpus_total || 1)) }
  return t(top.cpus_total ? 'clusters.usage.summary.busyWaiting' : 'clusters.usage.summary.waiting', vars)
}

/** Scratch rows without a stated purge get -1: files go, but nobody said when. */
export const purgeDays = (r: StorageRow): number => r.purged ?? (rowKind(r) === 'scratch' ? -1 : 0)
