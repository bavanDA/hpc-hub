// PR 10 review: in a tab's own window Continue opened a dialog nobody showed, a file link and Reconnect only brought the
// main window up, and a reload of the main window closed the terminals of the tab windows under them.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const sent: unknown[][] = []
const shut: string[] = []
let windows: string[] = []
const focus = vi.fn(() => Promise.resolve())
vi.mock('@tauri-apps/api/window', () => ({ getCurrentWindow: () => ({ label: 'tab-2' }) }))
vi.mock('@tauri-apps/api/event', () => ({ emitTo: (...a: unknown[]) => { sent.push(a); return Promise.resolve() } }))
vi.mock('@tauri-apps/api/webviewWindow', () => ({
  WebviewWindow: { getByLabel: () => Promise.resolve({ unminimize: focus, show: focus, setFocus: focus }) },
  getAllWebviewWindows: () => Promise.resolve(windows.map((label) => (
    { label, close: () => { shut.push(label); return Promise.resolve() } }))),
}))
vi.mock('../../app/platform', () => ({ inTauri: true, isMac: false }))
vi.mock('../../app/windowNumber', () => ({ tabWindow: 2 }))
vi.mock('../../report/recent', () => ({ noted: () => () => {} }))
vi.mock('../../../theme', () => ({ onThemeChange: () => {} }))
vi.mock('../xterm', () => ({ theme: () => ({}) }))
vi.mock('../../clusters/store', () => ({ clusterSnapshot: () => ({ clusters: [{ id: 'wulver' }], sessions: {} }) }))
const did: unknown[][] = []
vi.mock('../tabs', () => ({ close: (k: string) => did.push(['close', k]),
  continueChat: (t: { key: string }) => { did.push(['chat', t.key]); return Promise.resolve() } }))
vi.mock('./tabWindow', () => ({ takeBack: (t: { key: string }) => did.push(['back', t.key]) }))
vi.mock('../workspace/askNode', () => ({ openNodeWindow: () => did.push(['node window here']) }))
vi.mock('../workspace/run', () => ({ continueNow: () => did.push(['continued here']) }))

import view from './TabWindowPage.tsx?raw'
import type { Tab } from '../tabs'
import { changed } from '../tabStore'
import { continueTab } from '../workspace/continue'
import type { DeadJob, KeptTab } from '../workspace/types'
import { answer, closeLeftWindows } from './answer'
import { askMain } from './ask'

const kept = { session: 'hpchub-claude-1', node: 'n0042' } as KeptTab
const job = {} as DeadJob
const tab = { key: 'wulver/a', cluster: 'wulver', session: 'a', out: 'tab-2' } as Tab
const go = vi.fn()

beforeEach(() => {
  sent.length = shut.length = did.length = 0
  vi.clearAllMocks()
  changed({ tabs: [tab], current: null })
})

describe('in a tab window', () => {
  it('Continue asks the main window, with a node or without one', async () => {
    continueTab('wulver', undefined, kept, job, '')
    await vi.waitFor(() => expect(focus).toHaveBeenCalledTimes(3))
    expect(sent).toEqual([['main', 'tab-window:ask',
      { what: 'continue', kept, job, node: '', again: false, label: 'tab-2' }]])
    expect(did).toEqual([])
  })
  it('a page asked for goes to the main window with where it points', async () => {
    await askMain({ what: 'go', page: 'code', params: { cluster: 'wulver', path: '/home/jdoe/a.py' } })
    expect(sent[0][2]).toEqual({ what: 'go', page: 'code', params: { cluster: 'wulver', path: '/home/jdoe/a.py' },
      label: 'tab-2' })
    expect(view).toContain("void askMain({ what: 'go', page, params })")
  })
})

describe('the main window', () => {
  it('opens the page asked for', () => {
    answer({ what: 'go', page: 'code', params: { path: '/home/jdoe/a.py' }, label: 'tab-2' }, go)
    expect(go).toHaveBeenCalledWith('code', { path: '/home/jdoe/a.py' })
  })
  it('takes the tab back first, then continues its chat', () => {
    answer({ what: 'chat', label: 'tab-2' }, go)
    expect(did).toEqual([['back', 'wulver/a'], ['chat', 'wulver/a']])
    expect(go).toHaveBeenCalledWith('terminals')
  })
  it('closes the tab asked to close, and minds no window it does not know', () => {
    answer({ what: 'close', label: 'tab-9' }, go)
    expect(did).toEqual([])
    answer({ what: 'close', label: 'tab-2' }, go)
    expect(did).toEqual([['close', 'wulver/a']])
  })
  it('loaded again, closes the tab windows from before, and no other window', async () => {
    changed({ tabs: [], current: null })
    windows = ['main', 'tab-1', 'tab-12', 'sso']
    await closeLeftWindows()
    expect(shut).toEqual(['tab-1', 'tab-12'])
  })
})
