// Continue on a dead tab, and Get node with sessions ticked under Bring back (the owner's mockup): with no node the
// real Get a node window opens set to the size of the job that ended; with one, the session comes back on it at once.
// After Get node the ticked ones wait for the node, then come back one by one.
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Cluster, Session } from '../../../types/clusters'

const h = vi.hoisted(() => ({
  calls: [] as [string, Record<string, unknown>][],
  sessions: {} as Record<string, Session>,
  open: new Set<string>(),
  fail: '',
  unsaved: '',  // the session whose agent saved no chat: a new one starts
  slow: null as Promise<void> | null,  // bring_back answers once it is over
}))

vi.mock('../../../rpc', () => ({
  call: vi.fn(async (method: string, params: Record<string, unknown>) => {
    h.calls.push([method, params])
    if (method === 'clusters.waiting_node') return { job: '812399' }
    if (method === 'workspace.read') return { tabs: [], jobs: {}, offered: [], last: '', by: '', updated: 0 }
    if (method === 'workspace.bring_back') {
      if (h.slow) await h.slow
      if (h.fail === params.session) throw new Error('Claude never saved this chat')
      return { argv: ['ssh'], name: `${params.session}-new`, node: 'n0057',
        ...(h.unsaved === params.session ? { new_chat: '~/survey' } : {}) }
    }
    return null
  }),
  on: () => () => {},
}))
vi.mock('../../clusters/store', () => ({
  clusterSnapshot: () => ({ sessions: h.sessions }),
  watchClusters: () => () => {},
}))
vi.mock('../tabs', () => ({ openTmux: vi.fn() }))
vi.mock('../tabStore', () => ({
  getTab: (key: string) => (h.open.has(key) ? { key, banners: [] } : undefined),
}))
vi.mock('../banners', () => ({ banner: vi.fn(), addBanner: vi.fn() }))
vi.mock('./open', () => ({ revive: vi.fn() }))
vi.mock('./sync', () => ({ noteReplaced: vi.fn() }))

const box = new Map<string, string>()  // what the chat boxes keep
vi.stubGlobal('localStorage', { getItem: (k: string) => box.get(k) ?? null, setItem: (k: string, v: string) => box.set(k, v),
  removeItem: (k: string) => box.delete(k) })

const { continueTab, continueWay } = await import('./continue')
const { nodeWindowNow, closeNodeWindow } = await import('./askNode')
const { afterWindow, check } = await import('./run')
const { getStore, resetStore } = await import('./store')
const { backText } = await import('./Notes')
const { runMark } = await import('./marks')
const { addBanner, banner } = await import('../banners')
const { openTmux } = await import('../tabs')
const { loadDraft, saveDraft } = await import('../../chat/draft')
const { revive } = await import('./open')

const CLAUDE = 'hpchub-claude-812345-3f2a9c1e'
const SHELL = 'hpchub-term-1202-101500'
const kept = { session: CLAUDE, kind: 'tmux' as const, title: 'Claude · survey', color: '', node: 'n0042',
  job: '812345', folder: '/home/jdoe/survey', state: 'gone' as const, ended: 1000 }
const job = { state: 'TIMEOUT', end: 1000, cpus: 8, mem_gb: 32, time: '04:00:00', partition: 'general' }
const wulver = { id: 'wulver', name: 'Wulver', host: 'wulver.example.edu',
  profile: { cpus: 2, mem_gb: 8, time: '04:00:00', partition: 'general', account: 'ab12', qos: 'standard' },
  ask_node: false } as unknown as Cluster
const flush = () => new Promise((r) => setTimeout(r, 0))

beforeEach(() => {
  h.calls = []
  h.sessions = {}
  h.open = new Set()
  h.fail = ''
  h.unsaved = ''
  h.slow = null
  box.clear()
  resetStore()
  closeNodeWindow()
  vi.mocked(openTmux).mockClear()
  vi.mocked(revive).mockClear()
  vi.mocked(addBanner).mockClear()
})

