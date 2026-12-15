// PR 10 review: a tab moved to a window of its own while its terminal was still opening left that terminal attached
// here too, at this window's size, beside the new window's.
import { beforeEach, describe, expect, it, vi } from 'vitest'

type H = { data: (b: Uint8Array) => void; exit: (code: number) => void }
const opens: { answer: (id: number) => void; h: H }[] = []
const closed: number[] = []
vi.mock('./pty', () => ({
  ptyOpen: (_a: string[], _c: number, _r: number, h: H) => new Promise<number>((answer) => opens.push({ answer, h })),
  ptyClose: (id: number) => { closed.push(id); return Promise.resolve() },
  ptyResize: () => Promise.resolve(), ptyWrite: () => Promise.resolve(),
}))
vi.mock('../app/platform', () => ({ inTauri: true, isMac: false }))
vi.mock('../../rpc', () => ({ call: () => new Promise(() => {}), on: () => () => {}, notify: () => {} }))
vi.mock('../clusters/store', () => ({ clusterLabel: (c: string) => c, isConnected: () => true }))
vi.mock('../../theme', () => ({ onThemeChange: () => {} }))
vi.mock('./xterm', () => ({ theme: () => ({}) }))
vi.mock('./makeTab', () => ({ makeTab: () => ({}) }))
vi.mock('./history/view', () => ({ dropHistory: () => {} }))
vi.mock('./demoShell', () => ({ demoShell: () => {} }))

import { letGo, start, type Tab } from './tabs'
import { changed } from './tabStore'

const hook = () => ({ dispose: () => {} })
const tab = () => ({ key: 'wulver/a', cluster: 'wulver', session: 'a', kind: 'tmux', node: '', title: 'a', color: '',
  term: { cols: 80, rows: 24, write: () => {}, onData: hook, onResize: hook }, fit: { fit: () => {} },
  el: { isConnected: true }, argv: ['ssh'], pty: null, ended: false, error: '', banners: [], lost: '', waiting: false,
  input: [], seen: new Set() }) as unknown as Tab

beforeEach(() => { opens.length = closed.length = 0 })

describe('a tab let go of while its terminal opens', () => {
  it('closes that terminal when it comes', async () => {
    const a = tab()
    changed({ tabs: [a], current: a.key })
    start(a)
    letGo(a, 'in a window of its own')
    opens[0].answer(7)
    await vi.waitFor(() => expect(closed).toEqual([7]))
    expect(a.pty).toBeNull()
  })
  it('and back again before it came, only the new one is the tab\'s', async () => {
    const a = tab()
    changed({ tabs: [a], current: a.key })
    start(a)
    letGo(a, 'in a window of its own')
    Object.assign(a, { ended: false, argv: ['ssh'] })
    start(a)
    opens[1].answer(8)
    opens[0].answer(7)
    await vi.waitFor(() => expect(closed).toEqual([7]))
    expect(a.pty).toBe(8)
    opens[0].h.exit(0)  // the old one's end says nothing about the new one
    expect(a.ended).toBe(false)
  })
  it('one that opens as usual stays', async () => {
    const a = tab()
    changed({ tabs: [a], current: a.key })
    start(a)
    opens[0].answer(9)
    await vi.waitFor(() => expect(a.pty).toBe(9))
    expect(closed).toEqual([])
  })
})
