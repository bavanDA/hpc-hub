// The page's terminals after the window was loaded again (2026-11-29: the window's web process crashed as Codex
// started; the page came back while its old terminal stayed attached to Codex's tmux session, sizing it, its output
// kept in the page forever). Output of a terminal this page never opened closes that terminal.
import { beforeEach, describe, expect, it, vi } from 'vitest'

type Event = { payload: { id: number; data?: string; code?: number } }
const h = vi.hoisted(() => ({
  tauri: {} as Record<string, (e: Event) => void>,
  backend: {} as Record<string, (d: unknown) => void>,
  invoked: [] as [string, Record<string, unknown>][],
  called: [] as [string, Record<string, unknown>][],
  nextId: 1,
  answer: null as null | (() => void),  // pty_open waits for this when set
}))

vi.mock('@tauri-apps/api/event', () => ({
  listen: vi.fn(async (name: string, fn: (e: Event) => void) => { h.tauri[name] = fn; return () => {} }),
}))
vi.mock('@tauri-apps/api/core', () => ({
  invoke: vi.fn(async (cmd: string, args: Record<string, unknown>) => {
    h.invoked.push([cmd, args])
    if (cmd !== 'pty_open') return null
    const id = h.nextId
    if (h.answer === null) return id
    await new Promise<void>((done) => { h.answer = done })
    return id
  }),
}))
vi.mock('../../rpc', () => ({
  on: (name: string, fn: (d: unknown) => void) => { h.backend[name] = fn; return () => {} },
  call: vi.fn(async (method: string, args: Record<string, unknown>) => {
    h.called.push([method, args])
    return method === 'terminals.open_channel' ? 3 : null
  }),
}))
vi.mock('../app/platform', () => ({ inTauri: true }))

import { EARLY_MAX, otherWindows, ptyClose, ptyOpen } from './pty'

const b64 = (s: string) => btoa(String.fromCharCode(...new TextEncoder().encode(s)))
const data = (id: number, s: string) => h.tauri['pty-data']({ payload: { id, data: b64(s) } })
const exit = (id: number, code = 0) => h.tauri['pty-exit']({ payload: { id, code } })
const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }
const closes = () => h.invoked.filter(([cmd]) => cmd === 'pty_close').map(([, a]) => a.id)
const text = (chunks: Uint8Array[]) => chunks.map((c) => new TextDecoder().decode(c)).join('')

function terminal() {
  const got = { chunks: [] as Uint8Array[], code: null as number | null }
  return { got, handlers: { data: (b: Uint8Array) => got.chunks.push(b), exit: (c: number) => { got.code = c } } }
}

describe('terminals left from before the window was loaded again', () => {
  beforeEach(async () => {
    await flush()
    h.invoked.length = 0
    h.called.length = 0
    h.answer = null
  })

  it('a terminal this page never opened is closed when it prints (the Codex client left attached)', () => {
    data(41, '\x1b[2J◦ Working (35s • esc to interrupt)')
    expect(closes()).toEqual([41])
    data(41, 'more of the same redraw')  // still printing until it is gone: closed once, not again
    data(41, 'and more')
    expect(closes()).toEqual([41])
    exit(41, 1)
  })

  // 2026-12-10: a tab can have a window of its own, and every window hears every terminal
  it("while a tab has a window of its own, that window's terminal is not left over here", () => {
    otherWindows(1)
    data(43, 'the tab in the other window prints')
    data(-7, 'so does one the backend runs (Windows)')
    expect(closes()).toEqual([])
    otherWindows(-1)  // that window closed and left its terminal attached: now it is left over, and closed
    data(43, 'still attached')
    expect(closes()).toEqual([43])
    exit(43, 1)
  })

  it('its end alone closes nothing (it already ended)', () => {
    exit(42, 0)
    expect(closes()).toEqual([])
  })

  it("a new terminal's own first output still reaches it, even before its id came back", async () => {
    h.nextId = 43
    h.answer = () => {}  // pty_open answers when we say
    const t = terminal()
    const opened = ptyOpen(['ssh', 'n0042'], 80, 24, t.handlers)
    await flush()
    data(43, 'Starting Codex...')  // printed before pty_open answered
    h.answer()
    expect(await opened).toBe(43)
    data(43, ' ready')
    expect(text(t.got.chunks)).toBe('Starting Codex... ready')
    expect(closes()).toEqual([])
    exit(43, 0)
    expect(t.got.code).toBe(0)
  })

  it("a leftover's output while another terminal opens isn't given to it, and it is closed once that one is open",
    async () => {
      h.nextId = 45
      h.answer = () => {}
      const t = terminal()
      const opened = ptyOpen(['ssh', 'n0042'], 80, 24, t.handlers)
      await flush()
      data(44, 'old Codex screen')  // could be the new one's until its id comes back
      expect(closes()).toEqual([])
      h.answer()
      await opened
      expect(closes()).toEqual([44])
      expect(t.got.chunks).toEqual([])
      exit(44, 1)
      ptyClose(45)
    })

  it('a leftover that ended while another terminal opened is not closed again', async () => {
    h.nextId = 49
    h.answer = () => {}
    const opened = ptyOpen(['ssh', 'n0042'], 80, 24, terminal().handlers)
    await flush()
    data(48, 'last words')
    exit(48, 0)
    h.answer()
    await opened
    expect(closes()).toEqual([])
    ptyClose(49)
  })

  it("keeps a bounded amount while waiting, not everything a busy leftover prints", async () => {
    h.nextId = 46
    h.answer = () => {}
    const t = terminal()
    const opened = ptyOpen(['ssh', 'n0042'], 80, 24, t.handlers)
    await flush()
    for (let i = 0; i < EARLY_MAX * 4; i++) data(46, 'x')
    h.answer()
    await opened
    expect(t.got.chunks.length).toBe(EARLY_MAX)
    ptyClose(46)
  })

  it('a backend terminal (Windows) this page never opened is closed the same way', () => {
    h.backend['term-data']({ id: 9, data: b64('old screen') })
    expect(h.called).toContainEqual(['terminals.close', { id: 9 }])
    h.backend['term-exit']({ id: 9, code: 1 })
  })

  it("a backend terminal this page opens gets its output", async () => {
    const t = terminal()
    const id = await ptyOpen(['hpc-hub-channel', 'wulver', 'tmux attach'], 80, 24, t.handlers)
    expect(id).toBe(-3)
    h.backend['term-data']({ id: 3, data: b64('hello') })
    expect(text(t.got.chunks)).toBe('hello')
    expect(h.called.filter(([m]) => m === 'terminals.close')).toEqual([])
    ptyClose(id)
  })

  it('a terminal that failed to open leaves nothing waiting', async () => {
    const { invoke } = await import('@tauri-apps/api/core')
    vi.mocked(invoke).mockRejectedValueOnce(new Error('Terminals only run the ssh command HPC Hub made for them'))
    await expect(ptyOpen(['ssh', 'n0042'], 80, 24, terminal().handlers)).rejects.toThrow()
    data(47, 'leftover')
    expect(closes()).toEqual([47])
    exit(47, 1)
  })
})
