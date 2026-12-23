import { useEffect, useSyncExternalStore } from 'react'

import { call } from '../../rpc'
import type { AtRiskAlert, BackupAlert, WeeklyAlert } from '../../types/backup'
import { useClusters } from '../clusters/store'
import { canNotify, notify } from '../app/notify'
import { noted } from '../report/recent'

const EVERY_MS = 30 * 60_000
const FRESH_MS = 5 * 60_000

let alerts: BackupAlert[] = []
let at = 0
let loading: Promise<void> | null = null
const subs = new Set<() => void>()
const told = new Set<string>()
const KEY = 'hpchub.backup.weekly'  // what was told of the weekly checks, across starts of the app
let weeklyTold: Record<string, Weekly> | null = null

function load(): Promise<void> {
  loading ??= call<BackupAlert[]>('backup.alerts').then((a) => {
    alerts = a
    at = Date.now()
    subs.forEach((f) => f())
  }).catch(noted('Could not read the backup alerts')).finally(() => { loading = null })
  return loading
}

function subscribe(f: () => void) {
  subs.add(f)
  return () => { subs.delete(f) }
}

/** The alert for one cluster, or undefined. Loads it when the last answer is old. */
export function useScratchAlert(cluster: string): AtRiskAlert | undefined {
  const all = useSyncExternalStore(subscribe, () => alerts)
  useEffect(() => {
    if (cluster && Date.now() - at > FRESH_MS) load()
  }, [cluster])
  return all.find((a): a is AtRiskAlert => a.kind === 'at_risk' && a.cluster === cluster && a.files > 0)
}

type Weekly = { part: boolean; places: string[]; count: number }  // what you were told that a check didn't see

/** Whether a weekly check has something to tell that the ones before it didn't, and what to keep of it. A check that
 *  saw everything ends it: what comes after that is told again. */
export function weeklyNews(was: Weekly | undefined, a: WeeklyAlert): { tell: boolean; keep: Weekly } {
  const part = a.unseen !== ''
  const known = was ?? { part: false, places: [], count: 0 }
  const more = a.count > a.places.length  // only the first ones have a name, and those can be others each week
    ? a.count > 2 * known.count : a.places.some((p) => !known.places.includes(p))
  return { tell: part && !known.part || more, keep: part  // it may not have come to the places told before
    ? { part, places: [...new Set([...known.places, ...a.places])], count: Math.max(known.count, a.count) }
    : { part, places: a.places, count: a.count } }
}

function kept(): Record<string, Weekly> {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? '{}') as Record<string, Weekly>
  } catch { return {} }  // quiet: no storage, or not ours: told once more
}

function tellWeekly(a: WeeklyAlert) {
  const all = weeklyTold ??= kept()
  const { tell, keep } = weeklyNews(all[a.cluster], a)
  if (tell && !canNotify()) return  // at the next look, or as you leave the window
  all[a.cluster] = keep
  try { localStorage.setItem(KEY, JSON.stringify(all)) } catch { /* quiet: no storage: kept for this run */ }
  if (!tell) return
  notify(a.title, a.text, { kind: 'backup', page: 'backup',
    params: { cluster: a.cluster, ...a.unseen === 'failed' ? {} : { step: 'risk', scan: a.scan } } })
    .catch(() => {})  // quiet: notify() keeps its own failure
}

function tellAll() {
  for (const a of alerts) {
    if (a.kind === 'weekly') { tellWeekly(a); continue }
    const key = `${a.cluster}:${a.files}:${a.soonest_days}`
    if (!a.files || told.has(key) || !canNotify()) continue
    told.add(key)
    notify(a.title, a.text, { kind: 'backup', page: 'backup',
      params: { cluster: a.cluster, step: 'plan', ...a.scan ? { scan: a.scan } : {} } })
      .catch(() => {})  // quiet: notify() keeps its own failure
  }
}

/** Mounted once (desktop App, phone PhoneWatch): refreshes while a cluster is connected and notifies new alerts. */
export function useBackupAlertWatch() {
  const { sessions } = useClusters()
  const up = Object.values(sessions).filter((s) => s.connected).map((s) => s.id).sort().join(' ')
  useEffect(() => {
    if (!up) return
    const look = () => load().then(tellAll)
    look()
    const t = setInterval(look, EVERY_MS)
    window.addEventListener('blur', tellAll)
    return () => { clearInterval(t); window.removeEventListener('blur', tellAll) }
  }, [up])
}
