// 2026-12-10: a tab can have a window of its own ("just the tab, not the whole hpc hub"). The main window stops
// showing it, keeps it, and takes it back when that window closes.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const made: { label: string; options: Record<string, unknown>; on: Record<string, (e: unknown) => void>
  close: ReturnType<typeof vi.fn> }[] = []
let there = true

vi.mock('@tauri-apps/api/webviewWindow', () => ({
  WebviewWindow: class {
    on: Record<string, (e: unknown) => void> = {}
    close = vi.fn(() => Promise.resolve())
    label: string
    options: Record<string, unknown>
    constructor(label: string, options: Record<string, unknown>) {
      this.label = label
      this.options = options
      made.push(this)
    }
    once(name: string, fn: (e: unknown) => void) { this.on[name] = fn; return Promise.resolve(() => {}) }
    static getByLabel() { return Promise.resolve(there ? {} : null) }
  },
}))
vi.mock('../../app/platform', () => ({ inTauri: true, isMac: false }))
vi.mock('../../../i18n', () => ({ t: (k: string) => k }))
vi.mock('../../../theme', () => ({ onThemeChange: () => {} }))
vi.mock('../xterm', () => ({ theme: () => ({}) }))
vi.mock('../../report/recent', () => ({ noted: () => () => {} }))
const otherWindows = vi.fn()
vi.mock('../pty', () => ({ otherWindows: (n: number) => otherWindows(n) }))
const letGo = vi.fn()
const attachAgain = vi.fn()
vi.mock('../tabs', () => ({ letGo: (...a: unknown[]) => letGo(...a), attachAgain: (...a: unknown[]) => attachAgain(...a) }))

import type { Tab } from '../tabs'
import { changed, getState } from '../tabStore'
import { bringBack, canMoveOut, moveOut, takeBack } from './tabWindow'

const tab = (session: string, more: Partial<Tab> = {}) => ({ key: `wulver/${session}`, cluster: 'wulver', session,
  kind: 'tmux', node: 'n0042', title: session, color: '', ...more }) as Tab

beforeEach(() => {
  for (const x of getState().tabs) bringBack(x)  // none left out by the test before
  made.length = 0
  there = true
  vi.clearAllMocks()
  changed({ tabs: [], current: null })
})

describe('a tab moves to a window of its own', () => {
  it('the window is told its tab, the main one lets go of it and shows the next tab', async () => {
    const [a, b] = [tab('a'), tab('b')]
    changed({ tabs: [a, b], current: a.key })
    await moveOut(a, { x: 2500, y: 300 })
    expect(made).toHaveLength(1)
    expect(made[0].label).toBe(a.out)
    expect(String(made[0].options.url)).toContain('session=a')
    expect(made[0].options).toMatchObject({ title: 'a', x: 2380, y: 284 })
    expect(letGo).toHaveBeenCalledWith(a, 'terminals.window.out', 'terminals.window.bringBack', expect.any(Function))
    expect(otherWindows).toHaveBeenCalledWith(1)  // its terminal's output is not left over here (pty.ts)
    expect(getState().tabs).toEqual([a, b])  // kept: the tabs kept on the cluster don't change
    expect(getState().current).toBe(b.key)
  })

  it('from the menu it opens in the middle of the screen', async () => {
    const a = tab('a')
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    expect(made[0].options).toMatchObject({ center: true })
    expect(getState().current).toBeNull()
  })

  it('only a session\'s tab can, and only once', async () => {
    const [log, a] = [tab('', { key: 'log/1' }), tab('a')]
    changed({ tabs: [log, a], current: a.key })
    expect(canMoveOut(log)).toBe(false)
    await moveOut(log)
    await moveOut(a)
    await moveOut(a)
    expect(made).toHaveLength(1)
  })

  it('each window has a name of its own', async () => {
    const [a, b] = [tab('a'), tab('b')]
    changed({ tabs: [a, b], current: a.key })
    await moveOut(a)
    await moveOut(b)
    expect(new Set(made.map((w) => w.label)).size).toBe(2)
    expect(String(made[0].options.url)).not.toBe(String(made[1].options.url))
  })

  // PR 10 review: the number was read after a wait, so two moved at once got the same one, and each took the other's
  // answers (rpc.ts numbers its calls by it)
  it('also when two move at once', async () => {
    const [a, b] = [tab('a'), tab('b')]
    changed({ tabs: [a, b], current: a.key })
    await Promise.all([moveOut(a), moveOut(b)])
    const numbers = made.map((w) => new URLSearchParams(String(w.options.url).split('?')[1]).get('window'))
    expect(new Set(numbers).size).toBe(2)
    expect(made.map((w) => w.label)).toEqual(numbers.map((n) => `tab-${n}`))
  })

  it('brought back before its window was made: none is made', async () => {
    const a = tab('a')
    changed({ tabs: [a], current: a.key })
    const going = moveOut(a)
    bringBack(a)
    await going
    expect(made).toHaveLength(0)
    expect(a.out).toBeUndefined()
  })
})

