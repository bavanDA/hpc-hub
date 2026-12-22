// A job's GPUs in its row: 2026-12-09 report, "some of these jobs are GPUs, but it shows all of them as CPUs".
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import phoneRow from '../../../../mobile/src/parts/jobs/JobList.tsx?raw'
import type { Job } from '../../types/jobs'
import { COLUMNS } from './columns'
import { JobRow } from './JobRow'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))

const job = (gpu: string): Job => ({
  job_id: '812345', name: 'train', user: 'jdoe', partition: 'gpu', state: 'RUNNING', elapsed: '1:00:00',
  limit: '4:00:00', cpus: '8', mem: '64G', where: 'n0042', qos: '', billing: 8, factor: 1, gpu, from_app: false,
  su_spent: 8, su_max: 32, su: '8.0 / 32', seconds: 3600, limit_seconds: 14_400, elapsed_text: '1 h', limit_text: '4 h',
  reason: '', qos_shown: '', cancellable: true,
})
const noop = () => {}
const html = (gpu: string) => renderToStaticMarkup(<table><tbody><JobRow job={job(gpu)} cols={COLUMNS}
  anyCancel={false} picked={false} onPick={noop} onOpen={noop} onCancel={noop} /></tbody></table>)

describe('a job row', () => {
  it('names the GPUs under the CPUs and memory', () => {
    expect(html('2 × A100')).toMatch(/8 · 64 GB.*2 × A100/)
  })
  it('says nothing about GPUs for a job without one', () => {
    expect(html('')).toContain('8 · 64 GB</td>')
  })
  it('has GPUs in the heading, so a job without them reads as CPUs only', () => {
    expect(en.clusters.jobs.columns.res).toMatch(/GPU/)
  })
  it('names them on the phone too', () => {
    expect(phoneRow).toContain('{j.gpu && ')
  })
  const waiting = (over: Partial<Job>) => renderToStaticMarkup(<table><tbody><JobRow cols={COLUMNS}
    job={{ ...job(''), state: 'PENDING', elapsed: '0:00', elapsed_text: '', where: '(Resources)',
      reason: 'Waiting: not enough free nodes yet', ...over }}
    anyCancel={false} picked={false} onPick={noop} onOpen={noop} onCancel={noop} /></tbody></table>)

  it('shows when a waiting job may start, with why it waits under it', () => {
    expect(en.clusters.jobs.columns.where).toBe('Node or estimated start')
    const out = waiting({ estimated_start: new Date(Date.now() + 12 * 60_000).toISOString() })
    expect(out).toMatch(/In about 1[12] min.*Not enough free nodes yet/)
    expect(out).toContain('Estimated start:')
    expect(out).toContain('not started')
  })
  it('keeps the reason of a waiting job without an estimate: a held one, or one that can never start', () => {
    expect(waiting({ estimated_start: '' })).toMatch(/Not estimated.*Not enough free nodes yet/)
    expect(waiting({ reason: "Won't start: longer than this queue allows" })).toContain('Won&#x27;t start: longer than this queue allows')
  })
  it('says nothing about a reason Slurm did not give', () => {
    expect(waiting({ reason: '' })).toMatch(/Not estimated<\/span><\/td>/)
  })
  it('shows a running job\'s node', () => {
    expect(html('')).toContain('n0042')
    expect(html('')).not.toContain('Not estimated')
  })
})
