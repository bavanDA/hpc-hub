// The Usage left card's times, in the app's words: "5 min ago", "resets today 3:00 PM".
import { t } from '../../i18n'

export function agoText(ts: number): string {
  if (!ts) return ''
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - ts))
  if (secs < 60) return t('terminals.chat.usage.justNow')
  const mins = Math.floor(secs / 60)
  if (mins < 60) return t('terminals.chat.usage.minAgo', { n: mins })
  const hrs = Math.floor(mins / 60)
  if (hrs < 48) return t('terminals.chat.usage.hoursAgo', { n: hrs })
  return t('terminals.chat.usage.daysAgo', { n: Math.floor(hrs / 24) })
}

export function whenText(ts: number): string {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  if (sameDay) return t('terminals.chat.usage.today', { time })
  if (Math.abs(d.getTime() - now.getTime()) > 6 * 86400 * 1000) {
    const date = d.toLocaleDateString([], { month: 'short', day: 'numeric' })
    return t('terminals.chat.usage.dateTime', { date, time })
  }
  const day = d.toLocaleDateString([], { weekday: 'short' })
  return t('terminals.chat.usage.dayTime', { day, time })
}

/** The window shown on the header button: the most constrained active window (lowest % left), so a depleted
 *  5-hour limit (0%) isn't hidden behind a nearly-full weekly limit (99%). */
export function buttonWindow<T extends { left: number; reset_since: boolean }>(windows: T[] | undefined): T | undefined {
  if (!windows?.length) return undefined
  const active = windows.filter((w) => !w.reset_since)
  return active.length
    ? active.reduce((low, w) => (w.left < low.left ? w : low), active[0])
    : windows[0]
}

/** A window as it stands now: once its reset time has passed, the number read before it no longer holds. */
export function windowNow<T extends { resets_at: number; reset_since: boolean }>(w: T): T {
  return !w.reset_since && w.resets_at > 0 && w.resets_at * 1000 <= Date.now() ? { ...w, reset_since: true } : w
}

/** Is HPC Hub in use? A card left open for hours doesn't go on asking the agents. */
export const inUse = (last: number, now = Date.now()) => now - last < 10 * 60_000

/** Where the card goes under its button (at) in a window of this size: never over the lower or the left edge. */
export function cardPlace(at: { bottom: number; right: number }, size: { width: number; height: number }) {
  const width = Math.min(380, size.width - 16)
  return { width, maxHeight: Math.max(160, size.height - at.bottom - 14), right: Math.min(0, at.right - width - 8) }
}
