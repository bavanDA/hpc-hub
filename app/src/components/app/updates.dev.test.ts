import { beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ dev: true, asked: [] as string[] }))
vi.mock('./platform', () => ({ inTauri: true }))
vi.mock('./name', () => ({ TEST_APP: true, get DEV_UPDATES() { return h.dev }, appName: () => 'HPC Hub Dev' }))
vi.mock('./unfinishedUpdate', () => ({ unfinished: () => false }))
vi.mock('../latex/kept', () => ({ keepLast: async () => true }))
vi.mock('../../rpc', () => ({ on: () => () => {}, call: async (m: string) => { h.asked.push(m); return {} } }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: async (c: string) => { h.asked.push(c); return null } }))
vi.mock('@tauri-apps/plugin-updater', () => ({ Update: class {}, check: async () => { h.asked.push('check'); return { version: '0.2.11-dev.7', body: 'New: a thing' } } }))

import { checkUpdates } from './updates'

describe('updates of HPC Hub Dev', () => {
  beforeEach(() => { h.asked = [] })
  it('offers the newest build of dev, and looks for no beta and no quick fix', async () => {
    h.dev = true
    expect(await checkUpdates()).toEqual({ kind: 'available', version: '0.2.11-dev.7', notes: 'New: a thing' })
    expect(h.asked).toEqual(['check'])
  })
  it('the build of a pull request stays as it is', async () => {
    h.dev = false
    expect(await checkUpdates()).toEqual({ kind: 'none' })
    expect(h.asked).toEqual([])
  })
})
