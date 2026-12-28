import { t } from '../../i18n'
import type { Cluster, Session } from '../../types/clusters'

/** The connection was lost (the laptop slept, the network changed): not a failed sign-in, nothing to report.
 * The card's detail is session.py's LOST (backend.connect.lost), put into the app's language as it arrived (rpc.ts),
 * so it is compared with that text in the same language, never with the English. */
export function dropped(s: Session | undefined): boolean {
  return s?.state === 'Error' && s.detail === t('backend.connect.lost')
}

/** Why the connection was lost ("" when it isn't, or when the backend doesn't know). */
export function lostWhy(s: Session): string {
  return dropped(s) ? s.lost_why ?? '' : ''
}

/** What pressing Reconnect on a dropped cluster will ask: HPC Hub never signs in again by itself when that asks
 * (api/reconnect.py), so the card says it before you press. */
export function reconnectStep(c: Pick<Cluster, 'second_factor'>): string {
  return t(c.second_factor === 'code' ? 'clusters.notConnected.stepCode' : 'clusters.notConnected.stepDuo')
}
