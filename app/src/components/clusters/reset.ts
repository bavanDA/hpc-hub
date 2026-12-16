// Reset… on a cluster's card (⋮): its menu item, and what it does once asked (ResetDialog). A server you added has
// Remove server instead (it has no shipped settings to go back to).
import { RotateCcw } from 'lucide-react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Cluster } from '../../types/clusters'
import type { MenuItem } from '../projects/Menu'
import { shortName } from './loginCopy'
import { isServer } from './server'
import { putCluster } from './store'

/** The card's ⋮ item: none for a server you added. */
export function resetItems(c: Cluster, onPick: () => void): MenuItem[] {
  return isServer(c) ? [] : [{ label: t('clusters.card.reset'), icon: RotateCcw, danger: true, onClick: onPick }]
}

/** Disconnect, forget the saved sign-in and put the shipped settings back (the backend's clusters.reset); the card
 *  gets the settings it answers. A refusal or failure is said, and nothing more happens. */
export function resetCluster(c: Cluster, say: (text: string) => void): Promise<void> {
  return call<Cluster>('clusters.reset', { cluster: c.id })
    .then((got) => { putCluster(got); say(t('clusters.card.resetDone', { name: shortName(c) })) })
    .catch((e: Error) => say(e.message))
}
