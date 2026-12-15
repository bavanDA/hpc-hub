// Continue (or Open again) on a dead tab: on the node the cluster has now, at once; else the real Get a node window,
// set to the size of the job that ended, its Bring back listing that tab with the others that died with the node.
import { tabWindow } from '../../app/windowNumber'
import type { Cluster } from '../../../types/clusters'
import { askMain } from '../window/ask'
import { openNodeWindow } from './askNode'
import { chatOf, CONTINUE } from './picks'
import { continueNow } from './run'
import type { DeadJob, KeptTab } from './types'

/** now: on the node there is (or the login node, for a session that ran there); window: a node is needed first. */
export function continueWay(kept: KeptTab, node: string): 'now' | 'window' {
  return node || !kept.node ? 'now' : 'window'
}

/** message: what an agent gets once its chat is back ("continue" after Continue, none after Open again).
 *  fresh: open the Get a node window to request a new node even when the cluster already has one. */
export function continueTab(id: string, cluster: Cluster | undefined, kept: KeptTab, job: DeadJob, node: string,
  again = false, fresh = false) {
  // a tab's own window has no Get a node window, and the session that takes over belongs to the main one's tab
  if (tabWindow) return void askMain({ what: 'continue', kept, job, node, again, ...(fresh ? { fresh: true } : {}) })
  const message = chatOf(kept.session) && !again ? CONTINUE : ''
  if (!fresh && continueWay(kept, node) === 'now') continueNow(id, kept.session, message)
  else if (cluster) openNodeWindow(cluster, job, kept.session, fresh)
}
