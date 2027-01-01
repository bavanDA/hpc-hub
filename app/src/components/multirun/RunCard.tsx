import { ChevronDown, CircleStop } from 'lucide-react'
import { useEffect, useState } from 'react'

import { useCall } from '../../hooks'
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { RunCluster, RunStatus, RunSummary } from '../../types/multirun'
import { EButton } from '../e/EButton'
import { when } from '../tools/format'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { clusterName, ranked, recentEvents, suLine, summary } from './board'
import { CapDialog } from './CapDialog'
import { jobRows, type JobRow } from './jobRows'
import { counts } from './tabs'

const EVERY_MS = 30_000
const ORDER = ['done', 'running', 'waiting', 'failed', 'stopped'] as const
const BAR: Record<JobRow['state'], string> = { done: 'bg-ok-dot', running: 'bg-accent', waiting: 'bg-line-strong', failed: 'bg-bad',
  stopped: 'bg-soft' }

/** One run as a card: its name, one bar for all its jobs, and a line of words. Open, its jobs one a line, what each
 *  cluster has cost, and the agent's notes. twin: a newer run waits with the same jobs. */
export function RunCard({ run, open, onOpen, onStatus, twin = false }: { run: RunSummary; open: boolean; onOpen: () => void
  onStatus: (run: RunSummary, s: RunStatus) => void; twin?: boolean }) {
  const toast = useToast()
  const where = { cluster: run.cluster, folder: run.folder, run: run.id }
  const { data: status, error, reload: read } = useCall<RunStatus>('multirun.status', where)
  const [stopping, setStopping] = useState(false)
  const [capping, setCapping] = useState<RunCluster | null>(null)
  useEffect(() => { if (status) onStatus(run, status) }, [status, run, onStatus])
  useEffect(() => {
    if (!open) return
    const timer = setInterval(() => { if (!document.hidden) read() }, EVERY_MS)
    return () => clearInterval(timer)
  }, [open, read])

  // the backend asks you first (the question window), and says what stops
  const stop = () => {
    setStopping(true)
    call<{ stopped: boolean }>('multirun.stop', where)
      .then((r) => { if (r.stopped) { toast(t('multirun.board.stopped', { run: run.id })); read() } })
      .catch((e: Error) => toast(e.message, { kind: 'error' })).finally(() => setStopping(false))
  }
  const clusters = ranked(run.clusters)
  const board = status?.board
  const n = board && counts(board)
  const unread = [...(error && board ? [t('multirun.board.couldNotRead', { error })] : []),
    ...(status?.missing.length ? [t('multirun.board.missing', { clusters: status.missing.join(', ') })] : []), ...(status?.unread ?? [])]
  // with a part unread, jobs may still run there: Stop stays
  const going = !!n && (n.running + n.waiting > 0 || unread.length > 0)
  const su = status?.su ?? {}
  const events = recentEvents(board?.events ?? [])
  return (
    <article className="overflow-hidden rounded-xl border border-line-strong" aria-label={t('multirun.board.label', { run: run.id })}>
      <div className="flex items-center gap-3 pr-4 hover:bg-hover">
        <button type="button" aria-expanded={open} onClick={onOpen} className="min-w-0 flex-1 py-3.5 pl-4 text-left">
          <span className="flex items-baseline gap-2">
            <b className="truncate font-semibold">{run.project}</b>
            <span className="shrink-0 text-sm text-dim">{when(run.created)}</span>
          </span>
          {n && <span aria-hidden className="my-2 flex h-1.5 gap-0.5 overflow-hidden rounded-full">
            {ORDER.filter((k) => n[k]).map((k) => <span key={k} className={BAR[k]} style={{ flexGrow: n[k] }} />)}</span>}
          <span className="block text-sm text-dim">{board ? summary(board) : error || t('common.loading')}</span>
        </button>
        {going && <EButton small icon={stopping ? undefined : CircleStop} disabled={stopping} onClick={stop}>
          {stopping ? <Spinner /> : null}{t('multirun.page.stop')}</EButton>}
        <ChevronDown size={16} aria-hidden className={`shrink-0 text-dim transition-transform ${open ? 'rotate-180' : ''}`} />
      </div>
      {twin && <p className="border-t border-line bg-warn-bg px-4 py-2 text-sm text-warn">{t('multirun.page.twin')}</p>}
      {unread.map((why) => <p key={why} className="border-t border-line px-4 py-2 text-sm text-warn">{why}</p>)}
      {open && board && <div className="border-t border-line">
        <ul className="py-1.5">
          {jobRows(board, clusters).map((j) => (
            <li key={j.name} className="flex min-h-8 items-center gap-3 px-4 text-sm">
              <span aria-hidden className={`size-2 shrink-0 rounded-full ${BAR[j.state]}`} />
              <span className="w-24 truncate font-medium">{j.name}</span>
              <span className={`w-24 ${j.state === 'failed' ? 'text-bad' : ''}`}>{j.capped && j.state === 'stopped' ? t('multirun.page.held') : t(`multirun.page.state.${j.state}`)}</span>
              <span className="min-w-0 flex-1 truncate text-dim">{j.where.join(', ')}</span>
            </li>))}
        </ul>
        {!!Object.keys(su).length && <ul className="border-t border-line py-1.5">
          {clusters.map((c) => {
            const line = suLine(su[c.id])
            return <li key={c.id} className="flex min-h-8 items-center gap-3 px-4 text-sm">
              <span className="w-36 truncate">{c.name}</span>
              <span className={`min-w-0 flex-1 tabular-nums ${line.full ? 'text-warn' : 'text-dim'}`}>
                {[line.text, line.full && t('multirun.board.capped')].filter(Boolean).join('. ')}</span>
              {line.full && <EButton small onClick={() => setCapping(c)}>{t('multirun.board.changeCap')}</EButton>}
            </li>
          })}
        </ul>}
        {!!(board.notes.length || events.length) && <details className="border-t border-line px-4 py-2.5 text-sm">
          <summary className="cursor-default text-dim">{t('multirun.page.more')}</summary>
          <ul className="grid gap-1 pt-2">
            {board.notes.slice(-5).reverse().map((x, i) => <li key={`n${i}`} className="whitespace-pre-wrap">{x.text}{' '}
              <span className="text-dim">{x.who}</span></li>)}
            {events.map((e, i) => <li key={`e${i}`} className="text-dim">{t('multirun.board.event', { when: when(e.time),
              cluster: clusterName(run, e.cluster), kind: e.kind, job: e.job, text: e.text })}</li>)}
          </ul>
        </details>}
      </div>}
      {capping && <CapDialog where={where} cid={capping.id} name={capping.name} cap={su[capping.id]?.cap ?? null}
        onClose={() => setCapping(null)} onSaved={read} />}
    </article>
  )
}
