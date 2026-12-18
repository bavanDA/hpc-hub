import { PictureInPicture2, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

import { t } from '../../i18n'
import { readFile } from './load'
import { ReadablePdf } from './ReadAloud'
import { canPopOutFile, openFileWindow, type WindowBounds } from '../ui/fileWindow'
import { OnTop } from '../ui/OnTop'
import { useWindowFrame } from '../ui/useWindowFrame'
import { PDF_DIALOG_FRAME } from '../ui/windowFrame'

/** A PDF from a cluster over the whole window. */
export function PdfDialog({ cluster, path, subtitle, onClose }:
  { cluster: string; path: string; subtitle?: string; onClose: () => void }) {
  const [data, setData] = useState<Uint8Array | null>(null)
  const [progress, setProgress] = useState(0)
  const [error, setError] = useState('')
  const [focused, setFocused] = useState(false)  // Just the PDF: the title row hides too
  const name = path.split('/').pop() || path
  const source = useMemo(() => ({ cluster, path }), [cluster, path])
  const poppable = !focused && canPopOutFile()
  const popOut = (bounds?: WindowBounds) => {
    void openFileWindow({ kind: 'pdf', cluster, path, title: name, subtitle }, bounds).then((ok) => { if (ok) onClose() })
  }
  const frame = useWindowFrame(PDF_DIALOG_FRAME, !focused, poppable ? popOut : undefined)

  useEffect(() => {
    const ac = new AbortController()
    readFile(cluster, path, (p) => !ac.signal.aborted && setProgress(p), ac.signal)
      .then((d) => !ac.signal.aborted && setData(d))
      .catch((e: Error) => !ac.signal.aborted && setError(e.message))
    return () => ac.abort()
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
      <div className={focused ? 'fixed inset-0 z-40 bg-black/40 p-3' : 'fixed inset-0 z-40 bg-black/40'} onMouseDown={onClose}>
        <div style={frame.style} onMouseDown={(e) => e.stopPropagation()}
          className={focused
            ? 'mx-auto flex h-full max-w-[1200px] flex-col overflow-hidden rounded-2xl bg-window shadow-2xl'
            : 'absolute rounded-2xl bg-window shadow-2xl'}>
          <div className="flex h-full w-full flex-col overflow-hidden rounded-2xl">
            <div {...frame.dragProps}
              className={`flex h-12 shrink-0 cursor-grab touch-none items-center gap-2 px-2 select-none active:cursor-grabbing ${focused ? 'hidden' : ''}`}>
              <div className="w-9" />
              <div className="min-w-0 flex-1 text-center">
                <div className="truncate text-md font-semibold">{name}</div>
                {subtitle && <div className="truncate text-xs text-dim">{subtitle}</div>}
              </div>
              <div className="flex items-center gap-1">
                {poppable && <button aria-label={t('app.openInWindow')} title={t('app.openInWindow')}
                  onClick={() => popOut({
                    x: window.screenX + frame.rect.x, y: window.screenY + frame.rect.y,
                    width: frame.rect.width, height: frame.rect.height,
                  })} className="grid size-9 place-items-center rounded-full hover:bg-hover">
                  <PictureInPicture2 size={16} /></button>}
                <button aria-label={t('common.close')} title={t('common.close')} onClick={onClose}
                  className="grid size-9 place-items-center rounded-full hover:bg-hover"><X size={16} /></button>
              </div>
            </div>
            <div className={`min-h-0 flex-1 ${focused ? '' : 'border-t border-line'} ${frame.dragging ? 'pointer-events-none select-none' : ''}`}>
              <ReadablePdf data={data} source={source} zoom="auto" memory={`${cluster}:${path}`} loading={!data} progress={progress}
                focus={focused} onFocus={setFocused}
                message={error ? <p className="text-bad">{t('latex.pdf.dialog.couldNotRead', { error })}</p> : undefined} />
            </div>
          </div>
          {frame.handles}
        </div>
      </div>
    </OnTop>
  )
}
