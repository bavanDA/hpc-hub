import { describe, expect, it } from 'vitest'

import type { Purge } from '../../types/backup'
import { done, missing, risk, space } from './copy'

const GB = 1024 ** 3

describe('risk', () => {
  it('counts the files at risk', () => {
    expect(risk.headline(1234, 14)).toBe('1,234 files in scratch will be deleted in the next 14 days')
    expect(risk.headline(0, 14)).toBe('Nothing in scratch gets deleted in the next 14 days')
  })
  it('says when the first ones go', () => {
    expect(risk.sub(2 * GB, 1, null)).toBe('2.0 GB in 1 folder.')
    expect(risk.sub(2 * GB, 3, 0)).toBe('2.0 GB in 3 folders. Some could go any day now.')
    expect(risk.sub(2 * GB, 3, 1)).toBe('2.0 GB in 3 folders. The first ones go tomorrow.')
  })
  it('names how days are counted', () =>
    expect(risk.basis('wulver', { basis: 'atime' } as Purge)).toBe('Days are counted from when each file was last opened.'))
})

describe('space', () => {
  it('says what gets replaced', () => {
    expect(space.replaced(0)).toBe('Nothing in project gets replaced.')
    expect(space.replaced(3)).toMatch(/^3 files in project are older/)
  })
  it('counts busy files', () => {
    expect(space.busy(1)).toBe('1 file is busy and will be copied next time.')
    expect(space.busy(2)).toBe('2 files are busy and will be copied next time.')
  })
  it('says which names come for the first time', () => {
    expect(space.firstTime(1)).toMatch(/^1 file whose name begins with # or ; is copied for the first time/)
    expect(space.firstTime(3)).toMatch(/^3 files whose names begin with # or ; are copied for the first time/)
  })
  it('says about when the trial has not run', () => {
    expect(space.uses('3 GB', false)).toBe('This copy uses about 3 GB of your project folder.')
    expect(space.uses('3 GB', true)).toBe('This copy uses 3 GB of your project folder.')
  })
})

describe('done', () => {
  it('names how files were checked', () => {
    expect(done.checked({ verified: 'checksum' })).toMatch(/^Every copied file was checked against/)
    expect(done.checked({ verified: 'quick' })).toMatch(/^Every copied file was checked by size and date/)
    const big = done.checked({ verified: 'quick', by_date_count: 1200 })
    expect(big).toMatch(/by size and date.* 1,200 files are newer in project or were no longer in scratch/)
    expect(big).not.toMatch(/Every copied file/)
    expect(done.checked({ verified: 'checksum', by_date_count: 0 })).toMatch(/^Every copied file/)
    const partly = done.checked({ verified: 'checksum', by_date_count: 1200 })
    expect(partly).toMatch(/1,200 files were checked by size and date only/)
    expect(partly).not.toMatch(/Every copied file/)
    expect(done.checked({ verified: 'checksum', by_date_count: 5, scratch_empty: true })).toMatch(/^All of these files had been copied before/)
  })
  it('counts files still being written', () => {
    expect(done.busy(1)).toBe('1 file was still being written by a job. Copy it after the job ends.')
    expect(done.busy(4)).toBe('4 files were still being written by a job. Copy them after the job ends.')
  })
  it('counts all files that are not in project, also where the list was cut', () => {
    const old = { copied_files: 9, bytes: 1, verified: 'quick' as const, mismatches: 1, busy: ['a', 'b'],
      failed: [{ path: '/s/c', why: 'Permission denied (13)' }], notes_path: '' }
    expect(missing(old)).toMatchObject({ busy: 2, failed: 1, differ: 0, gone: 0, more: 0 })  // no counts
    const cut = missing({ ...old, busy_count: 700, failed_count: 1, differ: ['d'], differ_count: 600, gone: ['e'], gone_count: 1 })
    expect(cut).toMatchObject({ busy: 700, failed: 1, differ: 600, gone: 1, more: 698 + 599 })
    expect(cut.rows.map((r) => r[0])).toEqual(['a', 'b', '/s/c', 'd', 'e'])
    expect(cut.rows[4][1]).toBe('No longer in scratch')
    expect(done.more(1297)).toBe('and 1,297 more files')
  })
  it('counts files that do not match', () =>
    expect(done.mismatch(1)).toBe('1 file does not match the one in scratch.'))
})
