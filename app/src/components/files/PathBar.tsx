import { ArrowUp, FolderPlus, House, PanelRight, RefreshCw, Upload } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import type { Place } from '../../types/files'
import { placeLabel } from './placeWords'
import { IconButton } from '../ui/IconButton'
import { Spinner } from '../ui/Spinner'

type Props = {
  path: string
  connected: boolean
  loading: boolean
  places: Place[]
  preview: boolean
  onPreview: () => void
  onGo: (path: string) => void
  onUp: () => void
  onRefresh: () => void
  onNewFolder: () => void
  onUpload: () => void
}

export function PathBar(p: Props) {
  const [text, setText] = useState(p.path)
  const [was, setWas] = useState(p.path)
  if (was !== p.path) {  // a new folder opened: show its path
    setWas(p.path)
    setText(p.path)
  }
  const here = p.places.filter((pl) => p.path === pl.path || p.path.startsWith(pl.path + '/'))
    .sort((a, b) => b.path.length - a.path.length)[0]

  return (
    <div className="shrink-0 border-b border-line bg-window">
      <div className="flex items-center gap-0.5 px-2 py-1.5 max-sm:flex-wrap">
        <IconButton icon={ArrowUp} label={t('code.files.pathBar.up')} onClick={p.onUp} />
        {!p.places.length && <IconButton icon={House} label={t('code.files.pathBar.home')} onClick={() => p.onGo('')} />}
        <IconButton icon={RefreshCw} label={t('common.refresh')} onClick={p.onRefresh} />
        {p.places.length > 0 && <div role="radiogroup" aria-label={t('code.files.pathBar.places')}
          className="flex max-w-[45%] overflow-x-auto pl-1 [scrollbar-width:none] max-sm:order-last max-sm:max-w-full max-sm:basis-full">
          {p.places.map((pl) => <button key={pl.path} type="button" role="radio" aria-checked={pl === here} onClick={() => p.onGo(pl.path)}
            className={`h-7 rounded-md px-2.5 text-sm whitespace-nowrap max-sm:h-10 ${pl === here ? 'bg-selected font-semibold text-text'
              : 'text-dim hover:bg-hover hover:text-text'}`}>{placeLabel(pl)}</button>)}
        </div>}
        <div className="relative mx-1 min-w-0 flex-1">
          <input value={text} onChange={(e) => setText(e.target.value)} disabled={!p.connected}
            placeholder="/path" spellCheck={false} aria-label={t('code.files.pathBar.path')}
            onKeyDown={(e) => {
              if (e.key === 'Enter') p.onGo(text.trim())
              if (e.key === 'Escape') { setText(p.path); e.currentTarget.blur() }
            }}
            className="h-8 w-full rounded-md bg-soft px-3 pr-9 font-mono text-sm outline-none select-text
              focus:ring-1 focus:ring-accent disabled:opacity-50" />
          {p.loading && <span className="absolute right-2.5 top-1/2 -translate-y-1/2"><Spinner size={16} /></span>}
        </div>
        <IconButton icon={FolderPlus} label={t('code.files.pathBar.newFolder')} disabled={!p.path} onClick={p.onNewFolder} />
        <IconButton icon={Upload} label={t('code.files.pathBar.upload')} onClick={p.onUpload} />
        <button onClick={p.onPreview} aria-label={t('code.files.pathBar.preview')} title={t('code.files.pathBar.previewTitle')}
          aria-pressed={p.preview}
          className={`grid size-9 place-items-center rounded-md ${p.preview ? 'bg-selected text-text'
            : 'text-dim hover:bg-hover hover:text-text'}`}>
          <PanelRight size={18} />
        </button>
      </div>
    </div>
  )
}