describe('Continue on a dead tab', () => {
  it('with no node opens the Get a node window set to the size of the job that ended', () => {
    continueTab('wulver', wulver, kept, job, '')
    const w = nodeWindowNow()
    expect(w?.also).toBe(CLAUDE)
    expect(w?.cluster.profile).toMatchObject({ cpus: 8, mem_gb: 32, time: '04:00:00', account: 'ab12', qos: 'standard' })
    expect(h.calls.filter(([m]) => m === 'workspace.bring_back')).toEqual([])
  })

  it('with a node brings the chat back on it at once, without sending an automatic message', async () => {
    h.open.add(`wulver/${CLAUDE}`)
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    continueTab('wulver', wulver, kept, job, 'n0057')
    await flush()
    expect(h.calls).toContainEqual(['workspace.bring_back', { cluster: 'wulver', session: CLAUDE, message: '' }])
    expect(revive).toHaveBeenCalledOnce()  // into its old tab
    expect(nodeWindowNow()).toBeNull()
    expect(getStore().runs.wulver).toBeUndefined()  // one Continue leaves no note behind
  })

  it('Open again on a chat that ended by itself sends no message', async () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    continueTab('wulver', wulver, { ...kept, state: 'ended' }, job, 'n0057', true)
    await flush()
    expect(h.calls).toContainEqual(['workspace.bring_back', { cluster: 'wulver', session: CLAUDE, message: '' }])
    expect(openTmux).toHaveBeenCalledOnce()  // not open here: a new tab
  })

  it('with fresh=true opens the Get a node window even when a node already runs', () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    continueTab('wulver', wulver, kept, job, 'n0057', false, true)
    const w = nodeWindowNow()
    expect(w?.also).toBe(CLAUDE)
    expect(w?.fresh).toBe(true)
    expect(w?.cluster.profile).toMatchObject({ cpus: 8, mem_gb: 32 })
    expect(h.calls.filter(([m]) => m === 'workspace.bring_back')).toEqual([])
  })

  it('needs no node for a session that ran on the login node', () => {
    expect(continueWay({ ...kept, node: '' }, '')).toBe('now')
    expect(continueWay(kept, '')).toBe('window')
  })

  it('on a server, which has no nodes, starts at once instead of waiting for one, and Retry does too', async () => {
    const here = { ...kept, node: '', job: '', state: 'ended' as const }
    h.open.add(`mine/${CLAUDE}`)
    h.fail = CLAUDE
    h.sessions = { mine: { id: 'mine', state: 'Connected', connected: true } }
    continueTab('mine', wulver, here, {}, '', true)
    expect(getStore().runs.mine).toMatchObject({ phase: 'node', node: '' })  // never 'wait'
    await flush()
    expect(getStore().runs.mine).toBeUndefined()
    h.fail = ''
    vi.mocked(banner).mock.lastCall![3]!()  // Retry
    await flush()
    expect(h.calls.filter(([m]) => m === 'workspace.bring_back')).toHaveLength(2)
    expect(revive).toHaveBeenCalledOnce()
    expect(getStore().runs.mine).toBeUndefined()
  })

  it('on a server that is not connected, starts once it is', async () => {
    h.sessions = { mine: { id: 'mine', state: 'Disconnected', connected: false } }
    continueTab('mine', wulver, { ...kept, node: '' }, {}, '')
    check(h.sessions)
    expect(h.calls).toEqual([])
    expect(runMark(getStore().runs.mine, CLAUDE)).toBe('starting')  // never "Waiting for node"
    h.sessions = { mine: { id: 'mine', state: 'Connected', connected: true } }
    check(h.sessions)
    await flush()
    expect(h.calls.filter(([m]) => m === 'workspace.bring_back')).toHaveLength(1)
    expect(getStore().runs.mine).toBeUndefined()
  })
})

