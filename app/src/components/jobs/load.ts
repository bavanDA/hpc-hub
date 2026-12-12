// How busy a queue is, in words and a bar (LoadSection.tsx). 2026-12-12: OnDemand's System Status.
import type { LoadRow } from '../../types/jobs'

export const KEY = 'hpc-hub.jobs.loadOpen'
type Store = Pick<Storage, 'getItem' | 'setItem'>
const local = (): Store | null => { try { return globalThis.localStorage ?? null } catch { return null } }  // quiet: no storage

/** Whether the panel is open: open until closed, remembered on this computer. */
export function loadOpen(store: Store | null = local()): boolean {
  try { return store?.getItem(KEY) !== 'closed' } catch { return true }  // quiet: no storage: open
}
export function rememberLoadOpen(open: boolean, store: Store | null = local()): void {
  try { store?.setItem(KEY, open ? 'open' : 'closed') } catch { /* quiet: blocked: open next time */ }
}

/** The queues unticked in the panel's Queues list, per cluster (2026-12-12: "give an option that I can choose which
 * partitions I want to see"). The hidden ones are kept, so a queue added later shows by itself. */
export const QUEUES_KEY = 'hpc-hub.jobs.hiddenQueues'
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

/** The share in use, 0 to 1; a queue with nothing to give counts as full. */
export const share = (r: Pick<LoadRow, 'used' | 'total'>): number =>
  r.total > 0 ? Math.max(0, Math.min(1, r.used / r.total)) : 1

/** Green with room, amber when most is taken, red when (nearly) all is. */
export function tone(s: number): 'ok' | 'warn' | 'bad' {
  if (s >= 0.95) return 'bad'
  if (s >= 0.7) return 'warn'
  return 'ok'
}

export const percent = (s: number): number => Math.round(s * 100)
