import type { ReactNode } from 'react'

import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { OpenedFile } from '../../../types/code'
import { useToast } from '../../useToast'
import { combine } from '../combine'
import { getFile, isDirty, putMerged, reloadFile, saveFile, type OpenFile } from '../store'
import { CompareDialog } from './Compare'
import { ConflictDialog, TheirsDialog } from './Conflict'

/** Saving the current file, and what to do when the cluster's copy changed under it. */
export function useSave({ current, name, dropBanner, setDialog, close }: {
  current: string | null; name: (cluster: string) => string; dropBanner: (key: string) => void
  setDialog: (d: ReactNode) => void; close: () => void
}) {
  const toast = useToast()

  /** over: the version on the cluster you chose to replace (store.ts). */
  async function save(over?: string): Promise<boolean> {
    const f = current ? getFile(current) : null
    if (!f || (!isDirty(f) && over === undefined)) return true
    const r = await saveFile(f.key, over)
    if (r.saved) { dropBanner(f.key); return true }
    if (r.conflict) conflict(f, r.sha)
    else toast(t('code.save.couldNotSave', { name: f.name, error: r.error }), { kind: 'error' })
    return false
  }

  const compare = async (f: OpenFile, after: 'merge' | 'keep') => {
    try {
      const theirs = await call<OpenedFile>('code.open', { cluster: f.cluster, path: f.path })
      const now = getFile(f.key)  // with what you typed since the save that asked
      if (!now) return
      setDialog(<CompareDialog title={t('code.save.compareTitle', { name: f.name })} path={f.path} base={theirs.text}
        mine={combine(now.saved, now.text, theirs.text)} note={t('code.save.compareNote')}
        useLabel={after === 'merge' ? t('code.save.useThis') : t('code.save.useThisAndSave')} onClose={close}
        onUse={async (text) => {
          putMerged(f.key, text, theirs)  // on the version you compared with: a newer one is a question again
          dropBanner(f.key)
          if (after === 'keep') await save()
        }} />)
    } catch (e) {
      toast(t('code.save.couldNotRead', { name: f.name, error: (e as Error).message }), { kind: 'error' })
    }
  }

  const takeTheirs = (f: OpenFile) => setDialog(<TheirsDialog name={f.name} cluster={name(f.cluster)} onClose={close}
    onTheirs={() => { close(); void reloadFile(f.key); dropBanner(f.key) }} />)

  const conflict = (f: OpenFile, sha: string) => setDialog(<ConflictDialog name={f.name} cluster={name(f.cluster)}
    gone={!sha} onClose={close}
    onCompare={() => { close(); void compare(f, 'keep') }} onTheirs={() => takeTheirs(f)}
    onMine={() => { close(); void save(sha) }} />)

  return { save, compare, takeTheirs }
}