describe('the tab comes back', () => {
  it('when its window closes', async () => {
    const a = tab('a')
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    made[0].on['tauri://destroyed']({})
    expect(a.out).toBeUndefined()
    expect(attachAgain).toHaveBeenCalledWith(a)
    expect(otherWindows).toHaveBeenLastCalledWith(-1)
    made[0].on['tauri://destroyed']({})  // said twice: once is enough
    expect(attachAgain).toHaveBeenCalledTimes(1)
  })

  it('and shows when it was the only tab', async () => {
    const a = tab('a')
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    expect(getState().current).toBeNull()
    made[0].on['tauri://destroyed']({})
    expect(getState().current).toBe(a.key)
  })

  it('a session that is over: the tab comes back without attaching to it', async () => {
    const a = tab('a', { banners: [], lost: '' })
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    takeBack(a)
    expect(a.out).toBeUndefined()
    expect(attachAgain).not.toHaveBeenCalled()
    expect(made[0].close).toHaveBeenCalled()
  })

  it('another session took its place (Bring back): its window, on the old one, closes', async () => {
    const a = tab('a', { banners: [], lost: '' })
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    Object.assign(a, { key: 'wulver/a2', session: 'a2' })  // workspace/open.ts revive
    changed()
    expect(a.out).toBeUndefined()
    expect(made[0].close).toHaveBeenCalled()
    expect(attachAgain).not.toHaveBeenCalled()  // revive starts the new one itself
  })

  it('when the window could not be made', async () => {
    const a = tab('a')
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    made[0].on['tauri://error']({ payload: 'a window with this label exists' })
    expect(a.out).toBeUndefined()
    expect(attachAgain).toHaveBeenCalledWith(a)
  })

  it('when you ask for it: it shows here again and its window closes', async () => {
    const [a, b] = [tab('a'), tab('b')]
    changed({ tabs: [a, b], current: a.key })
    await moveOut(a)
    bringBack(a)
    expect(attachAgain).toHaveBeenCalledWith(a)
    expect(getState().current).toBe(a.key)
    expect(made[0].close).toHaveBeenCalled()
  })

  it('a window that closed without a word is noticed', async () => {
    vi.useFakeTimers()
    try {
      const a = tab('a')
      changed({ tabs: [a], current: a.key })
      await moveOut(a)
      there = false
      await vi.advanceTimersByTimeAsync(4000)  // just asked for: not looked for yet
      expect(a.out).toBeDefined()
      await vi.advanceTimersByTimeAsync(8000)
      expect(a.out).toBeUndefined()
      expect(attachAgain).toHaveBeenCalledWith(a)
    } finally { vi.useRealTimers() }
  })
})

describe('a tab closed in the main window while it is out', () => {
  it('closes its window, and is not shown again', async () => {
    const a = tab('a')
    changed({ tabs: [a], current: a.key })
    await moveOut(a)
    changed({ tabs: [], current: null })
    expect(made[0].close).toHaveBeenCalled()
    expect(attachAgain).not.toHaveBeenCalled()
    expect(otherWindows).toHaveBeenLastCalledWith(-1)
  })
})
