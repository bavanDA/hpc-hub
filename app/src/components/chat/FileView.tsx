// A file you pasted into the chat, shown over it: a PDF as its pages, a picture, or text (2026-12-11 owner: "when I
// click on it, I should be able to see the pdf"). x, Esc or a click beside it goes back to the chat, where you were.
import { ImageOff, SquareArrowOutUpRight, X } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { FileData } from '../../types/files'
import { Content } from '../files/preview/Content'
import { Note } from '../files/preview/Note'
import { PdfPreview } from '../files/preview/PdfPreview'
import { IconButton } from '../ui/IconButton'
import { OnTop } from '../ui/OnTop'
import { Spinner } from '../ui/Spinner'
import { useEscape } from '../ui/useEscape'
import { nameOf } from './pasteFile'

function Other({ cluster, path }: { cluster: string; path: string }) {
  const [got, setGot] = useState<{ data?: FileData; error?: string } | null>(null)
  useEffect(() => {
    let live = true
    call<FileData>('files.read', { cluster, path }).then((data) => live && setGot({ data }))
      .catch((e: Error) => live && setGot({ error: e.message }))
    return () => { live = false }
  }, [cluster, path])
  if (!got) return <div className="grid h-full place-items-center"><Spinner size={24} /></div>
  return got.data ? <Content data={got.data} /> : <Note icon={ImageOff} title={t('code.files.preview.none')} text={got.error ?? ''} />
}

export function FileView({ cluster, path, onCode, onClose }: { cluster: string; path: string; onCode?: () => void
  onClose: () => void }) {
  useEscape(onClose)
  const name = nameOf(path)
  return (
    <OnTop>
      <div className="dialog-scrim fixed inset-0 z-40 grid place-items-center bg-scrim p-4" onMouseDown={onClose}>
        <div role="dialog" aria-modal="true" aria-label={name} onMouseDown={(e) => e.stopPropagation()}
          className="dialog-in flex h-[92vh] w-[1000px] max-w-full flex-col overflow-hidden rounded-xl bg-window shadow-[var(--shadow-dialog)]">
          <div className="flex h-12 shrink-0 items-center gap-1 border-b border-line pr-2 pl-4">
            <h2 className="min-w-0 flex-1 truncate font-semibold" title={path}>{name}</h2>
            {onCode && <IconButton icon={SquareArrowOutUpRight} label={t('terminals.chat.file.inCode')} onClick={onCode} />}
            <IconButton icon={X} label={t('common.close')} size={18} onClick={onClose} />
          </div>
          <div className="relative min-h-0 flex-1 overflow-hidden">
            {/\.pdf$/i.test(path) ? <PdfPreview cluster={cluster} path={path} stamp={`${cluster}:${path}`} /> : <Other cluster={cluster} path={path} />}
          </div>
        </div>
      </div>
    </OnTop>
  )
}
