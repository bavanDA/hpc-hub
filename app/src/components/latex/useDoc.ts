import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'

import { t } from '../../i18n'
import { useLatest } from '../pdf/useLatest'
import { useToast } from '../useToast'
import { basename } from './bits'
import { openDocs, type Doc } from './openDoc'

export type { Doc } from './openDoc'

/** The file open in the editor: read, edited text and save (openDoc.ts). */
export function useDoc(cluster: string, folder: string, first: string) {
  const toast = useToast()
  const say = useLatest(toast)
  const [docs] = useState(() => openDocs(cluster, folder, {
    save: (e) => say.current(t('latex.doc.couldNotSave', { error: e.message })),
    read: (e, path) => say.current(t('code.save.couldNotRead', { name: basename(path), error: e.message })),
  }))
  const state = useSyncExternalStore(docs.subscribe, docs.state)
  useEffect(() => {
    void docs.start(first)
    return docs.stop
  }, [docs, first])
  const docRef = useMemo(() => ({ get current(): Doc | null { return docs.state().doc } }), [docs])
  const shown = state.doc?.version ?? 0
  return { ...state, docs, docRef, edit: (text: string) => docs.edit(text, shown) }
}
