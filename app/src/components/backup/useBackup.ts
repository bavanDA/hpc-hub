import { useCallback, useEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type {
  BackupPolicy, Choice, CopyResult, LastCopy, Plan, PlanItem, Progress, Reminders, Scan, Summary,
} from '../../types/backup'
import { notify } from '../app/notify'
import { noted } from '../report/recent'
import { ended } from './ended'
import { leaveOutBiggest, planParams, scanRunning, watchedId, type Options } from './flow'
import { keptFor, useKept } from './useKept'

const POLL_MS = 1500

/** The check that the first step is about: one that runs, else the last that is done, a weekly one too. */
const newest = (list: Scan[]) => scanRunning(list[0]) ? list[0] : list.find((s) => s.state === 'done') ?? list[0]

/** at, atScan: the step and the check that the page was opened for. */
export function useBackup(cluster: string, at = '', atScan = '') {
  const ref = useRef(keptFor(cluster))
  const { step, save, setStep } = useKept(cluster, ref)
  const [policy, setPolicy] = useState<BackupPolicy | null>(null)
  const [scan, setScan] = useState<Scan | null>(null)
  const [summary, setSummary] = useState<Summary | null>(null)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [progress, setProgress] = useState<Progress | null>(null)
  const [lastCopy, setLastCopy] = useState<LastCopy | null>(null)
  const [reminders, setRemindersState] = useState<Reminders | null>(null)
  const [options, setOptionsState] = useState<Options>({ horizon: ref.current.covers?.horizon || 14, whole: false,
    everything: ref.current.covers?.everything ?? false, codeToHome: false })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e))

  // the cluster's rules and the last check, once per cluster
  useEffect(() => {
    if (!cluster) return
    let live = true
    setError('')
    call<BackupPolicy>('backup.policy', { cluster }).then((p) => live && setPolicy(p)).catch((e) => live && fail(e))
    call<Reminders>('backup.reminders', { cluster }).then((r) => live && setRemindersState(r))
      .catch(noted('Backup: could not read the reminders'))
    call<Scan[]>('backup.scans', { cluster, limit: 10 }).then((list) => {
      if (!live) return
      const { step: now, scan: mine } = ref.current
      const told = ['start', 'risk', 'plan', 'done'].includes(now)
        && list.find((s) => s.id === atScan && s.state === 'done')  // the check that a notice was about
      const last = told || (now === 'start' ? newest(list) : list.find((s) => s.id === mine) ?? list[0])
      if (!last) return
      setScan(last)
      if (!ref.current.covers) setOptionsState((o) => ({ ...o, horizon: last.horizon || o.horizon }))
      if (told && (at === 'risk' || at === 'plan')) {
        if (mine !== last.id) { setSummary(null); setPlan(null) }
        save({ step: at, scan: last.id })
      }
      else if (now === 'start' && scanRunning(last)) save({ step: 'scanning', scan: last.id })
      else if (at === 'plan' && last.state === 'done' && ['start', 'risk'].includes(now)) {
        save({ step: 'plan', scan: last.id })  // a notice or banner about this scratch: straight to its plan
      }
      else if (!mine || now === 'start') save({ scan: last.id })
    }).catch(noted('Backup: could not read the scans'))
    return () => { live = false }
  }, [cluster, save, at, atScan])

  // a check that runs: follow it, then load what it found
  useEffect(() => {
    if (!cluster || step !== 'scanning' || !ref.current.scan) return
    let live = true
    const look = () => call<Scan[]>('backup.scans', { cluster, limit: 10 }).then((list) => {
      if (!live) return
      const s = list.find((x) => x.id === ref.current.scan)
      if (!s) return
      setScan(s)
      if (s.state === 'done') save({ step: 'risk' })
    }).catch(noted('Backup: could not read the scan'))
    look()
    const timer = setInterval(look, POLL_MS)
    return () => { live = false; clearInterval(timer) }
  }, [cluster, step, save])

  // what the last finished check found
  useEffect(() => {
    if (!cluster || !ref.current.scan || step === 'start' || step === 'scanning') return
    if (summary?.id === ref.current.scan) return
    let live = true
    call<Summary>('backup.summary', { cluster, id: ref.current.scan })
      .then((s) => live && setSummary(s)).catch((e) => live && fail(e))
    return () => { live = false }
  }, [cluster, step, summary?.id])

  // how the last copy ended, of whichever check, for the first step
  useEffect(() => {
    if (!cluster || step !== 'start') return
    let live = true
    call<Partial<LastCopy>>('backup.last_copy', { cluster })
      .then((c) => live && setLastCopy(c.copy_id ? c as LastCopy : null))
      .catch((e) => live && setError(t('clusters.backup.start.noCopy', { why: e instanceof Error ? e.message : String(e) })))
    return () => { live = false }
  }, [cluster, step])

  // a copy that ended while its result could not be read: once more, for one who comes back to it
  useEffect(() => {
    const { end, copy: copy_id } = ref.current
    if (!cluster || step !== 'done' || !end || end.result) return
    let live = true
    call<CopyResult>('backup.result', { cluster, copy_id })
      .then((r) => live && save({ end: { ...end, result: r } })).catch((e) => live && fail(e))
    return () => { live = false }
  }, [cluster, step, save])

  const loadPlan = useCallback(async (changes: Choice[] = [], o: Options = options) => {
    if (!ref.current.scan) return null
    setBusy(true)
    try {
      const p = await call<Plan>('backup.plan', planParams(cluster, ref.current.scan, o, changes))
      setPlan(p)
      setError('')
      return p
    } catch (e) {
      fail(e)
      return null
    } finally {
      setBusy(false)
    }
  }, [cluster, options])

  // the plan, whenever its step shows and none is loaded
  useEffect(() => {
    if ((step === 'plan' || step === 'space' || step === 'copy' || step === 'done') && !plan && summary) loadPlan()
  }, [step, plan, summary, loadPlan])

  // the trial run and the copy both report through backup.progress
  const watching = watchedId(step, ref.current)
  useEffect(() => {
    const id = watching
    if (!cluster || !id) return
    let live = true
    const look = () => call<Progress>('backup.progress', { cluster, copy_id: id }).then(async (p) => {
      if (!live) return
      setProgress(p)
      if (step === 'space' && p.state === 'tried') {
        save({ tried: 'yes' })
        await loadPlan()
      } else if (step === 'copy' && ['done', 'failed', 'cancelled'].includes(p.state)) {
        if (p.state === 'cancelled') { save({ step: 'space', copy: '' }); return }
        const r = await call<CopyResult>('backup.result', { cluster, copy_id: id })
          .catch(() => null)  // quiet: rpc.ts keeps the failed call
        if (!live || ref.current.step !== 'copy') return  // two looks at once, on a slow connection: told once
        save({ step: 'done', end: { progress: p, result: r } })
        const { title, text } = ended(p, r)
        notify(title, text, { kind: 'backup_done', page: 'backup', params: { cluster } })
          .catch(() => {})  // quiet: notify() keeps its own failure
      }
    }).catch(noted('Backup: could not follow the copy'))
    look()
    const timer = setInterval(look, POLL_MS)
    return () => { live = false; clearInterval(timer) }
  }, [cluster, step, watching, loadPlan, save])

  return {
    step, policy, scan, summary, plan, progress, reminders, options, error, busy, lastCopy,
    end: ref.current.end ?? null,
    tried: ref.current.tried, job: ref.current.job,
    setStep,
    clearError: () => setError(''),

    async startScan(everything = false, agent = 'claude') {
      setBusy(true)
      try {
        const r = await call<{ id: string; job_id: string }>('backup.scan',
          { cluster, horizon_days: options.horizon, group: false, agent })
        setSummary(null); setPlan(null); setProgress(null)
        setOptionsState((o) => ({ ...o, everything }))
        save({ step: 'scanning', scan: r.id, copy: '', tried: '', job: r.job_id, end: null, covers: null })
        setError('')
      } catch (e) { fail(e) } finally { setBusy(false) }
    },
    async stopScan() {
      const id = ref.current.scan
      try { await call('backup.cancel', { cluster, id }) } catch (e) {
        fail(e)
        const now = await call<Scan[]>('backup.scans', { cluster, limit: 10 })
          .catch(noted('Backup: could not read the scan'))
        if (now && scanRunning(now.find((s) => s.id === id))) return  // it runs on, and Stop stays there
      }
      save({ step: 'start' })
    },
    async openPlan() { save({ step: 'plan', tried: '' }); await loadPlan() },
    async toggle(item: PlanItem, keep: boolean) {
      save({ tried: '' })
      await loadPlan([{ path: item.folder, class: item.kind, keep }])
    },
    async setOptions(change: Partial<Options>) {
      const o = { ...options, ...change }
      setOptionsState(o)
      save({ tried: '' })
      await loadPlan([], o)
    },
    async leaveOutBiggest() {
      if (!plan) return
      const changes = leaveOutBiggest(plan)
      save({ tried: '' })
      if (changes.length) await loadPlan(changes)
    },
    async tryFirst() {
      setBusy(true)
      try {
        await call('backup.dry_run', { cluster, id: ref.current.scan })
        save({ tried: 'running' })
        setProgress(null)
        setError('')
      } catch (e) { fail(e) } finally { setBusy(false) }
    },
    async copy() {
      if (!plan) return
      setBusy(true)
      try {
        const r = await call<{ copy_id: string; job_id: string }>('backup.start',
          { cluster, id: ref.current.scan, confirm: plan.hash })
        setProgress(null)
        save({ step: 'copy', copy: r.copy_id, job: r.job_id, end: null,
          covers: { horizon: options.horizon, everything: options.everything } })
        setError('')
      } catch (e) { fail(e) } finally { setBusy(false) }
    },
    async stopCopy() {
      await call('backup.cancel', { cluster, id: ref.current.copy }).catch(fail)
      save({ step: 'space', copy: '', tried: '' })
    },
    async setReminders(r: Reminders) {
      try { setRemindersState(await call<Reminders>('backup.set_reminders', { cluster, ...r })) } catch (e) { fail(e) }
    },
    openCopy() {
      if (!lastCopy) return
      const { copy_id, running, horizon, everything, ...end } = lastCopy
      setSummary(null); setPlan(null); setProgress(null)  // Copy again goes on with the check it was of
      setOptionsState((o) => ({ ...o, horizon: horizon || o.horizon, everything }))
      save({ step: running ? 'copy' : 'done', scan: copy_id, copy: copy_id, job: '', tried: '',
        end: running ? null : end, covers: { horizon, everything } })
    },
    restart() {
      setSummary(null); setPlan(null); setProgress(null)
      save({ step: 'start', copy: '', tried: '' })
    },
  }
}

export type Backup = ReturnType<typeof useBackup>
