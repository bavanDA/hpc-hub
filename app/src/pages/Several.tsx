import { Network, RefreshCw } from 'lucide-react'
import { useCallback, useState } from 'react'

import { EButton } from '../components/e/EButton'
import { EmptyState } from '../components/e/EmptyState'
import { EPage } from '../components/e/EPage'
import { IconBtn } from '../components/e/IconBtn'
import { RunCard } from '../components/multirun/RunCard'
import { RunPickDialog } from '../components/multirun/RunPickDialog'
import { arrange, counts, runKey, twins } from '../components/multirun/tabs'
import { Spinner } from '../components/ui/Spinner'
import { useCall, useEvent } from '../hooks'
import { t } from '../i18n'
import type { Board, RunList, RunStatus, RunSummary } from '../types/multirun'

/** Runs on several clusters, on a page of their own: one card each, the going ones first. */
export function Several() {
  const { data, error, loading, reload } = useCall<RunList>('multirun.runs')
  useEvent<{ connected: boolean }>('session', (s) => { if (s.connected) reload() })
  const [boards, setBoards] = useState<Record<string, Board>>({})
  const [open, setOpen] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const onStatus = useCallback((r: RunSummary, s: RunStatus) => setBoards((b) => ({ ...b, [runKey(r)]: s.board })), [])
  const runs = data?.runs ?? []
  const { going, done } = arrange(runs, Object.fromEntries(Object.entries(boards).map(([k, b]) => [k, counts(b)])))
  const older = new Set(twins(going, boards).flatMap((g) => g.slice(0, -1).map(runKey)))
  // one list, the done ones last: a card keeps its place in React while its run ends
  return (
    <EPage note={t('multirun.page.note')} actions={<>
      {loading ? <Spinner /> : <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={reload} />}
      <EButton icon={Network} onClick={() => setStarting(true)}>{t('multirun.page.start')}</EButton>
    </>}>
      {error && <p className="pb-3 text-sm text-bad">{t('multirun.section.couldNotList', { error })}</p>}
      {data?.errors.map((e) => <p key={e} className="pb-3 text-sm text-dim">{e}</p>)}
      {data && !runs.length && <EmptyState icon={Network} title={t('multirun.page.none')} text={t('multirun.page.noneNote')} />}
      <div className="grid gap-3">
        {[...going, ...done].map((r) => <RunCard key={runKey(r)} run={r} open={open === runKey(r)} twin={older.has(runKey(r))}
          onOpen={() => setOpen(open === runKey(r) ? null : runKey(r))} onStatus={onStatus} />)}
      </div>
      {starting && <RunPickDialog onClose={() => setStarting(false)} />}
    </EPage>
  )
}
