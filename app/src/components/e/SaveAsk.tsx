// Closing or leaving with changes not saved (a cluster's settings, Agent permissions): the usual three answers.
import { t } from '../../i18n'
import { ConfirmDialog } from './ConfirmDialog'

/** Save (onSave: saveThen, so a failed save stays where you were), Don't save (onDiscard: goes on without the
 *  changes), Cancel or the window's X (onClose only: you stay). Dialog: the phone's ConfirmDialog, with Back. */
export function SaveAsk({ onSave, onDiscard, onClose, Dialog = ConfirmDialog }: {
  onSave: () => void; onDiscard: () => void; onClose: () => void; Dialog?: typeof ConfirmDialog
}) {
  return <Dialog title={t('common.saveAsk')} cancel={t('common.cancel')} keep={t('common.dontSave')}
    confirm={t('common.save')} onKeep={onDiscard} onConfirm={onSave} onClose={onClose} />
}
