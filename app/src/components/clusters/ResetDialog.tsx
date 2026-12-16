// Reset… on a cluster's card (⋮): what it does, asked first (reset.ts does it).
import { t } from '../../i18n'
import type { Cluster } from '../../types/clusters'
import { ConfirmDialog } from '../e/ConfirmDialog'
import { shortName } from './loginCopy'

/** The question: what happens, what stays. */
export function ResetDialog({ cluster: c, onReset, onClose }:
  { cluster: Cluster; onReset: () => void; onClose: () => void }) {
  const name = shortName(c)
  return <ConfirmDialog danger title={t('clusters.card.resetTitle', { name })} keep={t('clusters.card.keepIt')}
    confirm={t('clusters.card.resetConfirm')} onConfirm={onReset} onClose={onClose}
    text={<>
      <p>{t('clusters.card.resetDisconnects')}</p>
      <p>{t('clusters.card.resetForgets', { name })}</p>
      <p>{t('clusters.card.resetDefaults')}</p>
      <p>{t('clusters.card.resetKeeps')}</p>
    </>} />
}
