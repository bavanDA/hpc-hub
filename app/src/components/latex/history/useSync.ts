import { useCallback, useEffect, useRef, useState } from 'react'

import { t } from '../../../i18n'
import type { CallError } from '../../../rpc'
import type { GitJob, GitState, HCommit, Pick, PushWhere, SyncDone, SyncState } from '../../../types/history'
import { noted } from '../../report/recent'
import { useToast } from '../../useToast'
import { type GhDetails, ghDetails } from '../git/github'
import { lastLine } from './format'
import { git, type Where } from './git'
import { syncedText } from './jobText'
import type { Sel } from './list/CommitList'
import { newCommits } from './newCommits'
import { pushWhere } from './push/where'
import { useJob } from './useJob'

// gh: GitHub turned down the sign-in, with what gh is like on the cluster (the guide to sign in with gh)
// where: your branch follows one with another name, so the push asks where it goes
type Run = { id: string; push: boolean; error: string; gh?: GhDetails | null; where?: PushWhere | null }

// A push or Get the latest that GitHub turned down, kept while you look at something else: back on the paper it is
// shown again, with the sign-in and Try again
const failed = new Map<string, Run>()
const key = (w: Where) => `${w.cluster}:${w.folder}`

type Args = {
  where: Where
  commits: () => HCommit[]  // read when a push starts
  onSave: () => Promise<boolean>
  onPause: (paused: boolean) => void
  onFiles: () => void
  refresh: () => Promise<void>
  setSel: (s: Sel) => void
}

/** Push and Get the latest: the job, a pause to settle clashes, and the commits that came in. */
export function useSync({ where, commits, onSave, onPause, onFiles, refresh, setSel }: Args) {
  const toast = useToast()
  const [run, setRunState] = useState<Run | null>(() => failed.get(key(where)) ?? null)
  const setRun = useCallback((next: Run | null | ((r: Run | null) => Run | null)) => setRunState((r) => {
    const v = typeof next === 'function' ? next(r) : next
    if (v?.gh) failed.set(key(where), v)
    else failed.delete(key(where))
    return v
  }), [where])
  const [paused, setPaused] = useState<SyncState | null>(null)
  const [settling, setSettling] = useState(false)
  const [pulled, setPulled] = useState<Set<string>>(new Set())
  const before = useRef<HCommit[]>([])
  const shown = useRef(run)
  useEffect(() => {  // back on the paper: the push that GitHub turned down, with Try again
    if (shown.current) { shown.current = null; setSel({ kind: 'sync' }) }
  }, [setSel])

  // where a push stands: one that still runs elsewhere is followed to its end, any other waits for you
  const show = useCallback((s: SyncState) => {
    setPaused(s.running ? null : s)
    setRun({ id: s.running ?? '', push: s.push, error: '' })
  }, [setRun])

  // a push paused before this tab opened; true when git was mid sync
  const resume = useCallback(async (st: GitState) => {
    if (!st.syncing) return false
    const s = await git<SyncState | null>('sync_state', where)
    if (s) { show(s); setSel({ kind: 'sync' }); onPause(true) }
    return true
  }, [where, onPause, setSel, show])

  const starting = useRef(false)  // a second press while the files are saved and the cluster asked changes nothing
  const start = async (push: boolean, to = '') => {
    if (starting.current) return
    starting.current = true
    try { await begin(push, to) } finally { starting.current = false }
  }
  const begin = async (push: boolean, to: string) => {
    if (!(await onSave())) return
    before.current = commits()
    setPaused(null)
    setSel({ kind: 'sync' })
    onPause(true)
    try {
      const { id } = await git<{ id: string }>('sync', where, { push, to })
      setRun({ id, push, error: '' })
    } catch (e) {
      onPause(false)
      const err = e as CallError
      setRun({ id: '', push, error: lastLine(err.message), gh: ghDetails(err.kind, err.details) })
    }
  }
  const job = useJob(run?.id || null, (j: GitJob) => {
    const r = j.result as (SyncDone | SyncState | undefined)
    if (!j.ok) {
      setRun((x) => x && { ...x, error: lastLine(j.error ?? t('latex.history.sync.didNotWork')), gh: ghDetails(j.error_kind, j.details),
        where: pushWhere(j.error_kind, j.details) })
      onPause(false)
      onFiles()
      void refresh()
      return
    }
    if (r && 'done' in r && r.done) {
      setRun(null)
      setPaused(null)
      onPause(false)
      onFiles()
      toast(syncedText(r))
      void refresh().then(() => setSel({ kind: 'now' }))
      if (r.pulled) {
        git<HCommit[]>('log', where, { limit: r.pulled + r.pushed + 5 })
          .then((l) => setPulled(newCommits(before.current, l))).catch(noted('Could not read the commits just pulled'))
      }
    } else if (r) {
      setPaused(r as SyncState)
      void refresh()
    }
  })
  const settle = async (picks: Record<string, Pick[]>) => {
    setSettling(true)
    try {
      for (const [path, p] of Object.entries(picks)) await git('settle', where, { path, picks: p })
      const { id } = await git<{ id: string }>('sync_continue', where)
      setRun((x) => ({ id, push: x?.push ?? true, error: '' }))
      setPaused(null)
    } catch (e) {
      toast(lastLine((e as Error).message), { kind: 'error' })
      // the files before the refused one are settled: only the spots that are left can be picked again
      const s = await git<SyncState | null>('sync_state', where).catch(noted('Could not read where the push stands'))
      if (s) show(s)
    } finally { setSettling(false) }
  }
  const stop = async () => {
    setSettling(true)
    try {
      const r = await git<{ stopped: boolean; kept: boolean; written: string; said: string }>('sync_stop', where)
      toast(r.said ? r.said : r.written ? t('latex.history.sync.stoppedWritten', { version: r.written }) : r.kept ? t('latex.history.sync.stoppedKept') : t('latex.history.sync.stopped'))
    } catch (e) {
      toast(lastLine((e as Error).message), { kind: 'error' })
    } finally {
      setSettling(false)
      setRun(null)
      setPaused(null)
      onPause(false)
      onFiles()
      void refresh().then(() => setSel({ kind: 'now' }))
    }
  }

  return { run, paused, settling, pulled, job, resume, start, settle, stop }
}
