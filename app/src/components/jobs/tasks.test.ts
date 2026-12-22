// An array's waiting tasks are one row of the list, "123_[1,3-7%2]" (tests/compute/test_job_ids.py has the backend's side).
import { describe, expect, it } from 'vitest'

import { arrayTasks, jobPart, shortId } from './tasks'

describe('arrayTasks', () => {
  it.each([
    ['812345_[4]', 1, '4'],
    ['812345_[1,3,7]', 3, '1, 3, 7'],
    ['812345_[3-6%2]', 4, '3-6'],
    ['812345_[1-9:4]', 3, '1, 5, 9'],
    ['812345_[1-9:2]', 5, '1, 3, 5, 7, 9'],
    ['812345_[1,3,5,7,9]', 5, '1, 3, 5, 7, 9'],
    ['812345_[1-10:4%1]', 3, '1, 5, 9'],
    ['812345_[0,2-3,8-9%12]', 5, '0, 2-3, 8-9'],
  ])('%s is %i tasks', (id, count, list) => expect(arrayTasks(id)).toEqual({ count, list }))

  it('is nothing for one job, one task, or a list cut short', () => {
    for (const id of ['812345', '812345_7', '812345+1', '812345_[1001,1003,10', '812345_[1,3,...]', '812345_[1,]',
      '812345_[3-1]', '812345_[1-9:0]', '812345_[1:2]', '']) expect(arrayTasks(id), id).toBeNull()
  })
})

describe('shortId', () => {
  it('keeps a long list of tasks from filling the row', () => {
    expect(shortId('812345_[1001,1003,1007,1012,1020]')).toBe('812345_[1001,1003,1007,…]')
  })
  it('leaves other ids as they are', () => {
    for (const id of ['812345', '812345_7', '812345_[1-99:2]', '812345_[1000001-1000999%12]']) expect(shortId(id)).toBe(id)
  })
})

describe('jobPart', () => {
  it.each([
    ['812345+0', 'RUNNING', true], ['812345+0', 'PENDING', true], ['812345+1', 'PENDING', true],
    ['812345+1', 'REQUEUE_HOLD', true], ['812345+1', 'RUNNING', false], ['812345+12', 'CONFIGURING', false],
  ])('%s, %s: all parts stop: %s', (job_id, state, whole) =>
    expect(jobPart({ job_id, state })).toEqual({ job: '812345', whole }))
  it('is nothing for a job without parts', () => {
    for (const job_id of ['812345', '812345_7', '812345_[1,3]', '']) expect(jobPart({ job_id, state: 'PENDING' })).toBeNull()
  })
})
