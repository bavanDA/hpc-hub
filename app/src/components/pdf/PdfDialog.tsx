import { X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

import { t } from '../../i18n'
import { readFile } from './load'
import { ReadablePdf } from './ReadAloud'
import { OnTop } from '../ui/OnTop'

/** A PDF from a cluster over the whole window. */
export function PdfDialog({ cluster, path, subtitle, onClose }:
  { cluster: string; path: string; subtitle?: string; onClose: () => void }) {
  const [data, setData] = useState<Uint8Array | null>(null)
  const [progress, setProgress] = useState(0)
  const [error, setError] = useState('')
  const [focused, setFocused] = useState(false)  // Just the PDF: the title row hides too
  const name = path.split('/').pop() || path
  const source = useMemo(() => ({ cluster, path }), [cluster, path])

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
      <div className="fixed inset-0 z-40 bg-black/40 p-3" onMouseDown={onClose}>
        <div onMouseDown={(e) => e.stopPropagation()}
          className="mx-auto flex h-full max-w-[1200px] flex-col overflow-hidden rounded-2xl bg-window shadow-2xl">
          <div className={`flex h-12 shrink-0 items-center gap-2 px-2 ${focused ? 'hidden' : ''}`}>
            <div className="w-9" />
            <div className="min-w-0 flex-1 text-center">
              <div className="truncate text-md font-semibold">{name}</div>
              {subtitle && <div className="truncate text-xs text-dim">{subtitle}</div>}
            </div>
            <button aria-label={t('common.close')} title={t('common.close')} onClick={onClose}
              className="grid size-9 place-items-center rounded-full hover:bg-hover"><X size={16} /></button>
          </div>
          <div className={`min-h-0 flex-1 ${focused ? '' : 'border-t border-line'}`}>
            <ReadablePdf data={data} source={source} zoom="auto" memory={`${cluster}:${path}`} loading={!data} progress={progress}
              focus={focused} onFocus={setFocused}
              message={error ? <p className="text-bad">{t('latex.pdf.dialog.couldNotRead', { error })}</p> : undefined} />
          </div>
        </div>
      </div>
    </OnTop>
  )
}
