// What the question says before a job is cancelled: which tasks of an array, and whether anything has run yet.
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { Job } from '../../types/jobs'
import { CancelDialog } from './CancelDialog'
import { CancelManyDialog } from './CancelManyDialog'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('../useToast', () => ({ useToast: () => () => {} }))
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