describe('A tab that needs no node, while others wait for one', () => {
  const connected = { id: 'wulver', state: 'Connected' as const, connected: true }
  const asking = { id: 'wulver', state: 'Requesting compute node' as const, connected: true }
  const brought = () => h.calls.filter(([m]) => m === 'workspace.bring_back').map(([, p]) => p.session)
  const onLogin = { ...kept, session: SHELL, node: '', job: '' }

  it('starts at once; the others still wait, and come back on their node', async () => {
    h.sessions = { wulver: asking }
    afterWindow('wulver', [{ session: CLAUDE, message: '' }], '812345')
    continueTab('wulver', wulver, onLogin, {}, '')
    expect(runMark(getStore().runs.wulver, SHELL)).toBe('starting')
    expect(runMark(getStore().runs.wulver, CLAUDE)).toBe('waiting')
    await flush()
    expect(brought()).toEqual([SHELL])
    expect(getStore().runs.wulver).toMatchObject({ phase: 'wait', picks: [{ session: CLAUDE }], done: [] })
    h.sessions = { wulver: { ...connected, node: 'n0057', job: '812399' } }
    check(h.sessions)
    await flush()
    expect(brought()).toEqual([SHELL, CLAUDE])
    expect(getStore().runs.wulver).toMatchObject({ phase: 'done', node: 'n0057', done: [CLAUDE] })
  })

  it('goes on when a node is asked for while it starts, once, and also when that request is cancelled', async () => {
    let over = () => {}
    h.slow = new Promise((ok) => { over = ok })
    h.sessions = { wulver: connected }
    continueTab('wulver', wulver, onLogin, {}, '')
    h.sessions = { wulver: asking }
    afterWindow('wulver', [{ session: CLAUDE, message: '' }, { session: SHELL, message: '' }], '812345')
    check(h.sessions)
    expect(getStore().runs.wulver).toMatchObject({ phase: 'wait', doing: SHELL })
    h.sessions = { wulver: connected }
    check(h.sessions)  // cancelled: only the one that waited is forgotten
    expect(getStore().runs.wulver.picks.map((p) => p.session)).toEqual([SHELL])
    over()
    await flush()
    expect(brought()).toEqual([SHELL])
    expect(getStore().runs.wulver).toBeUndefined()
  })

  it('keeps going when the node comes before it is back', async () => {
    let over = () => {}
    h.slow = new Promise((ok) => { over = ok })
    h.sessions = { wulver: asking }
    afterWindow('wulver', [{ session: CLAUDE, message: '' }], '812345')
    continueTab('wulver', wulver, onLogin, {}, '')
    h.sessions = { wulver: { ...connected, node: 'n0057', job: '812399' } }
    check(h.sessions)
    check(h.sessions)
    expect(brought()).toEqual([SHELL])  // one at a time
    over()
    await flush(); await flush()
    expect(brought()).toEqual([SHELL, CLAUDE])
    expect(getStore().runs.wulver).toMatchObject({ phase: 'done', done: [SHELL, CLAUDE] })
  })
})

describe('Request new node while another node runs', () => {
  const picks = [{ session: CLAUDE, message: 'continue' }]

  it('does not bring back on the existing node when the window is dismissed without requesting', () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', picks, '812399')
    check(h.sessions)
    expect(getStore().runs.wulver).toBeUndefined()
    expect(h.calls.filter(([m]) => m === 'workspace.bring_back')).toEqual([])
  })

  it('waits for the new node and brings the session back on it, or clears on cancel', async () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', picks, '812399')
    h.sessions = { wulver: { id: 'wulver', state: 'Requesting compute node', connected: true, node: 'n0057', job: '812399' } }
    check(h.sessions)
    expect(getStore().runs.wulver?.phase).toBe('wait')
    // Cancelled: returns to Connected with the old job
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    check(h.sessions)
    expect(getStore().runs.wulver).toBeUndefined()

    // Requested again and granted a brand-new job on n0099
    afterWindow('wulver', picks, '812399')
    h.sessions = { wulver: { id: 'wulver', state: 'Requesting compute node', connected: true, node: 'n0057', job: '812399' } }
    check(h.sessions)
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0099', job: '812400' } }
    check(h.sessions)
    await flush(); await flush()
    expect(h.calls).toContainEqual(['workspace.bring_back', { cluster: 'wulver', session: CLAUDE, message: 'continue' }])
    expect(getStore().runs.wulver).toMatchObject({ phase: 'done', node: 'n0099', done: [CLAUDE] })
  })
})

