import { RefreshCw } from 'lucide-react'
import { useState, useSyncExternalStore } from 'react'

import { t as tr } from '../../i18n'
import { call } from '../../rpc'
import { Confirm } from '../e/Confirm'
import { EButton } from '../e/EButton'
import { clearCopy, getCopies, subscribe } from './copies'
import { size } from '../files/format'
import { useToast } from '../useToast'

export function Transfers() {
  const list = useSyncExternalStore(subscribe, getCopies)
  const [stop, setStop] = useState<(typeof list)[number] | null>(null)
  const toast = useToast()
  if (!list.length) return null
  return (
    <section className="mt-8">
      <h2 className="px-3 pb-2 text-sm font-semibold text-dim">{tr('app.projects.copies.title')}</h2>
      <div className="border-t border-line">
        {list.map((t) => {
          const part = t.total ? Math.min(1, t.done / t.total) : 0
          const globus = t.title.endsWith('Globus')
          const line = t.finished || !t.total ? t.status : [t.status, `${Math.floor(part * 100)}%`,
            ...globus ? [] : [tr('app.projects.copies.of', { done: size(t.done), total: size(t.total) })]].join(' · ')
          return (
            <div key={t.id} className="flex min-h-13 flex-wrap items-center gap-x-4 gap-y-1 border-b border-line py-2
              pr-2 pl-3">
              <RefreshCw size={16} className="shrink-0 text-dim" />
              <div className="min-w-[160px] flex-1 [overflow-wrap:anywhere]" title={t.title}>{t.title}</div>
              {!t.finished && (
                <div className="h-1 w-[200px] overflow-hidden rounded-full bg-line @max-[640px]:hidden">
                  <div className="h-full rounded-full bg-text" style={{ width: `${part * 100}%` }} />
                </div>
              )}
              <div className={`text-sm whitespace-nowrap ${t.error ? 'text-bad' : 'text-dim'}`}>{line}</div>
              <EButton small onClick={() => t.finished ? clearCopy(t.id) : setStop(t)}>
                {t.finished ? tr('app.e.clear') : tr('app.projects.copies.stop')}</EButton>
            </div>
          )
        })}
      </div>
      {stop && <Confirm title={tr('app.projects.copies.stopAsk')} keep={tr('app.projects.copies.keep')}
        act={tr('app.projects.copies.stopCopy')}
        onClose={() => setStop(null)} onAct={() => {
          setStop(null)
          void call('projects.cancel_copy', { id: stop.id }).catch((e: Error) => toast(e.message))
        }}><p>{tr('app.projects.copies.stopText', { title: stop.title })}</p></Confirm>}
    </section>
  )
}
