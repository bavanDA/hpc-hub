// Which columns of the Jobs table are hidden (2026-12-12: "in the tab of jobs, we should be able to control what
// columns are shown, like checkbox"). Remembered on this computer, as the Settings page used last is
// (app/settingsPages.ts). The hidden ones are kept, not the shown ones, so a column added later shows by itself.
import type { SortKey } from './format'

export const KEY = 'hpc-hub.jobs.hiddenColumns'
/** The column that always shows: a row with no name is nothing to look at. */
export const ALWAYS: SortKey = 'name'

type Store = Pick<Storage, 'getItem' | 'setItem'>
const local = (): Store | null => { try { return globalThis.localStorage ?? null } catch { return null } }  // quiet: no storage

/** The columns hidden last time; none when nothing is remembered or the storage is blocked. */
export function hiddenColumns(known: readonly SortKey[], store: Store | null = local()): Set<SortKey> {
  try {
    const raw = store?.getItem(KEY)
    const list: unknown = raw ? JSON.parse(raw) : []
    return new Set(Array.isArray(list) ? list.filter((k): k is SortKey => known.includes(k) && k !== ALWAYS) : [])
  } catch { return new Set() }  // quiet: no storage, or not this app's writing: every column shows
}

export function rememberHidden(hidden: Set<SortKey>, store: Store | null = local()): void {
  try { store?.setItem(KEY, JSON.stringify([...hidden])) } catch { /* quiet: blocked: every column shows next time */ }
}

/** The set with one column shown or hidden; the one that always shows stays. */
export function toggled(hidden: Set<SortKey>, key: SortKey): Set<SortKey> {
  const next = new Set(hidden)
  if (key === ALWAYS) return next
  if (!next.delete(key)) next.add(key)
  return next
}
