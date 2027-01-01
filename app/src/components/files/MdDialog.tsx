import { Download, Pencil, PictureInPicture2, X } from 'lucide-react'
import { lazy, Suspense, useEffect, useMemo, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { FileData } from '../../types/files'
import { Button } from '../ui/Button'
import { canPopOutFile, openFileWindow, type WindowBounds } from '../ui/fileWindow'
import { OnTop } from '../ui/OnTop'
import { Spinner } from '../ui/Spinner'
import { useWindowFrame } from '../ui/useWindowFrame'
import { MD_DIALOG_FRAME } from '../ui/windowFrame'
import { basename, parent } from './format'

const MarkdownView = lazy(() => import('../markdown/MarkdownView'))
const spinner = <div className="grid h-full place-items-center"><Spinner size={24} /></div>

/** A Markdown file from a cluster as a page over the whole window, like a PDF (PdfDialog's frame). */
export function MdDialog({ cluster, path, subtitle, onClose, onEdit, onDownload, onOpenFile }: { cluster: string
  path: string; subtitle?: string; onClose: () => void; onEdit: () => void; onDownload?: () => void
  onOpenFile?: (path: string, line?: number) => void }) {
  const [data, setData] = useState<FileData | null>(null)
  const [error, setError] = useState('')
  const source = useMemo(() => ({ cluster, dir: parent(path) }), [cluster, path])
  const poppable = canPopOutFile()
  const popOut = (bounds?: WindowBounds) => {
    void openFileWindow({ kind: 'md', cluster, path, title: basename(path), subtitle }, bounds).then((ok) => { if (ok) onClose() })
  }
  const frame = useWindowFrame(MD_DIALOG_FRAME, true, poppable ? popOut : undefined)

  useEffect(() => {
    let live = true
    call<FileData>('files.read', { cluster, path }).then((d) => live && setData(d))
      .catch((e: Error) => live && setError(e.message))
    return () => { live = false }
  }, [cluster, path])
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !(e.target as HTMLElement).closest?.('input')) onClose()
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [onClose])

  return (
    <OnTop>
      <div className="fixed inset-0 z-40 bg-black/40" onMouseDown={onClose}>
        <div role="dialog" aria-label={basename(path)} style={frame.style} onMouseDown={(e) => e.stopPropagation()}
          className="dialog-in absolute rounded-2xl bg-window shadow-2xl">
          <div className="flex h-full w-full flex-col overflow-hidden rounded-2xl">
            <div {...frame.dragProps}
              className="flex h-[52px] shrink-0 cursor-grab touch-none items-center gap-1.5 border-b border-line px-2 select-none active:cursor-grabbing">
              <div className="w-[240px] shrink-0 max-md:hidden" />
              <div className="min-w-0 flex-1 text-center">
                <div className="truncate text-md font-semibold">{basename(path)}</div>
                {subtitle && <div className="truncate text-xs text-dim">{subtitle}</div>}
              </div>
              <div className="flex w-[240px] shrink-0 items-center justify-end gap-1 max-md:w-auto">
                <Button size="sm" onClick={onEdit}><Pencil size={14} className="text-dim" /> {t('code.files.md.editInCode')}</Button>
                {poppable && <button aria-label={t('app.openInWindow')} title={t('app.openInWindow')}
                  onClick={() => popOut({
                    x: window.screenX + frame.rect.x, y: window.screenY + frame.rect.y,
                    width: frame.rect.width, height: frame.rect.height,
                  })} className="grid size-9 place-items-center rounded-full hover:bg-hover">
                  <PictureInPicture2 size={16} /></button>}
                {onDownload && <button aria-label={t('code.files.md.download')} title={t('code.files.md.download')}
                  onClick={onDownload} className="grid size-9 place-items-center rounded-full hover:bg-hover">
                  <Download size={16} /></button>}
                <button aria-label={t('common.close')} title={t('code.files.md.closeEsc')} onClick={onClose}
                  className="grid size-9 place-items-center rounded-full hover:bg-hover"><X size={16} /></button>
              </div>
            </div>
            <div className={`min-h-0 flex-1 overflow-auto bg-view ${frame.dragging ? 'pointer-events-none select-none' : ''}`}>
              {error ? <p className="p-6 text-bad">{t('code.files.md.couldNotRead', { name: basename(path), error })}</p>
                : !data ? spinner
                : data.kind !== 'text' ? <p className="p-6 text-dim">{t('code.files.md.notText')}</p>
                : (
                  <Suspense fallback={spinner}>
                    <MarkdownView text={data.text ?? ''} source={source} onOpenFile={onOpenFile} />
                    {data.cut && <p className="pb-8 text-center text-sm text-dim">{t('code.files.md.onlyStart')}</p>}
                  </Suspense>
                )}
            </div>
          </div>
          {frame.handles}
        </div>
      </div>
    </OnTop>
  )
}
