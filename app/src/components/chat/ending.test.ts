// What becomes of the messages that waited when their agent ended, with no chat view open.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const call = vi.hoisted(() => vi.fn())
vi.mock('../../rpc', () => ({ call, on: vi.fn() }))
vi.mock('../terminals/pageBar', () => ({ chatRead: vi.fn() }))

import terminalView from '../terminals/TerminalView.tsx?raw'
import { loadDraft, moveDraft } from './draft'
import { agentOver } from './ending'
import { change, held } from './held'
import { items } from './model'
import { pend } from './pending'
import { chatState, readOn } from './useChat'

type Tab = { key: string; cluster: string; session: string; node: string }
const store = new Map<string, string>()
let n = 0
let tab: Tab
const as = (agent: string) => {
  const session = `hpchub-${agent}-17000${++n}-ab12cd34`
  tab = { key: `w/${session}`, cluster: 'w', session, node: 'n1' }
}
const send = (text: string) => {
  const s = chatState(tab.key), mine = items(s.events, s.cwd, '', s.links)
  change(tab, 'pending', (ps) => [...ps, pend(text, mine, ps, Date.now(), `p${++n}`, s)])
}
const fates = (t: Tab = tab) => held(t).pending.map((p) => [p.text, p.fate])

// the agent's files, as chat.read gives them: what the one the tab is in has from the offset on
let files: Record<string, string[]> = {}
let now = 'a'
let fails = false
let apart = ''
let other: number | null | 'fails' = null  // when another chat of the folder was last written
beforeEach(() => {
  vi.useFakeTimers({ now: 1_000_000 })
  store.clear()
  vi.stubGlobal('localStorage', { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v) },
    removeItem: (k: string) => { store.delete(k) } })
  files = { a: [] }; now = 'a'; fails = false; apart = ''; other = null
  call.mockReset()
  call.mockImplementation(async (method: string, a: { offset: number; file: string }) => {
    if (fails) throw new Error('no answer')
    if (method === 'chat.elsewhere') {
      if (other === 'fails') throw new Error('no answer')
      return { ago: other === null ? null : (Date.now() - other) / 1000 }
    }
    const same = a.file === now, from = same ? Math.max(a.offset, 0) : 0
    return { file: now, offset: files[now].length, start: 0, trimmed: false, apart, links: [], reset: !!a.file && !same,
      events: files[now].slice(from).map((text, i) => ({ kind: 'user', id: `${now}${from + i}`, text })) }
  })
  as('claude')
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })
const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms)
const LOOKED = 10_001
const SURE = 72_000

