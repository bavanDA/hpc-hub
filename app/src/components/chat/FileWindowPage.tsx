// Standalone native window for a popped-out file preview (FileView, PdfDialog, or MdDialog), so the user can drag
// and resize it freely anywhere on the desktop or onto another monitor outside the main HPC Hub window.
import { FolderOpen, Pencil, SquareArrowOutUpRight } from 'lucide-react'
import { lazy, Suspense, useEffect, useMemo, useState } from 'react'

import { followFonts, setFonts } from '../../fonts'
import { t } from '../../i18n'
import { NavContext } from '../../nav'
import { call } from '../../rpc'
import { followAppearance, setAppearance } from '../../theme'
import type { FileData } from '../../types/files'
import { followProfiles } from '../app/openLink'
import { fontsOf, type Preferences } from '../app/types'
import { basename, parent } from '../files/format'
import { readFile } from '../pdf/load'
import { ReadablePdf } from '../pdf/ReadAloud'
import { noted } from '../report/recent'
import { askMain } from '../terminals/window/ask'
import { ToastProvider } from '../toast'
import { Button } from '../ui/Button'
import { fileWindowSpecOf, type FileWindowSpec } from '../ui/fileWindow'
import { IconButton } from '../ui/IconButton'
import { Spinner } from '../ui/Spinner'
import { useEscape } from '../ui/useEscape'
import { FileViewBody } from './FileView'

const MarkdownView = lazy(() => import('../markdown/MarkdownView'))
const spinner = <div className="grid h-full place-items-center"><Spinner size={24} /></div>
const MAIN_MS = 1500

function useMainWindowLife() {
  useEffect(() => {
    const life = setInterval(async () => {
      const { WebviewWindow } = await import('@tauri-apps/api/webviewWindow')
      const main = await WebviewWindow.getByLabel('main').catch(() => true)  // quiet: asked again in a moment
      if (!main) await (await import('@tauri-apps/api/window')).getCurrentWindow().destroy()
    }, MAIN_MS)
    return () => clearInterval(life)
  }, [])
}

function PdfBody({ cluster, path }: { cluster: string; path: string }) {
  const [data, setData] = useState<Uint8Array | null>(null)
  const [progress, setProgress] = useState(0)
  const [error, setError] = useState('')
  const [focused, setFocused] = useState(false)
  const source = useMemo(() => ({ cluster, path }), [cluster, path])
  useEffect(() => {
    const ac = new AbortController()
    readFile(cluster, path, (p) => !ac.signal.aborted && setProgress(p), ac.signal)
      .then((d) => !ac.signal.aborted && setData(d))
      .catch((e: Error) => !ac.signal.aborted && setError(e.message))
    return () => ac.abort()
  }, [cluster, path])
  return <ReadablePdf data={data} source={source} zoom="auto" memory={`${cluster}:${path}`} loading={!data} progress={progress}
    focus={focused} onFocus={setFocused}
    message={error ? <p className="text-bad">{t('latex.pdf.dialog.couldNotRead', { error })}</p> : undefined} />
}

function MdBody({ cluster, path }: { cluster: string; path: string }) {
  const [data, setData] = useState<FileData | null>(null)
  const [error, setError] = useState('')
  const source = useMemo(() => ({ cluster, dir: parent(path) }), [cluster, path])
  useEffect(() => {
    let live = true
    call<FileData>('files.read', { cluster, path }).then((d) => live && setData(d))
      .catch((e: Error) => live && setError(e.message))
    return () => { live = false }
  }, [cluster, path])
  if (error) return <p className="p-6 text-bad">{t('code.files.md.couldNotRead', { name: basename(path), error })}</p>
  if (!data) return spinner
  if (data.kind !== 'text') return <p className="p-6 text-dim">{t('code.files.md.notText')}</p>
  return (
    <div className="h-full overflow-auto bg-view">
      <Suspense fallback={spinner}>
        <MarkdownView text={data.text ?? ''} source={source}
          onOpenFile={(p, line) => void askMain({ what: 'go', page: 'code', params: { cluster, path: p, ...(line ? { line: String(line) } : {}) } })} />
        {data.cut && <p className="pb-8 text-center text-sm text-dim">{t('code.files.md.onlyStart')}</p>}
      </Suspense>
    </div>
  )
}

function Content({ spec }: { spec: FileWindowSpec }) {
  const openInCode = () => void askMain({ what: 'go', page: 'code', params: { cluster: spec.cluster, path: spec.path } })
  const openInFiles = () => void askMain({ what: 'go', page: 'files', params: { cluster: spec.cluster, path: parent(spec.path) } })
  return (
    <div className="flex h-full flex-col bg-window">
      <div className="flex h-11 shrink-0 items-center gap-1 border-b border-line pr-2 pl-4">
        <div className="min-w-0 flex-1">
          <div className="truncate font-semibold" title={spec.path}>{spec.title}</div>
          {spec.subtitle && <div className="truncate text-xs text-dim">{spec.subtitle}</div>}
        </div>
        {spec.kind === 'md' ? (
          <Button size="sm" onClick={openInCode}><Pencil size={14} className="text-dim" /> {t('code.files.md.editInCode')}</Button>
        ) : (
          <>
            <IconButton icon={FolderOpen} label={t('terminals.chat.file.inFiles')} onClick={openInFiles} />
            <IconButton icon={SquareArrowOutUpRight} label={t('terminals.chat.file.inCode')} onClick={openInCode} />
          </>
        )}
      </div>
      <div className="relative min-h-0 flex-1 overflow-hidden">
        {spec.kind === 'pdf' ? <PdfBody cluster={spec.cluster} path={spec.path} />
          : spec.kind === 'md' ? <MdBody cluster={spec.cluster} path={spec.path} />
          : <FileViewBody cluster={spec.cluster} path={spec.path} />}
      </div>
    </div>
  )
}

export function FileWindowPage() {
  const spec = useMemo(() => fileWindowSpecOf(location.search), [])
  useMainWindowLife()
  useEscape(() => {
    void import('@tauri-apps/api/window').then(({ getCurrentWindow }) => getCurrentWindow().close())
      .catch(noted('Could not close the file preview window'))
  })
  useEffect(() => {
    call<Preferences>('preferences.get').then((p) => { setAppearance(p.appearance); setFonts(fontsOf(p)) })
      .catch(noted('Could not read preferences in a file preview window'))
    const stops = [followAppearance(), followFonts(), followProfiles()]
    return () => stops.forEach((stop) => stop())
  }, [])
  const nav = useMemo(() => ({ go: (page: string, params: Record<string, string> = {}) =>
    void askMain({ what: 'go', page, params }), params: {} }), [])
  return (
    <ToastProvider news={false}>
      <NavContext.Provider value={nav}>
        {spec ? <Content spec={spec} /> : null}
      </NavContext.Provider>
    </ToastProvider>
  )
}
