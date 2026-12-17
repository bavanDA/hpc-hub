import { RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { useCall, useEvent } from '../../hooks'
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Board, RunList, RunStatus, RunSummary } from '../../types/multirun'
import { IconButton } from '../ui/IconButton'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { RunTabs } from './RunTabs'
import { runKey } from './tabs'

const where = (r: RunSummary) => ({ cluster: r.cluster, folder: r.folder, run: r.id })

/** The Jobs page's Runs: each run on several clusters found in your projects, one tab each, one board at a time.
 *  Each run's board is read once when the runs are listed, for its tab's state; the one shown keeps reading its own.
 *  The run you pick stays picked while the page is open. Nothing shows while there are none. */
export function RunsSection() {
  const toast = useToast()
  const { data, error, loading, reload } = useCall<RunList>('multirun.runs')
  useEvent<{ connected: boolean }>('session', (s) => { if (s.connected && !data?.runs.length) reload() })
  const [boards, setBoards] = useState<Record<string, Board>>({})
  const [picked, setPicked] = useState<string | null>(null)
  const [stopping, setStopping] = useState<string | null>(null)
  const runs = data?.runs

  const readBoard = useCallback((r: RunSummary) => {
    call<RunStatus>('multirun.status', where(r))
      .then((s) => setBoards((b) => ({ ...b, [runKey(r)]: s.board })))
      .catch(() => {})  // quiet: its tab shows no state; its board says why once picked
  }, [])
  useEffect(() => { runs?.forEach(readBoard) }, [runs, readBoard])
  const onBoard = useCallback((r: RunSummary, s: RunStatus) => setBoards((b) => ({ ...b, [runKey(r)]: s.board })), [])

  // the backend asks you first (the question dialog), and says what stops
  const stop = (r: RunSummary) => {
    setStopping(runKey(r))
    call<{ stopped: boolean }>('multirun.stop', where(r))
      .then((res) => { if (res.stopped) { toast(t('multirun.board.stopped', { run: r.id })); readBoard(r) } })
      .catch((e: Error) => toast(e.message, { kind: 'error' }))
      .finally(() => setStopping(null))
  }

  if (!runs?.length) return null
  return (
    <section className="px-4 pt-1 pb-3" aria-label={t('multirun.section.title')}>
      <div className="flex items-center gap-2 pb-2">
        <h2 className="flex-1 text-xs font-semibold tracking-wide text-dim uppercase">{t('multirun.section.title')}</h2>
        {loading ? <span className="grid size-9 place-items-center"><Spinner /></span>
          : <IconButton icon={RefreshCw} label={t('multirun.section.refresh')} onClick={reload} />}
      </div>
      {error && <p className="pb-2 text-sm text-bad">{t('multirun.section.couldNotList', { error })}</p>}
      {data?.errors.map((e) => <p key={e} className="pb-2 text-sm text-dim">{e}</p>)}
      <RunTabs runs={runs} boards={boards} picked={picked} onPick={setPicked} onBoard={onBoard} onStop={stop}
        stopping={stopping} />
    </section>
  )
}
