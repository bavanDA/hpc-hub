import { t } from '../../i18n'
import type { Transfer } from '../../types/files'
import type { How } from './PasteDialog'

/** What a copy copies: the backend says it; an older one only has it at the start of the title ("results: ..."). */
export const copiedName = (x: Pick<Transfer, 'name' | 'title'>) => x.name || x.title.split(':')[0]

export const finishedMessage = (x: Transfer) =>
  x.error ? (x.cancelled ? x.note || t('code.files.copy.cancelled') : t('code.files.copy.failed', { error: x.error }))
    : x.note || t('code.files.copy.done', { name: copiedName(x) })

export const startedMessage = (sameCluster: boolean, how: How, name: string) =>
  sameCluster ? t('code.files.copy.copying', { name }) : how === 'globus' ? t('code.files.copy.sentToGlobus')
    : t('code.files.copy.copyingBelow')
