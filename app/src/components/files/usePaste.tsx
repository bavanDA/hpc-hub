import { useState, type ReactNode } from 'react'

import { t, tn } from '../../i18n'
import type { Session } from '../../types/clusters'
import type { Clip, Entry, Held } from '../../types/files'
import { useToast } from '../useToast'
import { ConfirmDialog } from './ConfirmDialog'
import { isDir, join } from './format'
import { memory } from './memory'
import { PasteDialog, type How } from './PasteDialog'

/** Copy or Move puts entries aside; Paste copies them into the open folder (asking how when they come from another
 * cluster) or moves them there (on the same cluster). */
export function usePaste({ cluster, here, path, connected, sessions, start, moveInto, setDialog, close }: {
  cluster: string; here: string; path: string; connected: boolean; sessions: Record<string, Session>
  start: (clips: Clip[], skip: string[], how: How, total: number) => Promise<boolean>
  moveInto: (paths: string[], folder: string) => void
  setDialog: (d: ReactNode) => void; close: () => void
}) {
  const toast = useToast()
  const [held, setHeldState] = useState<Held | null>(memory.held)
  const setHeld = (h: Held | null) => { memory.held = h; setHeldState(h) }

  /** Put entries of from (the open folder unless said) aside. */
  const hold = (entries: Entry[], move = false, from = path) => {
    if (!entries.length) return
    setHeld({ move, items: entries.map((e) => ({ cluster, clusterName: here, path: join(from, e.name), name: e.name,
      folder: isDir(e) })) })
  }

  const paste = () => {
    if (!held) return
    if (!connected || !path) { toast(t('code.files.ops.openFolderFirst')); return }
    const { items, move } = held
    const from = items[0]
    if (move) {
      if (from.cluster !== cluster) {
        toast(t('code.files.pasting.oneCluster', { cluster: from.clusterName }))
        return
      }
      setHeld(null)
      moveInto(items.map((c) => c.path), path)
      return
    }
    if (!sessions[from.cluster]?.connected) {
      toast(t('code.files.pasting.connectFirst', { cluster: from.clusterName }))
      return
    }
    // closing the question about a taken name keeps them aside, unless something else was put aside meanwhile
    const go = (skip: string[], how: How, total: number) => {
      void start(items, skip, how, total).then((went) => { if (went && memory.held === held) setHeld(null) })
    }
    const all = () => go([], 'laptop', 0)
    if (from.cluster === cluster) { all(); return }
    if (items.length === 1) {
      setDialog(<PasteDialog clip={from} dstName={here} dstDir={path} onClose={close}
        onGo={go} />)
      return
    }
    setDialog(<ConfirmDialog title={tn('code.files.pasting.copyMany', items.length, { cluster: here })}
      action={t('common.copy')} keep={t('common.cancel')} onClose={close}
      text={t('code.files.pasting.copyManyText', { cluster: from.clusterName })}
      onYes={all} />)
  }

  return { held, drop: () => setHeld(null), hold, paste }
}
