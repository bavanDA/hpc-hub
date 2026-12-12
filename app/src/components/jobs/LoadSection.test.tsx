// 2026-12-12: how busy the cluster is, over the Jobs list, as OnDemand's System Status shows it
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { Load } from '../../types/jobs'

const given: { data: Load | null; error: string } = { data: null, error: '' }
vi.mock('../../hooks', () => ({ useCall: () => ({ data: given.data, error: given.error, loading: false, reload: () => {} }) }))
vi.mock('../../rpc', () => ({ call: () => Promise.resolve({}), on: () => () => {} }))
vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })

const load: Load = { running: 270, pending: 1399, rows: [
  { partition: 'general', gpu: '', unit: 'cores', used: 9737, total: 12032, nodes_used: 94, nodes_total: 94, offline: 3, up: true, order: 0 },
  { partition: 'gpu', gpu: 'A100', unit: 'GPUs', used: 80, total: 80, nodes_used: 20, nodes_total: 20, offline: 0, up: true, order: 1 },
  { partition: 'gpu', gpu: 'A100, 10 GB slice', unit: 'slices', used: 30, total: 64, nodes_used: 4, nodes_total: 4, offline: 0, up: true, order: 1 },
  { partition: 'bigmem', gpu: '', unit: 'cores', used: 0, total: 256, nodes_used: 0, nodes_total: 2, offline: 0, up: false, order: 2 },
] }

const html = async () => {
  const { LoadSection } = await import('./LoadSection')
  return renderToStaticMarkup(<LoadSection cluster="wulver" />).replaceAll('&#x27;', "'")
}

describe('the cluster load panel', () => {
  it('counts the jobs running and waiting, and shows each queue with its share in use', async () => {
    given.data = load
    const out = await html()
    expect(out).toContain('270 jobs running · 1,399 waiting')
    expect(out).toMatch(/general[\s\S]*?9,737<\/b> \/ <b[^>]*>12,032<\/b> cores in use[\s\S]*?2,295 available/)
    expect(out).toContain('81% in use')
    expect(out).toContain('94 / 94 nodes in use, 3 offline')
    expect(out).toMatch(/aria-valuenow="81"/)
  })

  it('a GPU queue has a row per GPU type, in GPUs or slices, red when all are taken', async () => {
    given.data = load
    const out = await html()
    expect(out).toMatch(/gpu<span[^>]*>A100<\/span>[\s\S]*?80<\/b> \/ <b[^>]*>80<\/b> GPUs in use/)
    expect(out).toContain('64</b> slices in use')
    expect(out).toContain('bg-bad-dot')  // the A100s, 100 %
    expect(out).toContain('bg-warn-dot')  // general, 81 %
    expect(out).toContain('bg-ok-dot')  // the slices, 47 %
  })

  it('leaves out the queues unticked in its Queues list, remembered for the cluster', async () => {
    given.data = load
    const { QUEUES_KEY } = await import('./load')
    const store: Record<string, string> = {}
    ;(globalThis as { localStorage?: unknown }).localStorage = {
      getItem: (k: string) => store[k] ?? null, setItem: (k: string, v: string) => { store[k] = v } }
    try {
      expect(await html()).toContain('aria-label="Queues"')
      store[`${QUEUES_KEY}.wulver`] = '["gpu"]'
      const out = await html()
      expect(out).toContain('general')
      expect(out).not.toContain('A100')
      store[`${QUEUES_KEY}.wulver`] = '["gpu","general","bigmem"]'
      expect(await html()).toContain('Every queue is unticked in the Queues list.')
    } finally { delete (globalThis as { localStorage?: unknown }).localStorage }
  })

  it('says when a queue is down, and when the load could not be read', async () => {
    given.data = load
    expect(await html()).toContain('>Down<')
    given.data = null
    given.error = 'ssh: timed out'
    expect(await html()).toContain('Could not read how busy the cluster is: ssh: timed out')
  })
})
