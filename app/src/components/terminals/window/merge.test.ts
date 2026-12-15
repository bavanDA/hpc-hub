// 2026-12-10: a tab's own window dragged onto the main window's tab strip puts the tab back ("merge the new window to
// hpc hub like browser"), and both windows show when it is about to.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const emitted: unknown[][] = []
vi.mock('@tauri-apps/api/event', () => ({ emit: (...a: unknown[]) => { emitted.push(a); return Promise.resolve() },
  listen: () => Promise.resolve(() => {}) }))
vi.mock('@tauri-apps/api/window', () => ({ getCurrentWindow: () => ({
  innerPosition: () => Promise.resolve({ x: 2000, y: 200 }), scaleFactor: () => Promise.resolve(2) }) }))
vi.mock('../../../theme', () => ({ onThemeChange: () => {} }))  // the tab store paints terminals: not here
vi.mock('../xterm', () => ({ theme: () => ({}) }))
const brought: unknown[] = []
vi.mock('./tabWindow', () => ({ bringBack: (t: unknown) => brought.push(t) }))

import type { Tab } from '../tabs'
import { changed } from '../tabStore'
import { dragged, onOver, overLabel, stripIs } from './merge'

const tab = { key: 'wulver/a', cluster: 'wulver', session: 'a', out: 'tab-1' } as Tab

beforeEach(() => {
  emitted.length = 0
  brought.length = 0
  changed({ tabs: [tab], current: null })
  stripIs(() => ({ x: 300, y: 50, w: 600, h: 44 }))  // on the screen: 1300..1900 by 150..194 (the window at 1000, 100)
})

describe('a tab window dragged over the main window', () => {
  it('is about to merge while the pointer is over the tab strip, and both windows hear it', async () => {
    const seen: (string | null)[] = []
    const stop = onOver(() => seen.push(overLabel()))
    await dragged({ label: 'tab-1', phase: 'move', x: 1400, y: 160 })
    expect(overLabel()).toBe('tab-1')
    expect(emitted).toEqual([['tab-window:zone', { label: 'tab-1', over: true }]])
    await dragged({ label: 'tab-1', phase: 'move', x: 1400, y: 400 })
    expect(overLabel()).toBeNull()
    expect(emitted[1]).toEqual(['tab-window:zone', { label: 'tab-1', over: false }])
    expect(seen).toEqual(['tab-1', null])
    stop()
  })

  it('let go over the strip, its tab comes back', async () => {
    await dragged({ label: 'tab-1', phase: 'move', x: 1400, y: 160 })
    await dragged({ label: 'tab-1', phase: 'drop', x: 1400, y: 160 })
    expect(brought).toEqual([tab])
    expect(overLabel()).toBeNull()
  })

  it('let go anywhere else, nothing happens', async () => {
    await dragged({ label: 'tab-1', phase: 'drop', x: 1400, y: 400 })
    expect(brought).toEqual([])
  })

  it('a window whose tab is not known here is left alone', async () => {
    await dragged({ label: 'tab-9', phase: 'drop', x: 1400, y: 160 })
    expect(brought).toEqual([])
  })

  it('with no strip shown (another page), nothing is over it', async () => {
    stripIs(() => null)
    await dragged({ label: 'tab-1', phase: 'move', x: 1400, y: 160 })
    expect(overLabel()).toBeNull()
    expect(emitted).toEqual([['tab-window:zone', { label: 'tab-1', over: false }]])
  })
})
