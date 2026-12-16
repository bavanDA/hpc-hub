// How busy a queue is, in words and a bar (LoadTab.tsx). 2026-12-12: OnDemand's System Status.
import type { BusyRow } from '../../types/usage'

type Store = Pick<Storage, 'getItem' | 'setItem'>
const local = (): Store | null => { try { return globalThis.localStorage ?? null } catch { return null } }  // quiet: no storage

/** The queues unticked in the tab's Queues list, per cluster (2026-12-12: "give an option that I can choose which
 * partitions I want to see"). The hidden ones are kept, so a queue added later shows by itself. */
export const QUEUES_KEY = 'hpc-hub.usage.hiddenQueues'
export function hiddenQueues(cluster: string, store: Store | null = local()): Set<string> {
  try {
    const raw = store?.getItem(`${QUEUES_KEY}.${cluster}`)
    const list: unknown = raw ? JSON.parse(raw) : []
    return new Set(Array.isArray(list) ? list.filter((q): q is string => typeof q === 'string') : [])
  } catch { return new Set() }  // quiet: no storage, or not this app's writing: every queue shows
}
export function rememberHiddenQueues(cluster: string, hidden: Set<string>, store: Store | null = local()): void {
  try { store?.setItem(`${QUEUES_KEY}.${cluster}`, JSON.stringify([...hidden])) } catch { /* quiet: blocked */ }
}
export function toggledQueue(hidden: Set<string>, queue: string): Set<string> {
  const next = new Set(hidden)
  if (!next.delete(queue)) next.add(queue)
  return next
}

/** No node of the queue is up (all offline): it has nothing to give, and says so rather than being full (review of
 * PR 12: it showed as a red "100% in use" card). */
export const noneUp = (r: Pick<BusyRow, 'total'>): boolean => r.total <= 0

/** Every node up is draining: its jobs run on, and it takes no new ones (Yale, 2026-12-16, a reboot was asked for). */
export const closed = (r: Pick<BusyRow, 'draining' | 'nodes_total'>): boolean =>
  r.nodes_total > 0 && (r.draining ?? 0) >= r.nodes_total

/** The share in use, 0 to 1; 0 for a queue with no node up (noneUp). */
export const share = (r: Pick<BusyRow, 'used' | 'total'>): number =>
  r.total > 0 ? Math.max(0, Math.min(1, r.used / r.total)) : 0

/** Nearly all taken: the bar turns dark (the text's colour); else it stays grey, black and white as Style E (2026-12-15, mockup A:
 * the red and green bars of the cards looked "so ugly"). */
export const hot = (s: number): boolean => s >= 0.9

export const percent = (s: number): number => Math.round(s * 100)
