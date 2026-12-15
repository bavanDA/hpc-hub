// Request new node while HPC Hub's own node still runs (owner, 2026-12-15): asked for a new node, that one ran on,
// using SUs, and the app no longer followed it. So the Get a node window asks first (StillRunning): give it back, or
// keep it too. Only the session's own node (owned: the job HPC Hub asked for and follows), never a job you started.
import { t } from '../../i18n'
import type { Session } from '../../types/clusters'
import type { useToast } from '../useToast'

export type Live = { node: string; job: string }
export type NodeChoice = 'give' | 'keep'

/** HPC Hub's own node on the cluster while it runs: what a request for a new node asks about first. null: none
 *  (no node, or a job of yours it only borrowed), no question. */
export function ownLiveNode(s: Session | undefined): Live | null {
  return s?.connected && s.owned && s.node && s.job ? { node: s.node, job: s.job } : null
}

/** What clusters.request_node gets besides the size. fresh: a new node beside the one there is; Give back names
 *  that job, which alone is ended first. */
export function freshArgs(fresh: boolean, live: Live | null, choice: NodeChoice | null): Record<string, unknown> {
  if (!fresh) return {}
  return live && choice === 'give' ? { fresh: true, give_back: live.job } : { fresh: true }
}

/** After the request went in: Keep says the old node runs on, and where to end it. */
export function afterRequest(live: Live | null, choice: NodeChoice | null, toast: ReturnType<typeof useToast>) {
  if (live && choice === 'keep') toast(t('terminals.bringBack.card.stillRunning.kept', { node: live.node }))
}
