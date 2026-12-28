import { useEffect, useSyncExternalStore } from 'react'

import { call } from '../../rpc'
import type { AtRiskAlert, BackupAlert, WeeklyAlert } from '../../types/backup'
import { useClusters } from '../clusters/store'
import { t } from '../../i18n'
import { notify } from '../app/notify'
import { noted } from '../report/recent'
import { time } from './format'

const EVERY_MS = 30 * 60_000
const FRESH_MS = 5 * 60_000

let alerts: BackupAlert[] = []
let at = 0
let loading: Promise<void> | null = null
const subs = new Set<() => void>()
// what was told, by cluster, across starts of the app: of the weekly checks, and the check whose files at risk were
const WEEKLY = 'hpchub.backup.weekly'
const RISK = 'hpchub.backup.risk'
const known: Record<string, Record<string, unknown>> = {}
const telling = new Set<string>()  // clusters whose notice is on its way

function load(): Promise<void> {
  loading ??= call<BackupAlert[]>('backup.alerts').then((a) => {
    alerts = a
    at = Date.now()
    subs.forEach((f) => f())
  }).catch(noted('Could not read the backup alerts')).finally(() => { loading = null })
  return loading
}

/** Asks now: a look that is under way began before a cluster that connected since. */
const loadAnew = () => loading ? loading.then(load) : load()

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

/** What you were told that a check didn't see, and whether that none has run for long. */
type Weekly = { part: boolean; places: string[]; count: number; late?: boolean }

/** Whether a weekly check has something to tell that the ones before it didn't, and what to keep of it. A check that
 *  saw everything ends it: what comes after that is told again. */
export function weeklyNews(was: Weekly | undefined, a: WeeklyAlert): { tell: boolean; keep: Weekly } {
  const known = was ?? { part: false, places: [], count: 0 }
  if (a.unseen === 'late') return { tell: !known.late, keep: { ...known, late: true } }
  const part = a.unseen !== ''
  const more = a.count > a.places.length  // only the first ones have a name, and those can be others each week
    ? a.count > 2 * known.count : a.places.some((p) => !known.places.includes(p))
  return { tell: part && !known.part || more, keep: part  // it may not have come to the places told before
    ? { part, places: [...new Set([...known.places, ...a.places])], count: Math.max(known.count, a.count) }
    : { part, places: a.places, count: a.count } }
}

function kept(key: string): Record<string, unknown> {
  try {
    const got: unknown = known[key] ?? JSON.parse(localStorage.getItem(key) ?? '{}')
    return known[key] = got && typeof got === 'object' ? got as Record<string, unknown> : {}
  } catch { return known[key] = {} }  // quiet: no storage, or not ours: told once more
}

function keep(key: string, cluster: string, value: unknown) {
  kept(key)[cluster] = value
  try { localStorage.setItem(key, JSON.stringify(known[key])) } catch { /* quiet: no storage: kept for this run */ }
}

/** Tells it, and keeps that only when it was shown: else at the next look, or as you leave the window. */
async function tell(a: BackupAlert, text: string, params: Record<string, string>, then: () => void) {
  const key = `${a.kind}:${a.cluster}`
  if (telling.has(key)) return
  telling.add(key)
  try {
    if (await notify(a.title, text, { kind: 'backup', page: 'backup', params: { cluster: a.cluster, ...params } })) then()
  } finally { telling.delete(key) }
}

function tellWeekly(a: WeeklyAlert): Promise<void> | void {
  const news = weeklyNews(kept(WEEKLY)[a.cluster] as Weekly | undefined, a)
  const then = () => keep(WEEKLY, a.cluster, news.keep)
  if (!news.tell) return then()
  const text = a.unseen !== 'late' ? a.text
    : a.last ? t('clusters.backup.notices.late', { when: time(a.last) }) : t('clusters.backup.notices.never')
  return tell(a, text, a.unseen === 'failed' || a.unseen === 'late' ? {} : { step: 'risk', scan: a.scan }, then)
}

/** Once for each check: its id begins with its time. */
function tellRisk(a: AtRiskAlert): Promise<void> | void {
  const last = kept(RISK)[a.cluster]
  const scan = a.scan ?? ''
  if (!a.files || typeof last === 'string' && scan <= last) return
  return tell(a, a.text, { step: 'plan', ...scan ? { scan } : {} }, () => keep(RISK, a.cluster, scan))
}

function tellAll() {
  for (const a of alerts) {
    Promise.resolve(a.kind === 'weekly' ? tellWeekly(a) : tellRisk(a))
      .catch(noted('Could not tell what a check of scratch found'))
  }
}

/** Mounted once (desktop App, phone PhoneWatch): refreshes while a cluster is connected and notifies new alerts. */
export function useBackupAlertWatch() {
  const { sessions } = useClusters()
  const up = Object.values(sessions).filter((s) => s.connected).map((s) => s.id).sort().join(' ')
  useEffect(() => {
    if (!up) return
    const look = () => load().then(tellAll)
    loadAnew().then(tellAll)
    const timer = setInterval(look, EVERY_MS)
    window.addEventListener('blur', tellAll)
    return () => { clearInterval(timer); window.removeEventListener('blur', tellAll) }
  }, [up])
}
