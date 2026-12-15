// The question a request for a new node asks while HPC Hub's own node still runs (freshNode.ts).
import { t } from '../../i18n'
import { ConfirmDialog } from '../e/ConfirmDialog'

/** The question. onClose: it is answered (any button); onCancel: Cancel, or the window closed. */
export function StillRunning({ node, onGive, onKeep, onCancel, onClose }: { node: string; onGive: () => void
  onKeep: () => void; onCancel: () => void; onClose: () => void }) {
  return <ConfirmDialog title={t('terminals.bringBack.card.stillRunning.title', { node })}
    text={<p>{t('terminals.bringBack.card.stillRunning.text')}</p>}
    cancel={t('common.cancel')} keep={t('terminals.bringBack.card.stillRunning.keep', { node })}
    confirm={t('terminals.bringBack.card.stillRunning.giveBack', { node })}
    onCancel={onCancel} onKeep={onKeep} onConfirm={onGive} onClose={onClose} />
}
