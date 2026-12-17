import { beforeEach, describe, expect, it, vi } from 'vitest'

type Handlers = { data: (b: Uint8Array) => void; exit: (code: number) => void }
const h = vi.hoisted(() => ({
  listeners: {} as Record<string, (d: unknown) => void>, opened: [] as Handlers[], typed: [] as string[][],
  connected: false, listing: null as unknown, argv: ['ssh', 'attach'],
}))

vi.mock('../../rpc', () => ({
  on: (name: string, fn: (d: unknown) => void) => { h.listeners[name] = fn; return () => {} },
  call: vi.fn(async (method: string) => {
    if (method === 'terminals.command') return { argv: h.argv, name: 'tmux-1', node: 'n1' }
    if (h.listing === null) throw new Error('Connect first')
    return h.listing
  }),
}))
vi.mock('../app/platform', () => ({ inTauri: true }))
vi.mock('../../theme', () => ({ onThemeChange: () => {} }))
vi.mock('./xterm', () => ({ theme: () => ({}) }))
vi.mock('../clusters/store', () => ({ clusterLabel: () => 'Wulver', isConnected: () => h.connected }))
vi.mock('./scanLinks', () => ({ scanLinks: () => {} }))
vi.mock('./screenText', () => ({ screenText: () => '' }))
vi.mock('./demoShell', () => ({ demoShell: () => {} }))
vi.mock('./pty', () => ({
  ptyOpen: vi.fn(async (_a: string[], _c: number, _r: number, x: Handlers) => { h.opened.push(x); return h.opened.length }),
  ptyClose: vi.fn(async () => {}), ptyWrite: vi.fn(async () => {}), ptyResize: vi.fn(async () => {}),
}))
vi.mock('./makeTab', () => ({
  makeTab: (key: string, f: object) => {
    const hooks: ((d: string) => void)[] = []
    return { key, ...f, argv: null, pty: null, ended: false, error: '', banners: [], lost: '', waiting: false, input: [],
      seen: new Set(), fit: { fit: () => {} }, el: { isConnected: true },
      typeInto: (d: string) => hooks.forEach((fn) => fn(d)),
      term: {
        cols: 80, rows: 24, write: () => {}, buffer: { active: {} }, dispose: () => {},
        onData: (fn: (d: string) => void) => { hooks.push(fn); return { dispose: () => hooks.splice(hooks.indexOf(fn), 1) } },
        onResize: () => ({ dispose: () => {} }),
      } }
  },
}))

import { getState } from './tabStore'
import { openSession, sleepNow } from './tabs'
import { call } from '../../rpc'
import { ptyClose } from './pty'
import type { TmuxSession } from '../../types/terminals'

const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve() }
const session = { name: 'tmux-1', kind: 'tmux', node: 'n1', title: 'Claude', color: '' } as TmuxSession
type T = ReturnType<typeof getState>['tabs'][number]

async function opened(): Promise<T> {
  h.listing = { sessions: [{ name: 'tmux-1', node: 'n1' }] }
  openSession('wulver', session)
  await flush()
  return getState().tabs[getState().tabs.length - 1]
}

// 2026-12-01: while the laptop slept, Claude's output kept going to the terminal; with nobody answering, the cluster
// gave up on the login after about 15 minutes and waking meant Duo. Now the terminals stop showing their sessions just
// before the sleep (Linux, api/sleep_watch.py) and attach again after waking.
describe('a terminal while the laptop sleeps', () => {
  beforeEach(() => {
    h.opened.length = 0
    h.connected = true
    vi.mocked(ptyClose).mockClear()
    vi.mocked(call).mockClear()
  })

  it('stops showing its session before the sleep, and says the window is ready', async () => {
    const tab = await opened()
    expect(tab.pty).toBe(1)
    h.listeners.sleeping({})
    await flush()
    expect(ptyClose).toHaveBeenCalledWith(1)
    expect(tab.pty).toBeNull()
    expect(tab.ended).toBe(true)
    expect(tab.banners.at(-1)?.text).toContain('Paused while the laptop sleeps')
    expect(call).toHaveBeenCalledWith('app.ready_to_sleep')
  })

  it('waits for ptyClose to finish before saying ready_to_sleep', async () => {
    getState().tabs.splice(0)
    const tab = await opened()
    let finishClose!: () => void
    vi.mocked(ptyClose).mockImplementationOnce(() => new Promise<void>((r) => { finishClose = r }))
    h.listeners.sleeping({})
    await flush()
    expect(ptyClose).toHaveBeenCalledWith(1)
    expect(tab.pty).toBeNull()
    expect(call).not.toHaveBeenCalledWith('app.ready_to_sleep')
    finishClose()
    await flush()
    expect(call).toHaveBeenCalledWith('app.ready_to_sleep')
  })

  it('attaches again once the login answers after waking', async () => {
    const tab = await opened()
    h.listeners.sleeping({})
    await flush()
    const before = h.opened.length
    h.listeners.awake({ cluster: 'yale' })  // another cluster: nothing here
    await flush()
    expect(h.opened.length).toBe(before)
    h.listeners.awake({ cluster: 'wulver' })
    await flush()
    expect(h.opened.length).toBe(before + 1)
    expect(tab.ended).toBe(false)
    expect(tab.lost).toBe('')  // the pause note is gone
  })

  it('attaches again when the cluster signs in again instead (the login did not last)', async () => {
    const tab = await opened()
    h.listeners.sleeping({})
    await flush()
    const before = h.opened.length
    h.listeners.session({ id: 'wulver', state: 'Connected', connected: true })
    await flush()
    expect(h.opened.length).toBe(before + 1)
    expect(tab.ended).toBe(false)
  })

  it('leaves a session that had already ended alone', async () => {
    const tab = await opened()
    tab.pty = null  // it ended before the sleep
    tab.ended = true
    const closes = vi.mocked(ptyClose).mock.calls.length
    h.listeners.sleeping({})
    await flush()
    expect(vi.mocked(ptyClose).mock.calls.length).toBe(closes)
  })

  it('the phone app pauses them in its own words while out of sight, and they come back the same way', async () => {
    getState().tabs.splice(0)  // the tab the last test ended: a fresh one
    const tab = await opened()
    expect(tab.pty).not.toBeNull()
    sleepNow(undefined, 'Paused while HPC Hub is in the background. It comes back when you open it.')
    await flush()
    expect(tab.pty).toBeNull()
    expect(tab.banners.at(-1)?.text).toContain('in the background')
    expect(call).not.toHaveBeenCalledWith('app.ready_to_sleep')  // nothing waits on the phone
    const before = h.opened.length
    h.listeners.awake({ cluster: 'wulver' })
    await flush()
    expect(h.opened.length).toBe(before + 1)
  })
})
