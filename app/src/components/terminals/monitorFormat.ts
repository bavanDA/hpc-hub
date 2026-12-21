import { t } from '../../i18n'

// in the app's units: kB, "2 h 47 min"
const UNITS = ['B', 'kB', 'MB', 'GB', 'TB']

export function size(n: number): string {
  let i = 0
  while (n >= 1000 && i < UNITS.length - 1) { n /= 1000; i++ }
  let text = i === 0 || n >= 100 ? n.toFixed(0) : n.toFixed(1)
  // rounding can reach 1000 (999.6 kB): that is the next unit's 1.0
  if (Number(text) >= 1000 && i < UNITS.length - 1) { n /= 1000; i++; text = n.toFixed(1) }
  return `${text} ${UNITS[i]}`
}

export const rate = (n: number | null) => (n === null ? '...' : `${size(n)}/s`)

export function duration(seconds: number): string {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return days ? t('terminals.time.daysHours', { days, hours }) : hours ? t('terminals.time.hoursMinutes', { hours, minutes })
    : t('terminals.time.minutes', { minutes })
}

export type Level = '' | 'warn' | 'high'
export const level = (percent: number | null): Level => (percent === null || percent < 80 ? '' : percent < 90 ? 'warn' : 'high')

export function usedOf(used: number, total: number): string {
  const [a, unitA] = size(used).split(' ')
  const b = size(total)
  return unitA === b.split(' ')[1] ? `${a} / ${b}` : `${size(used)} / ${b}`
}

// a level, not an error: bold and the text color, never red
export const COLORS: Record<Level, string> = { '': '', warn: 'text-text', high: 'font-semibold text-text' }
