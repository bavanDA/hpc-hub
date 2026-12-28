import { locale, t } from '../../i18n'
import { shortName as short } from '../clusters/loginCopy'

const GB = 1024 ** 3

/** "38.2 GB", "260 GB", "1.62 TB" */
export function gb(bytes: number): string {
  const g = bytes / GB
  return g >= 0.1 ? gbOf(g) : `${Math.max(1, Math.round(bytes / 1024 ** 2))} MB`
}

/** The same for numbers already in GB (space checks). Each form is picked on the number as it is shown, so 999.6 GB
 *  is "0.98 TB" (not "1000 GB") and 99.96 GB is "100 GB" (not "100.0 GB"). */
export function gbOf(g: number): string {
  if (Math.round(g) >= 1000) return `${(g / 1024).toFixed(2)} TB`
  return Number(g.toFixed(1)) >= 100 ? `${Math.round(g)} GB` : `${g.toFixed(1)} GB`
}

export function count(n: number): string {
  return n.toLocaleString(locale())
}

/** When a copy ended, from seconds since 1970: "Dec 22, 2026, 5:30 PM"; nothing when that isn't known. */
export function time(seconds?: number): string {
  return seconds ? new Date(seconds * 1000).toLocaleString(locale(), { dateStyle: 'medium', timeStyle: 'short' }) : ''
}

/** "Wulver (NJIT)" -> "Wulver" */
export function shortName(name: string): string {
  return short({ name })
}

function day(days: number): string {
  const d = new Date(Date.now() + days * 86_400_000)
  return d.toLocaleDateString(locale(), { weekday: 'long', month: 'short', day: 'numeric' })
}

/** "in 5 days, on Friday, Nov 6", "tomorrow", "any day now" */
export function when(days: number | null): string {
  if (days == null) return ''
  if (days <= 0) return t('clusters.backup.when.anyDay')
  if (days === 1) return t('clusters.backup.when.tomorrow')
  return t('clusters.backup.when.inDays', { days, day: day(days) })
}
