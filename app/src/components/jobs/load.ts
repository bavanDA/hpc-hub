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
