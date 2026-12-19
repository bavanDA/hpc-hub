import { describe, expect, it } from 'vitest'

import type { Job } from '../../types/jobs'
import { nodeJob } from '../terminals/nodeJob'
import { filterJobs, type SortKey, sortJobs } from './format'

// A job after a wake, the world where Slurm and the backend's jobs.list still have it (tests/trace/test_wake_*.py
// hold the worlds where it ended, or where a poll got no answer): the page and the terminal bar must still show it.
const job = (over: Partial<Job>): Job => ({
  job_id: '812345', name: 'hpc-hub-claude', user: 'jdoe', partition: 'general', state: 'RUNNING', elapsed: '',
  limit: '', cpus: '4', mem: '16G', where: 'n0042', qos: 'standard', billing: 0, factor: 1, gpu: '', from_app: true,
  su_spent: 0, su_max: 0, su: '', seconds: 3600, limit_seconds: 4 * 3600, elapsed_text: '', limit_text: '',
  reason: '', qos_shown: '', cancellable: true, ...over,
})
const TAB = 'hpchub-claude-812345-3f2a9c1e'
const KEYS: SortKey[] = ['id', 'name', 'user', 'queue', 'state', 'time', 'res', 'su', 'where']

describe('a job the backend still lists after a wake', () => {
  it('stays in the Jobs page with no filter, whatever the sort', () => {
    const list = [job({}), job({ job_id: '812346', state: 'PENDING', where: '(Priority)', reason: 'Priority' })]
    for (const key of KEYS) {
      for (const desc of [true, false]) {
        expect(sortJobs(filterJobs(list, '', ''), key, desc).map((j) => j.job_id).sort()).toEqual(['812345', '812346'])
      }
    }
  })

  it('the terminal bar says it runs', () => {
    expect(nodeJob(TAB, 'n0042', [job({})])!.state).toBe('running')
    expect(nodeJob('hpchub-term-1219-101010', 'n0042', [job({})])!.id).toBe('812345')
  })

  it('a read that failed is not an ended job', () => {
    expect(nodeJob(TAB, 'n0042', null)!.state).toBe('unknown')
  })

  // Slurm's CONFIGURING: the job has its nodes and they are still starting. squeue lists it, jobs.list passes it
  // on, and the app's own watch.ts LIVE counts it live, but nodeJob's of() knows only PENDING, RUNNING, COMPLETING
  // and SUSPENDED, so the bar says the job ended. Kept as a test that fails until nodeJob counts it.
  it.fails('a job whose nodes are still starting is not ended', () => {
    expect(nodeJob(TAB, 'n0042', [job({ state: 'CONFIGURING', where: 'n0042' })])!.state).not.toBe('ended')
  })
})
