import { describe, expect, it } from 'vitest'

import type { Profile } from '../../types/clusters'
import { chosen, fitting, gpuAmount, gpuForQueue, gpuName, gpuSummary, isPreset, presets, withGpu, type Gpu } from './gpus'
import src from './node/NodeFields.tsx?raw'

const gpu = (change: Partial<Gpu>): Gpu =>
  ({ type: 'a100', label: 'A100', memory_gb: 80, slice: false, partitions: ['gpu'], max_per_job: 4, ...change })
const slice = gpu({ type: 'a100_10g', label: 'A100, 10 GB slice', memory_gb: 10, slice: true, max_per_job: 1 })
const l40 = gpu({ type: 'l40', label: 'L40', memory_gb: 48, max_per_job: 2 })
const size: Profile = { cpus: 4, mem_gb: 16, time: '01:00:00', partition: 'general' }

describe('names', () => {
  it('adds memory to a whole GPU', () => expect(gpuName(gpu({}))).toBe('A100, 80 GB'))
  it('keeps a slice as named', () => expect(gpuName(slice)).toBe('A100, 10 GB slice'))
  it.each([
    [1, 'a100_10g', 'A100, 10 GB slice'],
    [2, 'h100', '2 × H100'],
    [2, '', '2 × GPU'],
    [1, 'new_card', '1 × NEW CARD'],
  ])('gpuAmount(%s, %s)', (n, type, want) => expect(gpuAmount(n, type)).toBe(want))
  it('sums up a profile', () => {
    expect(gpuSummary({ ...size, gpus: 2, gpu_type: 'l40' }, [l40])).toBe('2 × L40')
    expect(gpuSummary(size, [l40])).toBe('')
  })
})

describe('withGpu', () => {
  it('moves to a queue that has the GPU', () =>
    expect(withGpu(size, l40, 5)).toMatchObject({ gpus: 2, gpu_type: 'l40', partition: 'gpu' }))
  it('takes one slice', () => expect(withGpu(size, slice, 3).gpus).toBe(1))
  it('clears the GPU', () => expect(withGpu({ ...size, gpus: 2, gpu_type: 'l40' }, null))
    .toMatchObject({ gpus: 0, gpu_type: '' }))
  it('finds the chosen one', () => {
    expect(chosen({ ...size, gpus: 1, gpu_type: 'l40' }, [slice, l40])).toBe(l40)
    expect(chosen(size, [l40])).toBeNull()
  })
})

describe('fitting', () => {
  it('puts the fewest GPUs first', () =>
    expect(fitting(60, [l40, gpu({})]).map((f) => [f.gpu.type, f.count])).toEqual([['a100', 1], ['l40', 2]]))
  it('skips a slice too small and a count over the limit', () =>
    expect(fitting(200, [slice, l40, gpu({})]).map((f) => f.gpu.type)).toEqual(['a100']))
  it('puts a blocked type last', () =>
    expect(fitting(40, [l40, gpu({})], { l40: 0 }).map((f) => [f.gpu.type, f.blocked]))
      .toEqual([['a100', false], ['l40', true]]))
})

describe('presets', () => {
  it('offers the first GPU as the GPU size', () => {
    const quick = presets([slice, l40])
    expect(quick.map((p) => p.id)).toEqual(['small', 'medium', 'gpu'])
    expect(quick[2].hint).toBe('A100, 10 GB slice · 4 cores · 16 GB')
  })
  it('knows when a profile is a quick size', () => {
    const [small, medium] = presets([])
    expect(isPreset({ ...size, cpus: 2, mem_gb: 8 }, small)).toBe(true)
    expect(isPreset(size, medium)).toBe(false)
  })
})

// 2026-12-06 report (NCSA Delta): the queue changed to gpuMI100x8 with an H200 picked, and Slurm refused the request
describe('picking a queue with a GPU picked', () => {
  const h200 = gpu({ type: 'h200', label: 'H200', memory_gb: 141, partitions: ['gpuH200x8', 'full'], max_per_job: 8 })
  const mi100 = gpu({ type: 'mi100', label: 'MI100', memory_gb: 32, partitions: ['gpuMI100x8', 'full'], max_per_job: 8 })
  const mi210 = gpu({ type: 'mi210', label: 'MI210', memory_gb: 0, partitions: ['gpuMI100x8', 'full'], max_per_job: 1 })
  const all = [mi100, h200, mi210]  // as the backend lists them: smallest first, unknown memory last
  const asked: Profile = { ...size, partition: 'gpuH200x8', gpus: 1, gpu_type: 'h200' }
  it('a GPU the queue lacks gives way to the smallest it has', () => {
    expect(gpuForQueue({ ...asked, partition: 'gpuMI100x8' }, all)).toMatchObject({ partition: 'gpuMI100x8', gpu_type: 'mi100', gpus: 1 })
  })
  it('keeps the count, within what the new GPU allows', () => {
    expect(gpuForQueue({ ...asked, gpus: 6, partition: 'gpuMI100x8' }, all).gpus).toBe(6)
    expect(gpuForQueue({ ...asked, gpus: 6, partition: 'gpuMI100x8' }, [mi210, h200])).toMatchObject({ gpu_type: 'mi210', gpus: 1 })
    expect(gpuForQueue({ ...asked, gpus: 2, partition: 'gpu' }, [slice, h200])).toMatchObject({ gpu_type: 'a100_10g', gpus: 1 })
  })
  it('leaves a request the queue can meet, one with no GPU, and a queue it knows no GPUs of', () => {
    const fine = { ...asked, partition: 'full' }
    expect(gpuForQueue(fine, all)).toBe(fine)
    const none: Profile = { ...size, partition: 'gpuMI100x8' }
    expect(gpuForQueue(none, all)).toBe(none)
    const elsewhere = { ...asked, partition: 'general' }
    expect(gpuForQueue(elsewhere, all)).toBe(elsewhere)
  })
  it('is wired to the queue window, and the GPU part starts over on the new GPU', async () => {
    expect(src).toContain('onChange={changeQueue}')
    expect(src).toContain('<GpuPart key={switched}')
  })
})
