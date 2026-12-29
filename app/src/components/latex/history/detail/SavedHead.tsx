import { Circle, Copy, RotateCcw, Undo2 } from 'lucide-react'
import { type ReactNode, useState } from 'react'

import { t, tn, tx } from '../../../../i18n'
import type { Changes, Restored, SavedVersion } from '../../../../types/history'
import { Button } from '../../../ui/Button'
import { useToast } from '../../../useToast'
import { fileName, lastLine, when } from '../format'
import { git } from '../git'

import type { DetailProps } from './Detail'

export function SavedHead(p: DetailProps & { version: SavedVersion; changes: Changes | null; switcher: ReactNode
  onRestored: () => void }) {
  const { version, where } = p
  const toast = useToast()
  const [asking, setAsking] = useState(false)
  const [busy, setBusy] = useState(false)
  const files = p.changes?.files ?? []
  const copy = async () => {
    const path = files[0]?.path ?? version.files[0]
    if (!path) return
    try {
      const { text } = await git<{ text: string }>('file', where, { at: version.hash, path })
      await navigator.clipboard.writeText(text)
      toast(t('latex.history.savedHead.copied', { file: fileName(path), when: when(version.time, true) }))
    } catch (e) { toast(lastLine((e as Error).message), { kind: 'error' }) }
  }
  const restore = async () => {
    setBusy(true)
    try {
      const { kept } = await git<Restored>('restore', where, { version: version.hash })
      toast(kept?.length ? t('latex.history.savedHead.restoredBut', { files: kept.join(', ') }) : t('latex.history.savedHead.restored'))
      setAsking(false)
      p.onRestored()
    } catch (e) { toast(lastLine((e as Error).message), { kind: 'error' }) } finally { setBusy(false) }
  }
  const at = when(version.time, true)
  return (
    <div className="relative shrink-0 border-b border-line px-6 pt-4 pb-3">
      <div className="flex items-center gap-2">
        <Circle size={14} className="text-dim" />
        <h2 className="min-w-0 flex-1 text-xl font-semibold">{t('latex.history.savedHead.title', { when: at })}</h2>
        <Button size="sm" onClick={copy}><Copy size={14} /> {t('latex.history.savedHead.copyText')}</Button>
        <Button size="sm" onClick={() => setAsking(true)}><RotateCcw size={14} /> {t('latex.history.savedHead.restoreThis')}</Button>
        {p.switcher}
      </div>
      <p className="mt-1 text-dim">{version.kind === 'Saved' || version.kind === 'Compiled' ? t('latex.history.savedHead.savedAuto')
        : t('latex.history.savedHead.kind', { kind: version.kind })} {t('latex.history.savedHead.notCommit')}</p>
      <p className="mt-1 text-sm text-dim">{tx('latex.history.savedHead.comparingWith',
        { now: <b className="text-text">{t('latex.history.savedHead.now')}</b> })}
        {p.changes && <> · {files.length ? tn('latex.history.savedHead.differ', p.changes.added + p.changes.removed,
          { files: files.map((f) => fileName(f.path)).slice(0, 3).join(', ') }) : t('latex.history.savedHead.same')}</>}</p>
      {asking && (
        <div className="dialog-in absolute top-14 right-6 z-20 w-[380px] rounded-xl border border-line bg-raised p-4 shadow-xl">
          <div className="font-semibold">{t('latex.history.savedHead.restoreAsk', { when: at })}</div>
          <p className="mt-1 text-sm text-dim">{t('latex.history.savedHead.restoreText')}</p>
          <div className="mt-3 flex justify-end gap-2">
            <Button size="sm" onClick={() => setAsking(false)}>{t('common.cancel')}</Button>
            <Button size="sm" kind="primary" disabled={busy} onClick={restore}><Undo2 size={14} /> {t('latex.history.savedHead.restore')}</Button>
          </div>
        </div>
      )}
    </div>
  )
}
