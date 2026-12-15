// A web page or a Markdown file in the file viewer (FileView.tsx), drawn, or as its text (Preview | Source). A page
// shows in a frame that runs nothing: sandbox "" (no scripts, forms, pop-ups or same origin), so a page anyone wrote
// is safe to look at; the app's own rules (tauri.conf.json csp) keep it from loading anything from the web too.
import { lazy, Suspense } from 'react'

import { t } from '../../i18n'
import type { FileData } from '../../types/files'
import { Content } from '../files/preview/Content'
import { parent } from '../files/format'
import { Spinner } from '../ui/Spinner'

const MarkdownView = lazy(() => import('../markdown/MarkdownView'))
const spinner = <div className="grid h-full place-items-center"><Spinner size={24} /></div>

export function PagePreview({ kind, cluster, path, name, data, source, onSource }: { kind: 'html' | 'md'
  cluster: string; path: string; name: string; data: FileData; source: boolean; onSource: (on: boolean) => void }) {
  const text = data.text ?? ''
  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 items-center gap-3 border-b border-line px-4 py-2">
        <div role="group" aria-label={t('terminals.chat.file.showAs')}
          className="flex shrink-0 rounded-lg border border-line-strong p-0.5">
          {[false, true].map((v) => (
            <button key={String(v)} aria-pressed={source === v} onClick={() => onSource(v)}
              className={`h-7 rounded-md px-3 text-sm ${source === v ? 'bg-selected font-semibold' : 'text-dim hover:bg-hover'}`}>
              {v ? t('terminals.chat.file.source') : t('terminals.chat.file.preview')}</button>
          ))}
        </div>
        {kind === 'html' && !source && <span className="min-w-0 truncate text-sm text-dim">{t('terminals.chat.file.noScripts')}</span>}
      </div>
      <div className="relative min-h-0 flex-1">
        {source ? <Content data={data} />
          : kind === 'html' ? <iframe sandbox="" srcDoc={text} title={name} className="h-full w-full border-0 bg-white" />
          : (
            <div className="h-full overflow-auto bg-view">
              <Suspense fallback={spinner}><MarkdownView text={text} source={{ cluster, dir: parent(path) }} /></Suspense>
            </div>
          )}
      </div>
      {data.cut && !source && <p className="shrink-0 border-t border-line py-1.5 text-center text-sm text-dim">
        {t('code.files.md.onlyStart')}</p>}
    </div>
  )
}
