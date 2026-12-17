// 2026-12-12: how busy the cluster is, in Usage's Queues tab, as OnDemand's System Status shows it
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it } from 'vitest'

import type { Busy } from '../../types/usage'
import { QUEUES_KEY } from './busy'
import { LoadTab } from './LoadTab'

const busy: Busy = { running: 270, pending: 1399, rows: [
  { queue: 'general', gpu: '', unit: 'cores', used: 9737, total: 12032, nodes_used: 94, nodes_total: 94, offline: 3, draining: 0,
    up: true, order: 0, running: 211, pending: 1302 },
  { queue: 'gpu', gpu: 'A100', unit: 'GPUs', used: 80, total: 80, nodes_used: 20, nodes_total: 20, offline: 0, draining: 0,
    up: true, order: 1, running: 59, pending: 97 },
  { queue: 'gpu', gpu: 'A100, 10 GB slice', unit: 'slices', used: 30, total: 64, nodes_used: 4, nodes_total: 4,
    offline: 0, draining: 0, up: true, order: 1, running: 59, pending: 97 },
  { queue: 'bigmem', gpu: '', unit: 'cores', used: 0, total: 256, nodes_used: 0, nodes_total: 2, offline: 0, draining: 0,
    up: false, order: 2, running: 0, pending: 0 },
] }
const html = (data: Busy | null, error = '') =>
  renderToStaticMarkup(<LoadTab cluster="wulver" busy={data} error={error} />).replaceAll('&#x27;', "'")
const g = globalThis as { window?: unknown; localStorage?: unknown }
g.window ??= globalThis
afterEach(() => { delete g.localStorage })

describe('the Queues tab', () => {
  it('counts the jobs running and waiting, and shows each queue in a line with its share in use and its jobs', () => {
    const out = html(busy)
    expect(out).toContain('270 jobs running · 1,399 waiting')
    expect(out).toContain('<table')
    expect(out).toMatch(/general[\s\S]*?81%[\s\S]*?9,737 \/ 12,032 cores[\s\S]*?2,295/)
    expect(out).toContain('94/94 nodes busy · 3 offline')
    expect(out).toContain('211 running · 1,302 waiting')
    expect(out).toMatch(/aria-valuenow="81"/)
  })

  // 2026-12-15: the cards said a GPU queue's jobs again on every GPU type, and had red and green bars ("so ugly")
  it('a GPU queue has a line per GPU type, its jobs only once, and grey bars but darker from 90%', () => {
    const out = html(busy)
    expect(out).toMatch(/gpu<\/span><span[^>]*>A100<\/span>[\s\S]*?80 \/ 80 GPUs/)
    expect(out).toContain('30 / 64 slices')
    expect(out.match(/59 running · 97 waiting/g)).toHaveLength(1)
    expect(out.match(/rounded-full transition-\[width\] duration-220 bg-text/g)).toHaveLength(1)  // the A100s, 100 %
    expect(out.match(/rounded-full transition-\[width\] duration-220 bg-dim/g)).toHaveLength(2)  // general 81 %, slices 47 %
    expect(out).not.toContain('bg-ok-dot')
    expect(out).not.toContain('bg-warn-dot')
    expect(out).not.toContain('bg-bad-dot')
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

  // review of PR 12: a queue with every node offline showed as a red "100% in use" card
  it('says no node is up for a queue whose nodes are all offline, not that it is full', () => {
    const out = html({ running: 0, pending: 3, rows: [{ queue: 'gpu', gpu: 'A100', unit: 'GPUs', used: 0, total: 0,
      nodes_used: 0, nodes_total: 0, offline: 4, draining: 0, up: true, order: 0, running: 0, pending: 3 }] })
    expect(out).toContain('No node is up')
    expect(out).not.toContain('role="meter"')
    expect(out).toContain('>Down<')
    expect(out).toContain('4 offline')
    expect(out).not.toContain('0 / 0')
  })

  it('still shows a queue with some nodes up by its share in use', () => {
    const out = html({ running: 1, pending: 0, rows: [{ queue: 'debug', gpu: '', unit: 'cores', used: 64, total: 64,
      nodes_used: 1, nodes_total: 1, offline: 3, draining: 0, up: true, order: 0, running: 1, pending: 0 }] })
    expect(out).toContain('100%')
    expect(out).not.toContain('>Down<')
    expect(out).not.toContain('No node is up')
  })

  it('shows a queue whose nodes all drain as up and busy, taking no new jobs, not Down (Yale, 2026-12-16)', () => {
    const out = html({ running: 3, pending: 0, rows: [{ queue: 'lab', gpu: '', unit: 'cores', used: 33, total: 96,
      nodes_used: 2, nodes_total: 2, offline: 0, draining: 2, up: true, order: 0, running: 3, pending: 0 }] })
    expect(out).not.toContain('>Down<')
    expect(out).not.toContain('No node is up')
    expect(out).toContain('34%')
    expect(out).toContain('2 draining')
    expect(out).toContain('No new jobs')
  })

  it('names the draining nodes of a queue that still takes jobs, without No new jobs', () => {
    const out = html({ running: 3, pending: 0, rows: [{ queue: 'lab', gpu: '', unit: 'cores', used: 33, total: 96,
      nodes_used: 2, nodes_total: 2, offline: 0, draining: 1, up: true, order: 0, running: 3, pending: 0 }] })
    expect(out).toContain('1 draining')
    expect(out).not.toContain('No new jobs')
  })

  it('scrolls the table inside the visible viewport with a sticky header so wide columns are never clipped off-screen', () => {
    const out = html(busy)
    expect(out).toContain('min-h-0 flex-1 overflow-auto border-y border-line scheme-light-dark')
    expect(out).toContain('<thead class="sticky top-0 z-10 bg-window">')
  })
})
