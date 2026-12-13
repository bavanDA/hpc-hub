// 2026-12-12: how busy the cluster is, in Usage's Queues tab, as OnDemand's System Status shows it
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it } from 'vitest'

import type { Busy } from '../../types/usage'
import { QUEUES_KEY } from './busy'
import { LoadTab } from './LoadTab'

const busy: Busy = { running: 270, pending: 1399, rows: [
  { partition: 'general', gpu: '', unit: 'cores', used: 9737, total: 12032, nodes_used: 94, nodes_total: 94, offline: 3,
    up: true, order: 0, running: 211, pending: 1302 },
  { partition: 'gpu', gpu: 'A100', unit: 'GPUs', used: 80, total: 80, nodes_used: 20, nodes_total: 20, offline: 0,
    up: true, order: 1, running: 59, pending: 97 },
  { partition: 'gpu', gpu: 'A100, 10 GB slice', unit: 'slices', used: 30, total: 64, nodes_used: 4, nodes_total: 4,
    offline: 0, up: true, order: 1, running: 59, pending: 97 },
  { partition: 'bigmem', gpu: '', unit: 'cores', used: 0, total: 256, nodes_used: 0, nodes_total: 2, offline: 0,
    up: false, order: 2, running: 0, pending: 0 },
] }
const html = (data: Busy | null, error = '') =>
  renderToStaticMarkup(<LoadTab cluster="wulver" busy={data} error={error} />).replaceAll('&#x27;', "'")
const g = globalThis as { window?: unknown; localStorage?: unknown }
g.window ??= globalThis
afterEach(() => { delete g.localStorage })

describe('the Queues tab', () => {
  it('counts the jobs running and waiting, and shows each queue with its share in use and its jobs', () => {
    const out = html(busy)
    expect(out).toContain('270 jobs running · 1,399 waiting')
    expect(out).toMatch(/general[\s\S]*?9,737<\/b> \/ <b[^>]*>12,032<\/b> cores in use[\s\S]*?2,295 available/)
    expect(out).toContain('81% in use')
    expect(out).toContain('94 / 94 nodes in use, 3 offline')
    expect(out).toContain('211 running · 1,302 waiting')
    expect(out).toMatch(/aria-valuenow="81"/)
  })

  it('a GPU queue has a card per GPU type, in GPUs or slices, red when all are taken', () => {
    const out = html(busy)
    expect(out).toMatch(/gpu<span[^>]*>A100<\/span>[\s\S]*?80<\/b> \/ <b[^>]*>80<\/b> GPUs in use/)
    expect(out).toContain('64</b> slices in use')
    expect(out).toContain('bg-bad-dot')  // the A100s, 100 %
    expect(out).toContain('bg-warn-dot')  // general, 81 %
    expect(out).toContain('bg-ok-dot')  // the slices, 47 %
  })

  it('leaves out the queues unticked in its Queues list, remembered for the cluster', () => {
    const store: Record<string, string> = {}
    g.localStorage = { getItem: (k: string) => store[k] ?? null, setItem: (k: string, v: string) => { store[k] = v } }
    expect(html(busy)).toContain('aria-label="Queues"')
    store[`${QUEUES_KEY}.wulver`] = '["gpu"]'
    const out = html(busy)
    expect(out).toContain('general')
    expect(out).not.toContain('A100')
    store[`${QUEUES_KEY}.wulver`] = '["gpu","general","bigmem"]'
    expect(html(busy)).toContain('Every queue is unticked in the Queues list.')
  })

  it('says when a queue is down, and when the load could not be read', () => {
    expect(html(busy)).toContain('>Down<')
    expect(html(null, 'ssh: timed out')).toContain('Could not load: ssh: timed out')
  })
})
