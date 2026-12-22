// The usage numbers last read on each cluster, one part per agent, kept while the app is open: the card shows them at
// once in any chat, and each agent's part is read by itself, so a slow or hung one never holds the others up.
import { useSyncExternalStore } from 'react'

import { call } from '../../rpc'

export type UsageWindow = { label: string; left: number; resets_at: number; reset_since: boolean }
export type AgentUsage = {
  id: string
  name: string
  plan: string
  as_of: number
  stale?: boolean  // asked for now, but only its saved numbers came
  no_limits?: boolean  // it answered that there are none: an API key, not a plan
  since?: number  // when its sign-in was last written
  windows: UsageWindow[]
  untouched: string[]
}
export type UsageReport = { agents: AgentUsage[]; failed?: string[] }
/** One agent's part. card: null once read when it isn't used on the cluster; failed: the last try to read its saved
 *  numbers, or to ask it now, got nothing. */
export type Part = { card: AgentUsage | null; read: boolean; busy: number; failed: '' | 'saved' | 'now' }
type Parts = Record<string, Part>

const NONE: Part = { card: null, read: false, busy: 0, failed: '' }
const EMPTY: Parts = {}
const all = new Map<string, Parts>()
const running = new Map<string, Promise<void>>()
const listeners = new Set<() => void>()

export const partOf = (parts: Parts, id: string): Part => parts[id] ?? NONE

function change(cluster: string, id: string, next: (p: Part) => Part) {
  const parts = all.get(cluster) ?? EMPTY
  all.set(cluster, { ...parts, [id]: next(partOf(parts, id)) })
  listeners.forEach((fn) => fn())
}

/** Numbers read later replace earlier ones, never the other way round (a saved copy can be older than what is shown).
 *  live: an answer given just now; it wins whatever its time (the cluster's clock may have been set right).
 *  A sign-in written since then goes with them (a renewed token or another account: the card says so if asking fails). */
const newer = (old: AgentUsage | null, got: AgentUsage | null, live: boolean) =>
  old && got && ((!live && got.as_of < old.as_of) || (got.no_limits && !got.windows.length && old.windows.length > 0
    && (got.since ?? 0) <= old.as_of)) ? { ...old, since: got.since } : got

/** Read one agent's part. fresh: its own program is asked now. The same read never runs twice at once. */
export function readUsage(cluster: string, id: string, fresh: boolean): Promise<void> {
  const key = `${cluster}\n${id}\n${fresh}`
  const now = running.get(key)
  if (now) return now
  change(cluster, id, (p) => ({ ...p, busy: p.busy + 1 }))
  const run = call<UsageReport>('chat.agent_usage', { cluster, fresh, agent: id }).then((r) => {
    if (r.failed?.includes(id)) throw new Error(id)
    const got = r.agents.find((a) => a.id === id) ?? null
    change(cluster, id, (p) => ({ ...p, read: true, card: newer(p.card, got, fresh && !got?.stale),
      failed: fresh ? (got?.stale ? 'now' : '') : p.failed === 'now' ? 'now' : '' }))
  }).catch(() => change(cluster, id, (p) => ({ ...p, failed: fresh ? 'now' : p.failed || 'saved' })))  // quiet: the card says it
    .finally(() => { running.delete(key); change(cluster, id, (p) => ({ ...p, busy: p.busy - 1 })) })
  running.set(key, run)
  return run
}

/** Every agent's part, asked now; the saved numbers too for one that has none to show yet. Cursor has only saved
 *  ones, and Antigravity's program gives both, so those two are read once. */
export function readAll(cluster: string, ids: string[]) {
  for (const id of ids) {
    if (id === 'cursor' || (id !== 'agy' && !partOf(all.get(cluster) ?? EMPTY, id).card)) void readUsage(cluster, id, false)
    if (id !== 'cursor') void readUsage(cluster, id, true)
  }
}

export const usageOf = (cluster: string): Parts => all.get(cluster) ?? EMPTY

export function useUsage(cluster: string): Parts {
  return useSyncExternalStore((fn) => { listeners.add(fn); return () => { listeners.delete(fn) } },
    () => usageOf(cluster), () => usageOf(cluster))
}

/** For tests: nothing read yet. */
export function forgetUsage() { all.clear(); running.clear() }
