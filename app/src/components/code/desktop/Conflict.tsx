import { t } from '../../../i18n'
import { AlertDialog } from '../../ui/AlertDialog'
import { Button } from '../../ui/Button'
import { Dialog } from '../../ui/Dialog'

/** A save found another version on the cluster: Compare, take theirs, or save yours over it. gone: it found no file,
 *  so there is only yours. Closing keeps editing. */
export function ConflictDialog({ name, cluster, gone, onCompare, onTheirs, onMine, onClose }: { name: string
  cluster: string; gone: boolean; onCompare: () => void; onTheirs: () => void; onMine: () => void; onClose: () => void }) {
  return (
    <Dialog title={gone ? t('code.save.goneFrom', { name, cluster }) : t('code.save.changedOn', { name, cluster })}
      onClose={onClose} width={460} actions={<>
        {gone ? <Button onClick={onClose}>{t('code.save.keepEditing')}</Button> : <>
          <Button onClick={onCompare}>{t('code.save.compare')}</Button>
          <Button onClick={onTheirs}>{t('code.save.useTheirs', { cluster })}</Button>
        </>}
        <Button onClick={onMine}>{t('code.save.saveMine')}</Button>
      </>}>
      <p className="text-dim">{gone ? t('code.save.goneNote') : t('code.save.conflictNote')}</p>
    </Dialog>
  )
}

/** Asks before your edits are thrown away for the cluster's version. */
export function TheirsDialog({ name, cluster, onTheirs, onClose }:
  { name: string; cluster: string; onTheirs: () => void; onClose: () => void }) {
  return (
    <AlertDialog title={t('code.save.throwAway', { name })} keep={t('code.save.keepEditing')}
      act={t('code.save.useTheirs', { cluster })} onClose={onClose} onAct={onTheirs}>
      {t('code.save.backTo', { cluster })}</AlertDialog>
  )
}
