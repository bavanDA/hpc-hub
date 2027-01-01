import { CircleAlert, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { useEvent } from '../hooks'
import { t } from '../i18n'
import { setDemoLinkNote } from './app/openLink'
import { inWebDemo } from './app/platform'
import { setDraftNews, type DraftNews } from './code/draftNews'
import { errorReport, openReport, type ReportStart } from './report/open'
import { failureFor } from './report/recent'
import { ToastContext, type ToastOptions } from './useToast'

type Toast = { id: number; text: string; reportWith?: ReportStart } & ToastOptions

const SHOWN_MS = 4000
const NAMED = 3  // files named in one message; the others are a number

function newsText(said: DraftNews): string {
  if (said.kind !== 'old') return t('latex.doc.notKept')
  const files = said.files.slice(0, NAMED).join(', '), n = said.files.length - NAMED
  return n > 0 ? t('latex.doc.oldMany', { files, n }) : t('latex.doc.old', { files })
}

/** news: shows what the backend and the storage have to say. A tab's own window doesn't, the main one does. */
export function ToastProvider({ children, news = true }: { children: ReactNode; news?: boolean }) {
  const [toasts, setToasts] = useState<Toast[]>([])
  const drop = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), [])
  const toast = useCallback((text: string, options: ToastOptions = {}) => {
    const id = Date.now() + Math.random()
    // Report on errors only: an error toast, or one that shows the message of a call that just failed
    const reportWith = options.report === false ? undefined : options.report
      ?? (options.kind === 'error' || failureFor(text) ? errorReport(text) : undefined)
    setToasts((t) => [...t.filter((x) => x.text !== text), { id, text, reportWith, ...options }].slice(-4))
    if (options.kind !== 'error' && !options.stay) {
      setTimeout(() => drop(id), options.action || reportWith ? SHOWN_MS * 2 : SHOWN_MS)
    }
    return (next?: string) => typeof next === 'string'
      ? setToasts((t) => t.map((x) => x.id === id ? { ...x, text: next } : x)) : drop(id)
  }, [drop])
  const notices = useRef(new Map<string, () => void>())
  useEvent<{ message: string; about: string }>('notice', ({ message, about }) => {
    if (news) notices.current.set(about, toast(message, { stay: true }))
  })
  useEvent<{ about: string }>('notice-over', ({ about }) => {  // it isn't true any more
    notices.current.get(about)?.()
    notices.current.delete(about)
  })
  useEffect(() => {
    if (!news) return
    setDraftNews((said) => {
      const change = toast(newsText(said), { stay: true })
      return (next) => change(next && newsText(next))
    })
    return () => setDraftNews(null)
  }, [news, toast])
  useEffect(() => {  // a plain browser (design work): ?toast=error shows one
    if ('__TAURI_INTERNALS__' in window || new URLSearchParams(location.search).get('toast') !== 'error') return
    toast('Could not connect: the sign-in was refused.',
      { kind: 'error', action: { label: 'Try again', run: () => {} } })
  }, [toast])
  useEffect(() => {  // the website's demo: a link says it doesn't open (openLink.ts)
    if (!inWebDemo) return
    setDemoLinkNote((url) => toast(t('app.links.demoNotOpened', { url })))
    return () => setDemoLinkNote(null)
  }, [toast])
  return (
    <ToastContext.Provider value={toast}>
      {children}
      <div aria-live="polite" className="pointer-events-none fixed inset-x-0 bottom-6 z-50 flex flex-col items-center
        gap-2 px-4">
        {toasts.map((t) => (
          <div key={t.id} role={t.kind === 'error' ? 'alert' : 'status'}
            className="menu-in stays pointer-events-auto flex min-h-11 max-w-[640px] flex-wrap items-center gap-x-3 rounded-lg
              bg-text py-1.5 pr-1.5 pl-4 text-base text-window">
            {t.kind === 'error' && <CircleAlert size={16} className="shrink-0" />}
            {/* on a phone the buttons go under the text when they don't fit beside it */}
            <span className="min-w-[12rem] flex-1 py-0.5 [overflow-wrap:anywhere]">{t.text}</span>
            <span className="ml-auto flex shrink-0 items-center">
            {t.action && (
              <button onClick={() => { drop(t.id); t.action!.run() }}
                className="shrink-0 rounded-md px-2.5 py-1 font-semibold underline underline-offset-2
                  hover:bg-window/15">
                {t.action.label}</button>
            )}
            {t.reportWith && (
              <button onClick={() => { drop(t.id); openReport(t.reportWith!) }}
                className="shrink-0 rounded-md px-2.5 py-1 font-semibold text-window/75 hover:bg-window/15
                  hover:text-window">Report</button>
            )}
            {(t.kind === 'error' || t.stay || t.action || t.reportWith) && (
              <button onClick={() => drop(t.id)} aria-label="Close"
                className="grid size-8 shrink-0 place-items-center rounded-md text-window/70 hover:bg-window/15">
                <X size={16} /></button>
            )}
            </span>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}
