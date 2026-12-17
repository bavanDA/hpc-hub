import { describe, expect, it } from 'vitest'

import { t } from '../../i18n'
import { shortStartEstimate, startEstimate, waitingNote } from './startTime'

describe('estimated start time formatting', () => {
  const now = new Date('2026-12-16T20:00:00-05:00').getTime()

  it('returns empty when Slurm gives no estimate or bad text', () => {
    for (const bad of ['', undefined, 'N/A', 'Unknown', 'not-a-date']) {
      expect(startEstimate(bad, now)).toBe('')
      expect(shortStartEstimate(bad, now)).toBe('')
    }
  })

  it('says any moment when 1 minute or less away', () => {
    expect(startEstimate('2026-12-16T20:00:40-05:00', now)).toBe('any moment now')
    expect(shortStartEstimate('2026-12-16T20:00:40-05:00', now)).toBe('any moment')
  })

  it('shows minutes and clock time when under 90 minutes away', () => {
    expect(startEstimate('2026-12-16T20:15:00-05:00', now)).toMatch(/^in about 15 min \(.+\)$/)
    expect(shortStartEstimate('2026-12-16T20:15:00-05:00', now)).toBe('~15 min')
  })

  it('converts a cluster timezone offset accurately (e.g. Pacific time cluster viewed from Eastern)', () => {
    // 17:20 PST (-08:00) == 20:20 EST (-05:00) -> 20 minutes after `now`
    expect(startEstimate('2026-12-16T17:20:00-08:00', now)).toMatch(/^in about 20 min \(.+\)$/)
    expect(shortStartEstimate('2026-12-16T17:20:00-08:00', now)).toBe('~20 min')
  })

  it('shows hours on the same day, tomorrow, or a calendar date for longer waits', () => {
    const localMorning = new Date(2026, 11, 16, 9, 0, 0).getTime()
    const twoHoursLater = new Date(2026, 11, 16, 11, 15, 0).toISOString()
    expect(startEstimate(twoHoursLater, localMorning)).toMatch(/^in about 2 h 15 min \(.+\)$/)
    expect(shortStartEstimate(twoHoursLater, localMorning)).toBe('~2 h 15 min')

    const tomorrow = new Date(2026, 11, 17, 8, 30, 0).toISOString()
    expect(startEstimate(tomorrow, localMorning)).toMatch(/^tomorrow at .+$/)
    expect(shortStartEstimate(tomorrow, localMorning)).toMatch(/^tomorrow .+$/)

    const later = new Date(2026, 11, 20, 8, 30, 0).toISOString()
    expect(startEstimate(later, localMorning)).toMatch(/Dec 20, .+/)
    expect(shortStartEstimate(later, localMorning)).toBe('Dec 20')
  })

  it('builds the cluster card waiting note with estimate, reason, or fallback', () => {
    expect(waitingNote('2026-12-16T20:15:00-05:00', 'Waiting: not enough free nodes yet', now))
      .toMatch(/^Waiting: not enough free nodes yet\. Estimated start: in about 15 min \(.+\)\.$/)
    expect(waitingNote('2026-12-16T20:15:00-05:00', '', now))
      .toMatch(/^Estimated start: in about 15 min \(.+\)\.$/)
    expect(waitingNote('', 'Waiting: higher-priority jobs go first', now))
      .toBe('Waiting: higher-priority jobs go first.')
    expect(waitingNote('', '', now)).toContain('Waiting for a free node')
  })

  it('joins the node dialog sentence without a dash', () => {
    // "Job 812345 is still waiting in the queue, estimated start in about 15 min (20:15)."
    expect(t('clusters.card.waitingEstimateInline', { when: 'in about 15 min' })).toBe(', estimated start in about 15 min')
  })
})
