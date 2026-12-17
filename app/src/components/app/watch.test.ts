// The job watch asks each signed-in cluster for your jobs every minute. A server without Slurm has none: asking it
// only failed ("doesn't have Slurm") and put a traceback in the log each minute.
import { describe, expect, it, vi } from 'vitest'

import type { Cluster, Session } from '../../types/clusters'
import { watchedJobs } from './watch'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('./notify', () => ({ notify: vi.fn() }))
vi.mock('../../hooks', () => ({ useEvent: () => {} }))
vi.mock('../clusters/store', () => ({ useClusters: () => ({ clusters: [], sessions: {} }) }))

const cluster = (id: string, extra: Partial<Cluster> = {}) => ({ id, name: id, ...extra }) as Cluster
const session = (id: string, extra: Partial<Session> = {}): Session =>
  ({ id, state: 'Connected', connected: true, ...extra })

describe('the clusters the job watch looks at', () => {
  it('leaves out a server without Slurm, and the ones not signed in', () => {
    const clusters = [cluster('wulver'), cluster('srv-lab', { kind: 'server', slurm: false }),
      cluster('srv-gpu', { kind: 'server', slurm: true }), cluster('yale')]
    const sessions = { wulver: session('wulver', { job: '812345' }), 'srv-lab': session('srv-lab', { slurm: false }),
      'srv-gpu': session('srv-gpu', { slurm: true }), yale: session('yale', { state: 'Disconnected', connected: false }) }
    expect(watchedJobs(clusters, sessions)).toBe('wulver:812345 srv-gpu:')
  })

  it('goes by what the sign-in found on a server', () => {
    const clusters = [cluster('srv-lab', { kind: 'server', slurm: true })]
    expect(watchedJobs(clusters, { 'srv-lab': session('srv-lab', { slurm: false }) })).toBe('')
  })
})
