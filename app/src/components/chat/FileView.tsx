// A file shown over the chat or a terminal: a PDF as its pages, a picture, a web page or Markdown drawn (with its
// text a click away), or text (2026-12-11 owner: "when I click on it, I should be able to see the pdf"; 2026-12-13
// owner, of a path to an .html file in a Terminal tab: "It should have option to click and show preview as well").
// x, Esc or a click beside it goes back to where you were.
import { FolderOpen, ImageOff, PictureInPicture2, SquareArrowOutUpRight, X } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { FileData } from '../../types/files'
import { Content } from '../files/preview/Content'
import { Note } from '../files/preview/Note'
import { PdfPreview } from '../files/preview/PdfPreview'
import { canPopOutFile, openFileWindow, type WindowBounds } from '../ui/fileWindow'
import { IconButton } from '../ui/IconButton'
import { OnTop } from '../ui/OnTop'
import { Spinner } from '../ui/Spinner'
import { useEscape } from '../ui/useEscape'
import { useWindowFrame } from '../ui/useWindowFrame'
import { FILE_VIEW_FRAME } from '../ui/windowFrame'
import { fileKind } from './fileKind'
import { PagePreview } from './PagePreview'
import { nameOf } from './pasteFile'

/** files.read, as the Files page reads a file: text cut at its limit, pictures whole. */
function Read({ cluster, path }: { cluster: string; path: string }) {
  const [got, setGot] = useState<{ data?: FileData; error?: string } | null>(null)
  const [source, setSource] = useState(false)
  useEffect(() => {
    let live = true
    call<FileData>('files.read', { cluster, path }).then((data) => live && setGot({ data }))
      .catch((e: Error) => live && setGot({ error: e.message }))
    return () => { live = false }
  }, [cluster, path])
  if (!got) return <div className="grid h-full place-items-center"><Spinner size={24} /></div>
  if (!got.data) return <Note icon={ImageOff} title={t('code.files.preview.none')} text={got.error ?? ''} />
  const kind = fileKind(path)
  if ((kind === 'html' || kind === 'md') && got.data.kind === 'text') {
    return <PagePreview kind={kind} cluster={cluster} path={path} name={nameOf(path)} data={got.data} source={source}
      onSource={setSource} />
  }
  return <Content data={got.data} />
}

export function FileViewBody({ cluster, path }: { cluster: string; path: string }) {
  return fileKind(path) === 'pdf' ? <PdfPreview cluster={cluster} path={path} stamp={`${cluster}:${path}`} />
    : <Read key={`${cluster}:${path}`} cluster={cluster} path={path} />
}

export function FileView({ cluster, path, phone = false, onCode, onFolder, onClose }: { cluster: string; path: string
  phone?: boolean; onCode?: () => void; onFolder?: () => void; onClose: () => void }) {
  useEscape(onClose)
  const name = nameOf(path)
  const poppable = !phone && canPopOutFile()
  const popOut = (bounds?: WindowBounds) => {
    void openFileWindow({ kind: 'file', cluster, path, title: name }, bounds).then((ok) => { if (ok) onClose() })
  }
  const frame = useWindowFrame(FILE_VIEW_FRAME, !phone, poppable ? popOut : undefined)
  return (
    <OnTop>
      <div className={phone ? 'dialog-scrim fixed inset-0 z-40 grid place-items-center bg-scrim p-4'
        : 'dialog-scrim fixed inset-0 z-40 bg-scrim'} onMouseDown={onClose}>
        <div role="dialog" aria-modal="true" aria-label={name} style={frame.style}
          onMouseDown={(e) => e.stopPropagation()}
          className={phone
            ? 'dialog-in flex h-[92vh] w-[1000px] max-w-full flex-col overflow-hidden rounded-xl bg-window shadow-[var(--shadow-dialog)]'
            : 'dialog-in absolute rounded-xl bg-window shadow-[var(--shadow-dialog)]'}>
          <div className="flex h-full w-full flex-col overflow-hidden rounded-xl">
            <div {...frame.dragProps}
              className={`flex h-12 shrink-0 items-center gap-1 border-b border-line pr-2 pl-4 ${
                phone ? '' : 'cursor-grab touch-none select-none active:cursor-grabbing'}`}>
              <h2 className="min-w-0 flex-1 truncate font-semibold" title={path}>{name}</h2>
              {poppable && <IconButton icon={PictureInPicture2} label={t('app.openInWindow')}
                onClick={() => popOut({
                  x: window.screenX + frame.rect.x, y: window.screenY + frame.rect.y,
                  width: frame.rect.width, height: frame.rect.height,
                })} />}
              {onFolder && <IconButton icon={FolderOpen} label={t('terminals.chat.file.inFiles')} onClick={onFolder} />}
              {onCode && <IconButton icon={SquareArrowOutUpRight} label={t('terminals.chat.file.inCode')} onClick={onCode} />}
              <IconButton icon={X} label={t('common.close')} size={18} onClick={onClose} />
            </div>
            <div className={`relative min-h-0 flex-1 overflow-hidden ${frame.dragging ? 'pointer-events-none select-none' : ''}`}>
              <FileViewBody cluster={cluster} path={path} />
            </div>
          </div>
          {frame.handles}
        </div>
      </div>
    </OnTop>
  )
}