describe('messages that waited when the agent ended', () => {
  it("Claude's: what its file doesn't have is back in the message box, what it took is not", async () => {
    files.a = ['hello']
    await readOn(tab)
    send('it took this'); send('and never this')
    files.a.push('it took this')
    agentOver(tab, true)
    expect(fates().map((f) => f[1])).toEqual(['checking', 'checking'])
    await pass(1)
    expect(fates()).toEqual([['and never this', 'checking']])
    expect(loadDraft(tab)).toBe('')
    await pass(LOOKED)
    expect(fates()).toEqual([['and never this', 'unsure']])
    expect(loadDraft(tab)).toBe('')
    await pass(SURE - LOOKED)
    expect(fates()).toEqual([['and never this', 'notSent']])
    expect(loadDraft(tab)).toBe('and never this')
  })

  it('one that its file has a moment later was taken', async () => {
    send('just in time')
    agentOver(tab, true)
    await pass(4_000)
    files.a = ['just in time']
    await pass(8_000)
    expect(fates()).toEqual([])
    expect(loadDraft(tab)).toBe('')
  })

  it('nor is one that its file shows a minute later, as a node that keeps what it saw does, ever called not sent', async () => {
    files.a = ['hello']
    await readOn(tab)
    send('taken at the last moment')
    agentOver(tab, true)
    await pass(58_000)
    files.a.push('taken at the last moment')
    await pass(1_000)
    expect(loadDraft(tab)).toBe('')
    await pass(SURE)
    expect(fates()).toEqual([])
    expect(loadDraft(tab)).toBe('')
  })

  it('the tab may have been in another chat and back since: nobody knows', async () => {
    files.a = ['hello']
    for (const [when, fate] of [[5_000, 'unsure'], [-2_000, 'unsure'], ['fails', 'unsure'], [-60_000, 'notSent']] as const) {
      as('claude')
      await readOn(tab)
      send('submit the job')
      other = when === 'fails' ? when : Date.now() + when
      await pass(6_000)
      agentOver(tab, true)
      await pass(2 * SURE)
      expect([when, ...fates()[0]]).toEqual([when, 'submit the job', fate])
      expect(loadDraft(tab)).toBe(fate === 'notSent' ? 'submit the job' : '')
    }
  })

  it('so it is when the cluster looks for that other chat only a while after it was asked', async () => {
    files.a = ['hello']
    const answer = call.getMockImplementation()!
    call.mockImplementation(async (...args: unknown[]) => {
      if (args[0] === 'chat.elsewhere') await new Promise((ok) => setTimeout(ok, 20_000))
      return answer(...args)
    })
    for (const [when, fate] of [[2_000, 'unsure'], [-60_000, 'notSent']] as const) {
      as('claude')
      await readOn(tab)
      send('submit the job')
      other = Date.now() + when
      await pass(6_000)
      agentOver(tab, true)
      await pass(3 * SURE)
      expect([when, ...fates()[0]]).toEqual([when, 'submit the job', fate])
      expect(loadDraft(tab)).toBe(fate === 'notSent' ? 'submit the job' : '')
    }
    await pass(700_000)  // the last read is over: none is left out for the next test
  })

  it('one that waited long is looked up as long as any', async () => {
    files.a = ['hello']
    await readOn(tab)
    send('after the long run')
    await pass(3_600_000)
    agentOver(tab, true)
    await pass(SURE)
    expect(fates()).toEqual([['after the long run', 'notSent']])
  })

  it('the tab went on in another chat: nobody knows, for the first one is not read to its end', async () => {
    files = { a: ['hello', 'go on'], b: ['another thing', 'go on'], c: [] }
    for (const [next, text] of [['b', 'submit the job'], ['b', 'go on'], ['c', 'submit the job']]) {
      as('claude')
      now = 'a'
      await readOn(tab)
      send(text)
      now = next
      agentOver(tab, true)
      await pass(2 * SURE)
      expect(fates()).toEqual([[text, 'unsure']])
      expect(loadDraft(tab)).toBe('')
    }
  })

  it("nobody knows when the file can't be read, or may be another chat's", async () => {
    for (const how of ['fails', 'apart']) {
      as('claude')
      fails = false; apart = ''
      files.a = ['hello']
      await readOn(tab)
      send('delete the old runs')
      fails = how === 'fails'; apart = how === 'apart' ? 'unsure' : ''
      agentOver(tab, true)
      await pass(2 * SURE)
      expect(fates()).toEqual([['delete the old runs', 'unsure']])
      expect(loadDraft(tab)).toBe('')
    }
  })

  it("ChatGPT's may still be taken: it says so, and goes once it was", async () => {
    as('codex')
    send('go on')
    agentOver(tab, true)
    await pass(LOOKED)
    expect(fates()).toEqual([['go on', 'unsure']])
    expect(loadDraft(tab)).toBe('')
    files.a = ['go on']
    await pass(30_001)
    expect(fates()).toEqual([])
    const reads = call.mock.calls.length
    await pass(700_000)
    expect(call.mock.calls.length).toBe(reads)  // and nothing is read any more
  })

  it('reads on for ten minutes at most', async () => {
    as('codex')
    send('go on')
    agentOver(tab, true)
    await pass(700_000)
    const reads = call.mock.calls.length
    await pass(700_000)
    expect(call.mock.calls.length).toBe(reads)
    expect(fates()).toEqual([['go on', 'unsure']])
  })

  it('goes after what you were typing', async () => {
    files.a = ['hello']
    await readOn(tab)
    change(tab, 'text', 'half a')
    send('and never this')
    agentOver(tab, true)
    await pass(SURE)
    expect(held(tab).text).toBe('half a\n\nand never this')
  })

  it('many tabs that end together are read a few at a time, and each is told', async () => {
    let at = 0, most = 0
    const answer = call.getMockImplementation()!
    files.a = ['hello']
    const tabs: Tab[] = []
    for (let i = 0; i < 10; i++) { as('claude'); tabs.push(tab); await readOn(tab); send('never taken') }
    call.mockImplementation(async (...args: unknown[]) => {
      most = Math.max(most, ++at)
      await new Promise((ok) => setTimeout(ok, 200))
      at--
      return answer(...args)
    })
    for (const t of tabs) agentOver(t, true)
    await pass(SURE + 5_000)
    expect(most).toBe(3)
    for (const t of tabs) expect(fates(t)).toEqual([['never taken', 'notSent']])
  })
})

describe('an agent that runs again', () => {
  const ended = async () => {
    files.a = ['hello']
    await readOn(tab)
    send('one')
    await pass(10)
    agentOver(tab, true)
  }
  it('nothing is called sent or not sent that was not looked up', async () => {
    await ended()
    await pass(10)
    agentOver(tab, false, Date.now())
    expect(fates()).toEqual([['one', 'unsure']])
    await pass(20_000)
    expect(fates()).toEqual([['one', 'unsure']])
    expect(loadDraft(tab)).toBe('')
  })
  it('as seen before the end, it says nothing: the check goes on', async () => {
    await ended()
    agentOver(tab, false, Date.now() - 5)
    await pass(SURE)
    expect(fates()).toEqual([['one', 'notSent']])
  })
  it('an end seen before a message was sent says nothing about that one', async () => {
    await pass(10)
    send('to the new one')
    agentOver(tab, true, Date.now() - 5)
    expect(fates()).toEqual([['to the new one', undefined]])
  })
})

describe('kept for every window', () => {
  it('a check another window or an earlier start of the app began is done here', async () => {
    files.a = ['hello']
    await readOn(tab)
    send('never taken')
    change(tab, 'pending', (ps) => ps.map((p) => ({ ...p, fate: 'checking', since: 1 })))
    agentOver(tab, true)
    await pass(LOOKED + 30_000)
    expect(fates()).toEqual([['never taken', 'notSent']])
  })
  it('is looked up also while the Terminal view shows', () => {
    expect(terminalView).toContain('if (chats && dead) agentOver(tab, true)')
  })
})

describe('a chat that comes back under a new session name', () => {
  it('takes along the message box, and what nobody knows the fate of', async () => {
    const next = { ...tab, session: 'hpchub-claude-1799999-ab12cd34', key: 'w/hpchub-claude-1799999-ab12cd34' }
    files.a = ['hello']
    await readOn(tab)
    send('never taken')
    agentOver(tab, true)
    await pass(SURE)
    send('sent just now')
    moveDraft('w', tab.session, next.session)
    expect(fates()).toEqual([])
    expect(loadDraft(next)).toBe('never taken')
    expect(fates(next)).toEqual([['sent just now', 'unsure']])
  })
})
