// The Get a node window opened from a dead tab (Continue, Open again): set to the size of the job that ended, listing
// what Bring back offers and that tab. The Terminals page (and the phone's) shows it (NodeWindowHost).
import { useSyncExternalStore } from 'react'

import type { Cluster, Profile } from '../../../types/clusters'
import { endedSize } from './picks'
import type { DeadJob } from './types'

export type NodeWindow = { cluster: Cluster; also: string; fresh?: boolean }

let open: NodeWindow | null = null
const subs = new Set<() => void>()

const set = (w: NodeWindow | null) => { open = w; subs.forEach((fn) => fn()) }

/** The window for a dead tab: the cluster as the window takes it, its size the ended job's. */
export function windowFor(cluster: Cluster, job: DeadJob, session: string, fresh = false): NodeWindow {
  const profile: Profile = endedSize(job, { ...cluster.profile, account: cluster.profile.account ?? '',
    qos: cluster.profile.qos ?? '' })
  return { cluster: { ...cluster, profile }, also: session, ...(fresh ? { fresh: true } : {}) }
}

export const openNodeWindow = (cluster: Cluster, job: DeadJob, session: string, fresh = false) =>
  set(windowFor(cluster, job, session, fresh))

export const closeNodeWindow = () => set(null)

export const nodeWindowNow = () => open

export function useNodeWindow(): NodeWindow | null {
  return useSyncExternalStore((fn) => { subs.add(fn); return () => { subs.delete(fn) } }, () => open)
}
