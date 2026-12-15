import { t } from '../../i18n'
import type { Transfer } from '../../types/files'
import { size } from './format'

export function line(x: Transfer): string {
  if (x.status) return x.status
  if (x.total > 0) {
    const pct = Math.min(100, Math.round((x.done / x.total) * 100))
    return t('code.files.transfer.progressPct', { pct, done: size(x.done), total: size(x.total) })
  }
  return t('code.files.transfer.progress', { done: size(x.done), total: '?' })
}
