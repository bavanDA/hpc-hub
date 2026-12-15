import { afterEach, describe, expect, it, vi } from 'vitest'

import { agoText, whenText } from './usageTimes'

describe('Usage left times', () => {
  afterEach(() => { vi.useRealTimers() })

  it('says how long ago in the words file', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 14, 15, 0, 0))
    const now = Date.now() / 1000
    expect(agoText(now - 10)).toBe('just now')
    expect(agoText(now - 5 * 60)).toBe('5 min ago')
    expect(agoText(now - 3 * 3600)).toBe('3 h ago')
    expect(agoText(now - 3 * 86400)).toBe('3 d ago')
    expect(agoText(0)).toBe('')
  })

  it('names today, weekday within 6 days, or calendar date when older', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 14, 15, 0, 0))
    expect(whenText(new Date(2026, 11, 14, 18, 30).getTime() / 1000)).toMatch(/^today /)
    expect(whenText(new Date(2026, 11, 16, 18, 30).getTime() / 1000)).not.toMatch(/^today /)
    // the calendar date in the machine's own words (Oct 6, 6. Okt., ...), so any locale passes
    const older = new Date(2026, 9, 6, 19, 30)
    expect(whenText(older.getTime() / 1000)).toContain(older.toLocaleDateString([], { month: 'short', day: 'numeric' }))
  })
})
