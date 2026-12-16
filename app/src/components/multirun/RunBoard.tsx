import { CircleStop, RefreshCw } from 'lucide-react'
import { useEffect, useState } from 'react'

import { useCall } from '../../hooks'
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { RunCluster, RunSu, RunStatus, RunSummary } from '../../types/multirun'
import { AGENT_NAMES } from '../../types/terminals'
import { EButton } from '../e/EButton'
import { when } from '../tools/format'
import { IconButton } from '../ui/IconButton'
import { Meter } from '../ui/Meter'
import { Pill } from '../ui/Pill'
import { Spinner } from '../ui/Spinner'
import { CARD } from '../usage/card'
import { useToast } from '../useToast'
import { cellKind, cellText, clusterName, lastLook, ranked, recentEvents, suLine, summary, watched } from './board'
import { CapDialog } from './CapDialog'

export const EVERY_MS = 30_000  // the watchers look every ~5 min: reading the board more often shows nothing new

/** One run: the SU each cluster spent against its cap, each job's copy on each cluster, the watchers, the shared notes and the latest events, read again every
 *  30 s while it is shown. onStatus: each board read, for the run's tab. */
export function RunBoard({ run, onStatus }: { run: RunSummary; onStatus?: (run: RunSummary, s: RunStatus) => void }) {
  const toast = useToast()
  const where = { cluster: run.cluster, folder: run.folder, run: run.id }
  const { data: status, error, loading: reading, reload: read } = useCall<RunStatus>('multirun.status', where)
  const [stopping, setStopping] = useState(false)
  const [capping, setCapping] = useState<RunCluster | null>(null)
  useEffect(() => { if (status) onStatus?.(run, status) }, [status, run, onStatus])

  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) read() }, EVERY_MS)
    return () => clearInterval(timer)
  }, [read])

  // the backend asks you first (the question dialog), and says what stops
  const stop = () => {
    setStopping(true)
    call<{ stopped: boolean }>('multirun.stop', where)
      .then((r) => { if (r.stopped) { toast(t('multirun.board.stopped', { run: run.id })); read() } })
      .catch((e: Error) => toast(e.message, { kind: 'error' }))
      .finally(() => setStopping(false))
  }

  const clusters = ranked(run.clusters)
  const board = status?.board
  const events = recentEvents(board?.events ?? [])
  const agents = watched(clusters)
  const one = agents.length === 1 ? agents[0] : null
  const su = status?.su ?? {}  // an older HPC Hub sends none: no SU lines then
  return (
    <article className={`${CARD} mb-3`} aria-label={t('multirun.board.label', { run: run.id })}>
      <header className="flex items-center gap-2 px-4 pt-3 pb-2">
        <div className="min-w-0 flex-1">
          <h3 className="truncate font-semibold">{t('multirun.board.title', { project: run.project, run: run.id })}</h3>
          <p className="truncate text-sm text-dim">
            {[board && summary(board), t('multirun.board.started', { when: when(run.created) }),
              status && t('multirun.board.read', { when: when(status.checked) })].filter(Boolean).join(' · ')}
          </p>
        </div>
        {one && <Pill kind="info">{t('multirun.board.agentAt', { agent: AGENT_NAMES[one.agent] ?? one.agent, cluster: one.name,
          look: lastLook(board?.watchers[one.id]?.last_look) })}</Pill>}
        {reading ? <span className="grid size-9 place-items-center"><Spinner /></span>
          : <IconButton icon={RefreshCw} label={t('common.refresh')} onClick={read} />}
        <EButton small icon={stopping ? undefined : CircleStop} disabled={stopping} onClick={stop}>
          {stopping ? <Spinner /> : null}{t('multirun.board.stopAll')}</EButton>
      </header>
      {error && <p className="px-4 pb-2 text-sm text-bad">{t('multirun.board.couldNotRead', { error })}</p>}
      {!!status?.missing.length && <p className="px-4 pb-2 text-sm text-dim">
        {t('multirun.board.missing', { clusters: status.missing.join(', ') })}</p>}
      {status?.unread?.map((why) => <p key={why} className="px-4 pb-2 text-sm text-dim">{why}</p>)}
      {board && !!Object.keys(su).length && <ul className="border-t border-line">
        {clusters.map((c) => <SuRow key={c.id} name={c.name} su={su[c.id]} onChange={() => setCapping(c)} />)}
      </ul>}
      {board && <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead className="shadow-[inset_0_1px_0_var(--color-line),inset_0_-1px_0_var(--color-line)]">
            <tr className="text-left text-xs font-semibold text-dim">
              <th className="h-8 px-4 font-semibold">{t('multirun.board.job')}</th>
              {clusters.map((c) => <th key={c.id} className="h-8 px-3 font-semibold whitespace-nowrap">
                {c.rank ? t('multirun.board.ranked', { name: c.name, rank: c.rank }) : c.name}</th>)}
            </tr>
          </thead>
          <tbody>
            {board.jobs.map((j) => (
              <tr key={j.name} className="border-b border-line">
                <td className="h-9 px-4 font-medium whitespace-nowrap">{j.name}</td>
                {clusters.map((c) => <td key={c.id} className="px-3">
                  {j.cells[c.id] === 'capped' ? <Capped>{cellText('capped')}</Capped>
                    : j.cells[c.id] === 'nojobs' ? <span className="whitespace-nowrap text-dim">{cellText('nojobs')}</span>
                    : c.id in j.cells ? <Pill kind={cellKind(j.cells[c.id])}>{cellText(j.cells[c.id])}</Pill>
                    : <span className="text-dim">{cellText(undefined)}</span>}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>}
      {board && <div className="grid gap-3 px-4 pt-3 pb-4 text-sm">
        {agents.length > 1 && <div>
          <h4 className="pb-1 text-xs font-semibold text-dim uppercase">{t('multirun.board.watchers')}</h4>
          <ul className="flex flex-wrap gap-x-5 gap-y-1">
            {agents.map((c) => {
              const w = board.watchers[c.id]
              return <li key={c.id}>{t('multirun.board.watcher', { cluster: c.name,
                agent: AGENT_NAMES[w?.agent || c.agent] ?? (w?.agent || c.agent), look: lastLook(w?.last_look) })}</li>
            })}
          </ul>
        </div>}
        <div>
          <h4 className="pb-1 text-xs font-semibold text-dim uppercase">{t('multirun.board.notes')}</h4>
          {board.notes.length ? <ul className="grid gap-1">
            {board.notes.slice(-5).reverse().map((n, i) => <li key={i} className="whitespace-pre-wrap">
              <span className="text-dim">{t('multirun.board.noteBy', { who: n.who, time: n.time })}</span> {n.text}
            </li>)}
          </ul> : <p className="text-dim">{t('multirun.board.noNotes')}</p>}
        </div>
        {!!events.length && <details>
          <summary className="cursor-default text-xs font-semibold text-dim uppercase">
            {t('multirun.board.events')}</summary>
          <ul className="grid gap-0.5 pt-1">
            {events.map((e, i) => <li key={i} className="text-dim">
              {t('multirun.board.event', { when: when(e.time), cluster: clusterName(run, e.cluster), kind: e.kind,
                job: e.job, text: e.text })}</li>)}
          </ul>
        </details>}
      </div>}
      {capping && <CapDialog where={where} cid={capping.id} name={capping.name} cap={su[capping.id]?.cap ?? null}
        onClose={() => setCapping(null)} onSaved={read} />}
    </article>
  )
}

/** A cluster's SU: a bar and "1,384 of 1,500 SU used" with a cap, else what it spent; at the cap, in the warn colour,
 *  with a way to change the cap. */
function SuRow({ name, su, onChange }: { name: string; su?: RunSu; onChange: () => void }) {
  const line = suLine(su)
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-4 py-2 text-sm">
      <b className="w-36 shrink-0 truncate font-semibold">{name}</b>
      {line.part !== null && <Meter value={line.part} full="bg-warn-dot" label={line.text} className="min-w-40 flex-1" />}
      <span className={`tabular-nums ${line.part === null ? 'flex-1 text-dim' : ''}`}>{line.text}</span>
      {line.full && <>
        <span className="text-warn">{t('multirun.board.capped')}</span>
        <EButton small onClick={onChange}>{t('multirun.board.changeCap')}</EButton>
      </>}
    </li>
  )
}

/** A job not sent because the cluster's SU cap is reached: like a waiting cell, in the warn colour. */
function Capped({ children }: { children: string }) {
  return (
    <span className="inline-flex h-[22px] items-center gap-1.5 text-sm font-medium whitespace-nowrap text-warn">
      <span aria-hidden className="size-2 shrink-0 rounded-full bg-warn-dot" />{children}
    </span>
  )
}
