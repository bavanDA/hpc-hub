import { ChevronDown, TriangleAlert } from 'lucide-react'

import { t } from '../../i18n'
import type { Board, RunStatus, RunSummary } from '../../types/multirun'
import { EButton } from '../e/EButton'
import { Menu } from '../projects/Menu'
import { Spinner } from '../ui/Spinner'
import { RunBoard } from './RunBoard'
import { arrange, counts, type Counts, runKey, shortState, shown, twins } from './tabs'

const TAB = 'flex h-9 shrink-0 items-center gap-2 border-b-2 px-3 text-sm whitespace-nowrap transition-colors duration-90'
const on = (yes: boolean) => yes ? 'border-accent font-semibold text-text' : 'border-transparent text-dim hover:bg-hover hover:text-text'

/** The runs as tabs, the going ones first and newest first, the done ones in one "Done (n)" menu at the end, and the
 *  board of the one picked below them: one board at a time. Above the tabs, a line for each project with two runs
 *  waiting with the same jobs. boards: each run's board as last read (by runKey), for the tabs' states. */
export function RunTabs({ runs, boards, picked, onPick, onBoard, onStop, stopping }: {
  runs: RunSummary[]
  boards: Record<string, Board>
  picked: string | null
  onPick: (key: string) => void
  onBoard: (run: RunSummary, s: RunStatus) => void  // the same function each time: the board tells it each read
  onStop: (run: RunSummary) => void
  stopping: string | null
}) {
  const states: Record<string, Counts> = Object.fromEntries(Object.entries(boards).map(([k, b]) => [k, counts(b)]))
  const order = arrange(runs, states)
  const run = shown(order, picked)
  if (!run) return null
  const at = runKey(run)
  const inDone = order.done.some((r) => runKey(r) === at)
  return (
    <>
      {twins(order.going, boards).map((g) => (
        <div key={runKey(g[0])} role="alert"
          className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg bg-warn-bg px-3 py-2 text-sm text-warn">
          <TriangleAlert size={16} className="shrink-0" />
          <span className="min-w-0 flex-1">{t('multirun.tabs.twins', { project: g[0].project, n: g.length })}</span>
          <EButton small disabled={stopping === runKey(g[0])} onClick={() => onStop(g[0])}>
            {stopping === runKey(g[0]) ? <Spinner /> : null}{t('multirun.tabs.stopOlder')}</EButton>
        </div>
      ))}
      <div className="mb-2 flex items-end border-b border-line">
        <div role="tablist" aria-label={t('multirun.tabs.label')} className="flex min-w-0 overflow-x-auto">
          {order.going.map((r) => {
            const k = runKey(r)
            const c = states[k]
            return (
              <button key={k} type="button" role="tab" aria-selected={k === at} onClick={() => onPick(k)}
                className={`-mb-px ${TAB} ${on(k === at)}`}>
                <span aria-hidden className={`size-2 shrink-0 rounded-full ${c?.running ? 'bg-ok-dot'
                  : 'border-[1.5px] border-dim'}`} />
                {t('multirun.tabs.tab', { project: r.project, run: r.id })}
                {c && <small className="text-xs font-normal text-dim">{shortState(c)}</small>}
              </button>
            )
          })}
        </div>
        {order.done.length > 0 && <Menu label={t('multirun.tabs.doneMenu')} className={`-mb-px ${TAB} ${on(inDone)}`}
          trigger={<>{t('multirun.tabs.done', { n: order.done.length })}<ChevronDown size={14} className="text-dim" /></>}
          groups={[order.done.map((r) => ({ label: t('multirun.tabs.doneItem', { project: r.project, run: r.id,
            state: shortState(states[runKey(r)]) }), onClick: () => onPick(runKey(r)) }))]} />}
      </div>
      <RunBoard key={at} run={run} onStatus={onBoard} />
    </>
  )
}
