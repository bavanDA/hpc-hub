// Slurm's estimated start time for a pending job ("2026-12-16T21:15:00-05:00") in plain words,
// shared by the Cluster card, Waiting screens, Jobs list, Terminal job bar, and VS Code progress.
import { useEffect, useState } from 'react'

import { locale, t } from '../../i18n'

const TICK_MS = 30_000  // refresh relative countdowns ("in about 12 min") without polling Slurm again

/** Live millisecond clock while active so relative start estimates keep counting down on screen. */
export function useNow(active: boolean): number {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    setNow(Date.now())
    const id = window.setInterval(() => setNow(Date.now()), TICK_MS)
    return () => window.clearInterval(id)
  }, [active])
  return now
}

function clockOf(at: Date): string {
  return at.toLocaleTimeString(locale(), { hour: '2-digit', minute: '2-digit' })
}

function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate()
}

function isTomorrow(at: Date, now: Date): boolean {
  const next = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1)
  return sameDay(at, next)
}

function hourSpan(mins: number): string {
  const h = Math.floor(mins / 60)
  const m = mins % 60
  return m ? t('clusters.jobs.startTime.hoursMinutes', { h, m }) : t('clusters.jobs.startTime.hours', { h })
}

/** Full estimate: "any moment now", "in about 12 min (21:15)", "in about 2 h 15 min (23:30)",
 *  "tomorrow at 08:30", or "Dec 18, 08:30". "" when Slurm gave no estimate. */
export function startEstimate(start?: string, nowMs: number = Date.now()): string {
  if (!start) return ''
  const at = new Date(start)
  if (Number.isNaN(at.getTime())) return ''
  const mins = Math.round((at.getTime() - nowMs) / 60_000)
  const clock = clockOf(at)
  if (mins <= 1) return t('clusters.jobs.startTime.anyMoment')
  if (mins < 90) return t('clusters.jobs.startTime.inMinutes', { minutes: mins, clock })
  const now = new Date(nowMs)
  if (mins < 24 * 60 && sameDay(at, now)) {
    return t('clusters.jobs.startTime.inSpan', { span: hourSpan(mins), clock })
  }
  if (isTomorrow(at, now)) return t('clusters.jobs.startTime.tomorrow', { clock })
  const day = at.toLocaleDateString(locale(), { month: 'short', day: 'numeric' })
  return t('clusters.jobs.startTime.onDay', { day, clock })
}

/** Compact label for table cells and terminal status bars: "any moment", "~12 min", "~2 h 15 min", "tomorrow 08:30", "Dec 18". */
export function shortStartEstimate(start?: string, nowMs: number = Date.now()): string {
  if (!start) return ''
  const at = new Date(start)
  if (Number.isNaN(at.getTime())) return ''
  const mins = Math.round((at.getTime() - nowMs) / 60_000)
  if (mins <= 1) return t('clusters.jobs.startTime.shortAnyMoment')
  if (mins < 90) return t('clusters.jobs.startTime.shortMinutes', { minutes: mins })
  const now = new Date(nowMs)
  if (mins < 24 * 60 && sameDay(at, now)) {
    return t('clusters.jobs.startTime.shortSpan', { span: hourSpan(mins) })
  }
  if (isTomorrow(at, now)) return t('clusters.jobs.startTime.shortTomorrow', { clock: clockOf(at) })
  return at.toLocaleDateString(locale(), { month: 'short', day: 'numeric' })
}

/** Sentence for the cluster card / waiting screen while a node request sits in Slurm's queue. */
export function waitingNote(start?: string, reason?: string, nowMs: number = Date.now()): string {
  const when = startEstimate(start, nowMs)
  const why = reason?.trim() || ''
  if (when && why) return t('clusters.card.waitingEstimateWhy', { reason: why, when })
  if (when) return t('clusters.card.waitingEstimate', { when })
  if (why) return t('clusters.card.waitingReason', { reason: why })
  return t('clusters.card.waitingForNode')
}
