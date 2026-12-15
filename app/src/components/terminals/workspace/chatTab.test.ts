// A chat resumed from an agent's window goes on in its ended tab: 2026-12-09 report, "there should be two different
// sessions, but duplicates show".
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Tab } from '../tabs'
import type { KeptTab } from './types'
import runSource from '../../tools/run.ts?raw'

const h = vi.hoisted(() => ({ tabs: [] as unknown[] }))

vi.mock('../../../rpc', () => ({ call: vi.fn(async () => null), on: () => () => {} }))
vi.mock('../tabs', () => ({ openTmux: vi.fn(() => 'opened'), close: vi.fn() }))
vi.mock('../tabStore', () => ({
  getState: () => ({ tabs: h.tabs, current: null }),
  getTab: (key: string) => (h.tabs as Tab[]).find((x) => x.key === key), select: vi.fn(),
}))
vi.mock('./open', () => ({ revive: vi.fn() }))
vi.mock('./sync', () => ({ noteReplaced: vi.fn() }))
vi.mock('../../chat/draft', () => ({ moveDraft: vi.fn() }))

const { openChat } = await import('./chatTab')
const { sameChat } = await import('../continueChat')
const { close, openTmux } = await import('../tabs')
const { select } = await import('../tabStore')
const { revive } = await import('./open')
const { noteReplaced } = await import('./sync')
const { putSpace, resetStore } = await import('./store')
const { EMPTY } = await import('./types')

const FIRST = 'hpchub-claude-812300-3f2a9c1e'
const OLD = 'hpchub-claude-812345-3f2a9c1e'
const NEW = 'hpchub-claude-812399-3f2a9c1e'
const OTHER = 'hpchub-claude-812345-77aa01bc'
const command = { argv: ['ssh'], name: NEW, node: 'n0057', title: 'Claude · survey' }

/** A tab open here: live (its connection runs) or over, as the cluster keeps it. */
function open(session: string, state: KeptTab['state'], cluster = 'wulver') {
  const live = state === 'live'
  h.tabs.push({ key: `${cluster}/${session}`, cluster, session, pty: live ? 1 : null, ended: !live })
  return { session, kind: 'tmux', title: 'Claude · survey', color: '', node: 'n0042', job: '', folder: '', state,
    ended: live ? 0 : 100 } as KeptTab
}
const keep = (...tabs: KeptTab[]) => putSpace('wulver', { ...EMPTY, tabs })
const tab = (session: string) => (h.tabs as Tab[]).find((x) => x.session === session)

beforeEach(() => {
  h.tabs = []
  resetStore()
  vi.clearAllMocks()
})

describe('a chat resumed from an agent window', () => {
  it('goes on in its ended tab, which the new session replaces', () => {
    keep(open(OLD, 'ended'))
    expect(openChat('wulver', command)).toBe(`wulver/${NEW}`)
    expect(revive).toHaveBeenCalledWith(tab(OLD), command, 'n0057')
    expect(noteReplaced).toHaveBeenCalledWith('wulver', NEW, OLD)
    expect(select).toHaveBeenCalledWith(`wulver/${NEW}`)
    expect(openTmux).not.toHaveBeenCalled()
  })

  it('leaves one tab when the chat had several ended ones', () => {
    keep(open(FIRST, 'gone'), open(OLD, 'ended'))
    openChat('wulver', command)
    expect(revive).toHaveBeenCalledTimes(1)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('in the same job attaches its own tab again, which said Ended', () => {
    keep(open(NEW, 'ended'))
    openChat('wulver', command)
    expect(revive).toHaveBeenCalledWith(tab(NEW), command, 'n0057')
    expect(noteReplaced).not.toHaveBeenCalled()
  })

  it('opens a tab of its own for another chat, a running one, or one on another cluster', () => {
    const other = open(OTHER, 'ended'), running = open(OLD, 'live')
    open(FIRST, 'ended', 'yale')
    keep(other, running)
    expect(openChat('wulver', command)).toBe('opened')
    expect(openTmux).toHaveBeenCalledWith('wulver', command)
    expect(revive).not.toHaveBeenCalled()
    expect(close).not.toHaveBeenCalled()
  })

  it('leaves a tab that only lost its connection: its session may still run', () => {
    const kept = open(OLD, 'ended')
    keep({ ...kept, state: 'live' })
    openChat('wulver', command)
    expect(revive).not.toHaveBeenCalled()
  })

  it('is how an agent started in the app opens', () => {
    expect(runSource).toMatch(/'tools\.agent_start'[^;]*openChat\(cluster, c\)/)
  })
})

describe('the same chat', () => {
  it.each([[OLD, NEW, true], [OLD, 'hpchub-claude-3f2a9c1e', true], [OLD, OTHER, false],
    [OLD, 'hpchub-codex-812345-3f2a9c1e', false], ['hpchub-codex-812345-143015', 'hpchub-codex-812399-143015', false],
    ['work', 'work', false]])('%s and %s: %s', (a, b, want) => expect(sameChat(a, b)).toBe(want))
})