describe('Get node with sessions ticked', () => {
  const picks = [{ session: CLAUDE, message: 'continue' }, { session: SHELL, message: '' }]

  it('waits for the node, then brings each back on it, in order', async () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true } }
    afterWindow('wulver', picks, '812345')
    expect(getStore().runs.wulver).toBeUndefined()  // no request seen yet
    h.sessions = { wulver: { id: 'wulver', state: 'Requesting compute node', connected: true } }
    check(h.sessions)
    expect(runMark(getStore().runs.wulver, CLAUDE)).toBe('waiting')
    await flush()
    expect(getStore().runs.wulver.job).toBe('812399')  // the request in the queue, for the banner
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    check(h.sessions)
    expect(getStore().runs.wulver.phase).toBe('node')
    await flush(); await flush()
    expect(h.calls.filter(([m]) => m === 'workspace.bring_back').map(([, p]) => [p.session, p.message]))
      .toEqual([[CLAUDE, 'continue'], [SHELL, '']])
    expect(getStore().runs.wulver).toMatchObject({ phase: 'done', node: 'n0057', done: [CLAUDE, SHELL] })
  })

  it('brings nothing back when the window closed without asking for a node', () => {
    vi.useFakeTimers()
    try {
      h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true } }
      afterWindow('wulver', picks, '812345')
      vi.advanceTimersByTime(30000)
      h.sessions = { wulver: { id: 'wulver', state: 'Requesting compute node', connected: true } }
      check(h.sessions)
      expect(getStore().runs.wulver).toBeUndefined()
    } finally {
      vi.useRealTimers()
    }
  })

  it('forgets them when the request ends without a node (cancelled)', () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Requesting compute node', connected: true } }
    afterWindow('wulver', picks, '812345')
    check(h.sessions)
    expect(getStore().runs.wulver.phase).toBe('wait')
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true } }
    check(h.sessions)
    expect(getStore().runs.wulver).toBeUndefined()
  })

  it('says so when no chat was saved, and keeps the message you wrote for the old one in the box', async () => {
    h.unsaved = CLAUDE
    h.open.add(`wulver/${CLAUDE}`)
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', [{ session: CLAUDE, message: 'go on' }, { session: SHELL, message: '' }], '812345')
    await flush(); await flush()
    expect(vi.mocked(revive)).toHaveBeenCalledTimes(1)  // the old tab is on the new node, not left on the old one
    expect(vi.mocked(addBanner).mock.calls).toEqual([[`wulver/${CLAUDE}-new`, expect.stringContaining('not sent')]])
    expect(loadDraft({ cluster: 'wulver', session: `${CLAUDE}-new` })).toBe('go on')
    expect(getStore().runs.wulver).toMatchObject({ done: [CLAUDE, SHELL], failed: [] })
    expect(backText(getStore().runs.wulver)).toBe('2 sessions are back on n0057.')  // nobody got a message
  })

  it('puts the kept message before what was in the box already', async () => {
    h.unsaved = CLAUDE
    saveDraft({ cluster: 'wulver', session: CLAUDE }, 'half a thought')
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', [{ session: CLAUDE, message: 'go on' }], '812345')
    await flush()
    expect(loadDraft({ cluster: 'wulver', session: `${CLAUDE}-new` })).toBe('go on\n\nhalf a thought')
  })

  it('shows the message in the bar when this computer could not keep it', async () => {
    h.unsaved = CLAUDE
    vi.spyOn(box, 'set').mockImplementation(() => { throw new Error('full') })
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', [{ session: CLAUDE, message: 'go on' }], '812345')
    await flush()
    vi.restoreAllMocks()
    expect(vi.mocked(addBanner).mock.calls[0][1]).toContain('not sent: go on')
  })

  it('says the agents got their message when they did', async () => {
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', [{ session: CLAUDE, message: 'go on' }], '812345')
    await flush()
    expect(backText(getStore().runs.wulver)).toContain('got its message')
  })

  it('goes on with the others when one can\'t come back, and says so on its tab', async () => {
    h.fail = CLAUDE
    h.open.add(`wulver/${CLAUDE}`)
    h.sessions = { wulver: { id: 'wulver', state: 'Connected', connected: true, node: 'n0057', job: '812399' } }
    afterWindow('wulver', picks, '812345')
    await flush(); await flush()
    expect(getStore().runs.wulver).toMatchObject({ phase: 'done', done: [SHELL], failed: [CLAUDE] })
    expect(vi.mocked(banner).mock.calls[0][1]).toContain('Claude never saved this chat')
  })
})
