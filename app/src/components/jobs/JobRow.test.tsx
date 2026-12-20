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
  it('shows the estimated start time instead of wait reason in the where column for a pending job', () => {
    expect(en.clusters.jobs.columns.where).toBe('Node or estimated start')
    const soon = new Date(Date.now() + 12 * 60_000).toISOString()
    const pendingWithEst = { ...job(''), state: 'PENDING', elapsed: '0:00', elapsed_text: '', where: '(Resources)',
      reason: 'Waiting: not enough free nodes yet', estimated_start: soon }
    const out = renderToStaticMarkup(<table><tbody><JobRow job={pendingWithEst} cols={COLUMNS}
      anyCancel={false} picked={false} onPick={noop} onOpen={noop} onCancel={noop} /></tbody></table>)
    expect(out).toMatch(/In about 1[12] min/)
    expect(out).toContain('Estimated start:')
    expect(out).not.toContain('Not enough free nodes yet')
    expect(out).toContain('not started')
    const pendingWithoutEst = { ...pendingWithEst, estimated_start: '' }
    const fallback = renderToStaticMarkup(<table><tbody><JobRow job={pendingWithoutEst} cols={COLUMNS}
      anyCancel={false} picked={false} onPick={noop} onOpen={noop} onCancel={noop} /></tbody></table>)
    expect(fallback).toContain('Not estimated')
    expect(fallback).not.toContain('Not enough free nodes yet')
  })
})
