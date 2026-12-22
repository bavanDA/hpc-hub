// What the question says before a job is cancelled: which tasks of an array, and whether anything has run yet.
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { call } from '../../rpc'
import type { Job } from '../../types/jobs'
import type { AlertDialog } from '../ui/AlertDialog'
import { CancelDialog } from './CancelDialog'
import { CancelManyDialog } from './CancelManyDialog'
import { PickedBar } from './PickedBar'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('../useToast', () => ({ useToast: () => () => {} }))
// the dialog as it is, and what its red button does
const acts: (() => void)[] = []
vi.mock('../ui/AlertDialog', async (original) => {
  const real = await original<{ AlertDialog: typeof AlertDialog }>()
  return { AlertDialog: (p: Parameters<typeof AlertDialog>[0]) => { acts.push(p.onAct); return real.AlertDialog(p) } }
})
vi.mock('../ui/OnTop', () => ({ OnTop: ({ children }: { children: ReactNode }) => children }))

const job = (over: Partial<Job>): Job => ({
  job_id: '812345', name: 'sweep', user: 'jdoe', partition: 'general', state: 'PENDING', elapsed: '0:00',
  limit: '4:00:00', cpus: '1', mem: '4G', where: '(Priority)', qos: '', billing: 1, factor: 1, gpu: '', from_app: false,
  su_spent: 0, su_max: 4, su: '0.0 / 4', seconds: 0, limit_seconds: 14_400, elapsed_text: '', limit_text: '4 h',
  reason: 'Waiting: higher-priority jobs go first', qos_shown: '', cancellable: true, ...over,
})
const noop = () => {}
const one = (over: Partial<Job>) => renderToStaticMarkup(
  <CancelDialog cluster="wulver" job={job(over)} appJob="" onClose={noop} onDone={noop} />)

describe('cancelling', () => {
  it('names every task of an array it cancels, also of a long list', () => {
    const ids = Array.from({ length: 20 }, (_, i) => 1001 + 2 * i)
    const said = one({ job_id: `812345_[${ids.join(',')}%2]` })
    expect(said).toContain(`This cancels 20 tasks of the array: ${ids.join(', ')}.`)
    expect(said).toContain('Cancel 20 tasks</button>')
  })
  it('says nothing about tasks for one job', () => {
    expect(one({})).toContain('still waiting in the queue')
    expect(one({})).toContain('Cancel job</button>')
    expect(one({})).not.toContain('tasks of the array')
  })
  it('says what has run: nothing while the node powers up, something for a paused job', () => {
    expect(one({ state: 'CONFIGURING', where: 'n0042' })).toContain('Its node is starting up. Nothing has run yet.')
    expect(one({ state: 'SUSPENDED', elapsed: '1:12:05' })).toContain('It has run 1 h 12 min.')
  })
  it('says how many tasks each array has when several go at once', () => {
    const said = renderToStaticMarkup(<CancelManyDialog cluster="wulver" appJob="" onClose={noop} onDone={noop}
      jobs={[job({ job_id: '812345_[1,3,7]' }), job({ job_id: '812346', name: 'fit' })]} />)
    expect(said).toContain('sweep (3 tasks), fit.')
  })
})

/** The ids sent to jobs.cancel once the red button is pressed. */
const sent = () => {
  acts.at(-1)!()
  return vi.mocked(call).mock.calls.filter(([m]) => m === 'jobs.cancel')
    .map(([, p]) => (p as { job_id: string }).job_id)
}
const many = (...jobs: Partial<Job>[]) => renderToStaticMarkup(
  <CancelManyDialog cluster="wulver" appJob="" onClose={noop} onDone={noop} jobs={jobs.map(job)} />)

// The computer and the phone show these same two dialogs (mobile/src/screens/Jobs.tsx).
describe('cancelling a job of several parts, 812345+0 and 812345+1', () => {
  beforeEach(() => { acts.length = 0; vi.mocked(call).mockReset().mockResolvedValue({ gone: true }) })

  it.each([['812345+0', 'RUNNING'], ['812345+0', 'PENDING'], ['812345+1', 'PENDING']])(
    'says all parts stop, and cancels the job: %s, %s', (job_id, state) => {
      const said = one({ job_id, state })
      expect(said).toContain('This cancels all parts of job 812345, not only this one.')
      expect(said).toContain('Cancel all parts</button>')
      expect(sent()).toEqual(['812345'])
    })
  it('cancels only a later part that runs, and says so', () => {
    const said = one({ job_id: '812345+1', state: 'RUNNING' })
    expect(said).toContain('This cancels only part 812345+1. The other parts of job 812345 go on.')
    expect(said).toContain('Cancel this part</button>')
    expect(sent()).toEqual(['812345+1'])
  })
  it('says nothing about parts for other jobs', () => {
    expect(one({}) + one({ job_id: '812345_7' }) + many({}, { job_id: '812346' })).not.toMatch(/\bparts?\b/)
  })

  it('cancels a job once when several of its parts are ticked', () => {
    for (const state of ['PENDING', 'RUNNING']) {
      vi.mocked(call).mockClear()
      const said = many({ job_id: '812345+1', state }, { job_id: '812345+0', state }, { job_id: '812400', name: 'fit' })
      expect(said).toContain('Cancel 2 jobs?')
      expect(said).toContain('sweep (all parts), fit.')
      expect(said).toContain('This cancels all parts of job 812345, also those you didn&#x27;t tick.')
      expect(sent()).toEqual(['812345', '812400'])
    }
  })
  it('counts them the same in the bar and in the question', () => {
    const bar = (...jobs: Partial<Job>[]) =>
      renderToStaticMarkup(<PickedBar chosen={jobs.map(job)} onClear={noop} onCancel={noop} />)
    const parts = [0, 1, 2].map((k) => ({ job_id: `812345+${k}` }))
    expect(many(...parts)).toContain('Cancel 1 job?')
    expect(bar(...parts)).toMatch(/1 job picked[^]*Cancel job<\/button>/)
    expect(many(...parts, {})).toContain('Cancel 2 jobs?')
    expect(bar(...parts, {})).toMatch(/2 jobs picked[^]*Cancel 2 jobs<\/button>/)
  })
  it('cancels a waiting part with all of its job, and running later parts alone', () => {
    const said = many({ job_id: '812345+1' }, { job_id: '812400+1', state: 'RUNNING', name: 'fit' },
      { job_id: '812400+2', state: 'RUNNING', name: 'plot' }, { job_id: '812500+0', state: 'RUNNING', name: 'big' })
    expect(said).toContain('sweep (all parts), fit (only part 812400+1), plot (only part 812400+2), big (all parts).')
    expect(said).toContain('all parts of these 2 jobs, also those you didn&#x27;t tick: 812345, 812500.')
    expect(sent()).toEqual(['812345', '812400+1', '812400+2', '812500'])
  })
})
