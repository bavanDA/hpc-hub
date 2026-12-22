// A long chat costs no more than a short one: what an update draws is counted (elements made, replies drawn), not
// timed. Every row was in the page before, so a letter in Find took 10 s in a chat of 7,000 rows (2026-12-22).
import { act as reactAct } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { inView, testPage, type PageElement } from '../../testPage'
import type { Tab } from '../terminals/tabs'
import type { ChatEvent } from './model'
import '../../rpc'
import '../reader/hits'
import './ChatView'
import './useChat'

// The chat view is imported above so its first load, seconds on a busy computer, is in no test's time: a test past its limit
// goes on, and broke every test after it. Each test still gets the code anew, from memory.
vi.resetModules()

const h = vi.hoisted(() => ({ replies: 0, reads: [] as ((r: unknown) => void)[], next: null as null | object }))
vi.mock('../markdown/MarkdownView', async () => {
  const { createElement, memo } = await import('react')
  const { splitHits } = await import('../reader/hits')
  return { MarkdownView: memo(({ text, find }: { text: string; find: string }) => {
    h.replies++
    return createElement('p', null, splitHits(text, find).map((x, k) => k % 2 ? createElement('mark', { key: k, className: 'chat-hit' }, x) : x))
  }) }
})
vi.mock('../../rpc', () => ({ on: () => () => {}, call: vi.fn((method: string) => {
  if (method === 'chat.read') { const r = h.next ?? {}; h.next = null; return Promise.resolve(r) }
  if (method === 'chat.screen') return Promise.resolve({ busy: false, mode: 'ask', ask: null, ready: true, box: true })
  return new Promise(() => {})
}) }))
vi.mock('../app/platform', () => ({ inTauri: false, isMac: false }))

let VIEW = 600
const SIZES = [120, 600, 7201]
const HEAVY = 30_000  // ms, for the three tests that compute the most: up to 1.5 s, and 10 s on processors shared by many
/** A chat of n rows: yours, a reply, a tool card, over and over. */
const chat = (n: number, from = 0): ChatEvent[] => Array.from({ length: n }, (_, j) => j + from).flatMap((i): ChatEvent[] => i % 3 === 2
  ? [{ kind: 'tool', id: `e${i}`, name: 'Bash', input: { command: `echo ${i}` } }, { kind: 'result', id: `r${i}`, tool: `e${i}`, text: 'ok', error: false }]
  : [{ kind: i % 3 ? 'text' : 'user', id: `e${i}`, text: i % 3 ? `Reply ${i} about memory` : `Question ${i}` }])

let page: ReturnType<typeof testPage>
let roots: Root[]
let taller: (id: string) => number
beforeEach(() => {
  vi.useFakeTimers()
  taller = () => 0
  VIEW = 600
  // heights the guess can't know, so what is measured later moves
  page = testPage({ get height() { return VIEW }, isList: (e) => (e.getAttribute('class') ?? '').includes('select-text'),
    row: (id) => 60 + (Number(id.slice(1)) * 37) % 90 + taller(id) })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  roots = []
  h.replies = 0
})
afterEach(async () => {
  await reactAct(async () => { for (const r of roots) r.unmount() })
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.resetModules()
})

/** Something done, and the page at rest after it. */
const act = async (fn: () => Promise<unknown>) => {
  await reactAct(async () => { await fn() })
  await reactAct(async () => page.resized())
}
const wait = (ms = 0) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
async function open(events: ChatEvent[], { shown = true, start = 0, key = 'k' } = {}) {
  const { ChatView } = await import('./ChatView')
  const { chatState } = await import('./useChat')
  Object.assign(chatState(key), { events, file: 'f', waiting: false, offset: 9, start, trimmed: start > 0 })
  const tab = { key, cluster: '', session: `hpchub-claude-host-${key}`, node: '', ended: false } as unknown as Tab
  const at = page.page.document as unknown as { createElement: (n: string) => PageElement }
  const host = at.createElement('div')
  page.body.appendChild(host)
  const root = createRoot(host as unknown as HTMLElement)
  roots.push(root)
  const show = (on: boolean) => act(async () => { root.render(<ChatView tab={tab} shown={on} title="" toggle="" onTerminal={() => {}} />) })
  await show(shown)
  await wait(50)
  const list = () => host.all().find((e) => e.list === e)!
  return { host, list, show, rows: () => host.querySelectorAll('[data-row]'),
    scroll: (top: number) => act(async () => { list().scrollTo({ top }) }),
    put: (more: object) => { h.next = more; return wait(1600) } }
}
type Chat = Awaited<ReturnType<typeof open>>

/** What fn made the page do. */
async function work(fn: () => Promise<unknown>) {
  const made = page.page.made, replies = h.replies
  await fn()
  return { made: page.page.made - made, replies: h.replies - replies }
}
const props = (e: PageElement) => Object.entries(e).find(([k]) => k.startsWith('__reactProps'))![1] as Record<string, (e: unknown) => void>
const type = (e: PageElement, value: string) => act(async () => { props(e).onChange({ target: { value } }) })
const box = (c: Chat) => c.host.querySelector('textarea')!
const openFind = async (c: Chat) => {
  await act(async () => { page.win.listeners.get('keydown')!.forEach((fn) => fn({ ctrlKey: true, key: 'f', preventDefault() {} })) })
  return c.host.querySelector('input')!
}
const marked = (c: Chat) => c.host.querySelectorAll('mark[data-on]')

describe('the work of an update does not grow with the chat', () => {
  const each = async (what: (c: Chat, n: number) => Promise<unknown>, before = async (_: Chat) => {}) => {
    const got = []
    for (const n of SIZES) {
      const c = await open(chat(n), { key: `n${n}` })
      await before(c)
      got.push(await work(() => what(c, n)))
      await c.show(false)
    }
    return got
  }
  const same = (got: { made: number; replies: number }[], made: number, replies: number) => {
    for (const g of got) {
      expect(g.made).toBeLessThanOrEqual(made)
      expect(g.replies).toBeLessThanOrEqual(replies)
    }
  }

  it('opening a chat draws the rows near its end, and shows the end', async () => {
    const got = []
    for (const n of SIZES) {
      let c!: Chat
      got.push(await work(async () => { c = await open(chat(n), { key: `n${n}` }) }))
      expect(c.rows().length).toBeLessThan(60)
      expect(inView(c.list()).seen.at(-1)?.id).toBe(`e${n - 1}`)
      expect(inView(c.list()).empty).toBe(0)
    }
    expect(Math.max(...got.map((g) => g.made)) / Math.min(...got.map((g) => g.made))).toBeLessThan(1.3)
    same(got, 1500, 30)
  })
  it('a letter in the message box draws no row', async () => {
    same(await each((c) => type(box(c), 'a')), 0, 0)
  })
  it('a letter in Find draws only the rows in the page', async () => {
    same(await each(async (c) => { await type(c.host.querySelector('input')!, 'memory'); await wait(3000) },
      async (c) => { await openFind(c); await wait(3000) }), 1500, 60)
  }, HEAVY)
  it('a new message draws itself', async () => {
    same(await each((c, n) => c.put({ file: 'f', offset: 10, events: [{ kind: 'text', id: `e${n}`, text: 'New' }] })), 60, 2)
  })
  it('scrolling through draws what comes into view', async () => {
    same(await each(async (c) => { for (let k = 0; k < 5; k++) await c.scroll(c.list().scrollTop - 100) }), 1500, 30)
  })
})

describe('chats that are not shown', () => {
  it('are not drawn until they show', async () => {
    const c = await open(chat(600), { shown: false })
    expect(c.host.all()).toHaveLength(0)
    await c.show(true)
    expect(inView(c.list()).seen.at(-1)?.id).toBe('e599')
  })
  it('take no part in the layout, and come back where you were reading, with what you typed', async () => {
    const c = await open(chat(600))
    await type(box(c), 'half a thought')
    await c.scroll(9000)
    const was = inView(c.list()).seen
    await c.show(false)
    expect(c.host.children[0].hidden).toBe(true)
    c.list().at = 0  // some web views forget it
    await c.show(true)
    expect(inView(c.list()).seen).toEqual(was)
    expect(props(box(c)).value).toBe('half a thought')
  })
})

describe('the view stays on what you read', () => {
  const steady = async (c: Chat, fn: () => Promise<unknown>) => {
    const was = new Map(inView(c.list()).seen.map((r) => [r.id, r.top]))
    await fn()
    const now = inView(c.list())
    expect(now.empty).toBe(0)
    const both = now.seen.filter((r) => was.has(r.id))
    expect(both.length).toBeGreaterThan(3)
    for (const r of both) expect(Math.abs(r.top - was.get(r.id)!)).toBeLessThan(1.1)
  }

  it('wherever you go in it there are rows, never an empty view, and a step moves by that step', async () => {
    const c = await open(chat(3000))
    for (const top of [120_000, 40_000, 0, 77_777]) {
      await c.scroll(top)
      expect(inView(c.list()).empty).toBe(0)
      expect(c.rows().length).toBeLessThan(80)
    }
    for (let k = 0; k < 40; k++) {
      const was = inView(c.list()).seen
      await c.scroll(c.list().scrollTop - 90)
      const now = new Map(inView(c.list()).seen.map((r) => [r.id, r.top]))
      expect(now.get(was[0].id)! - was[0].top).toBeCloseTo(90, 0)
    }
  })
  it('when earlier messages come in above', async () => {
    const c = await open(chat(300, 3000), { start: 500 })
    await c.scroll(400)
    const { chatState } = await import('./useChat')
    const { call } = await import('../../rpc')
    let answer = (_: unknown) => {}
    vi.mocked(call).mockImplementationOnce(() => new Promise((ok) => { answer = ok as typeof answer }))
    const scrolled = (top: number) => act(async () => {
      c.list().scrollTop = top
      props(c.list()).onScroll({ currentTarget: c.list() })
      c.list().fire('scroll')
    })
    await scrolled(300)
    await scrolled(100)  // near the top: asks
    expect(vi.mocked(call).mock.calls.at(-1)?.[0]).toBe('chat.read_before')
    await steady(c, () => act(async () => answer({ start: 0, trimmed: true, events: chat(300, 2700), links: [] })))
    expect(chatState('k').events[0].id).toBe('e2700')
  })
  it('when a row above grows, or a message comes in below', async () => {
    const c = await open(chat(600))
    await c.scroll(9000)
    const top = inView(c.list()).seen[0].id
    const over = c.rows().map((e) => e.dataset.row!).filter((id) => Number(id.slice(1)) < Number(top.slice(1)))
    expect(over.length).toBeGreaterThan(2)
    await steady(c, async () => {
      taller = (id) => id === over.at(-1) ? 250 : 0
      await c.put({ file: 'f', offset: 10, events: [{ kind: 'text', id: 'e600', text: 'New' }] })
    })
  })
})

describe('rows above that are much shorter than guessed', () => {
  const blank = (n: number, lines: number): ChatEvent[] => Array.from({ length: n }, (_, i) => ({ kind: 'text', id: `e${i}`, text: `a${'\n'.repeat(lines)}b` }))
  const fromEnd = (c: Chat) => c.list().scrollHeight - c.list().clientHeight - c.list().scrollTop
  /** Told where it scrolled to, as the browser tells it a moment later. */
  const settled = (c: Chat) => act(async () => { props(c.list()).onScroll({ currentTarget: c.list() }); c.list().fire('scroll') })

  it('a chat at its end stays there when the window gets taller, and follows the next reply', async () => {
    for (const [k, lines] of [3, 8, 20, 60].entries()) {
      VIEW = 600
      const c = await open(blank(200, lines), { key: `b${k}` })
      await settled(c)
      expect(fromEnd(c)).toBeLessThan(1)
      VIEW = 1130
      await wait()
      await settled(c)
      expect(fromEnd(c)).toBeLessThan(1)
      await c.put({ file: 'f', offset: 10, events: [{ kind: 'text', id: 'e200', text: 'New' }] })
      expect(fromEnd(c)).toBeLessThan(1)
      expect(inView(c.list()).seen.at(-1)?.id).toBe('e200')
      expect(inView(c.list()).empty).toBe(0)
      await c.show(false)
    }
  })
  it('a chat of them opens, however far off the guesses are', async () => {
    taller = () => -50
    for (const lines of [200, 400, 4000]) {
      VIEW = 600
      const c = await open(blank(200, lines), { key: `o${lines}` })
      await settled(c)
      VIEW = 2400
      await wait(500)
      await settled(c)
      expect(inView(c.list()).empty).toBe(0)
      expect(inView(c.list()).seen.at(-1)?.id).toBe('e199')
      expect(fromEnd(c)).toBeLessThan(1)
      await c.show(false)
    }
  }, HEAVY)
  it('a scroll of yours is not taken back when a row above changes before the page heard of it', async () => {
    const c = await open(chat(600))
    await c.scroll(9000)
    const at = c.list().scrollTop, top = Number(inView(c.list()).seen[0].id.slice(1))
    for (const by of [70, -40]) {
      const was = c.list().scrollTop
      c.list().scrollTop = was - 100  // the wheel: its event comes later
      const before = taller
      taller = (id) => before(id) + (Number(id.slice(1)) === top - 2 ? by : 0)
      await wait()
      expect(c.list().scrollTop).toBeCloseTo(was - 100 + by, 0)
    }
    expect(at).toBeGreaterThan(1000)
  })
})

describe('what works on the whole chat still does', () => {
  it('Find counts every match, goes to the first and on, and draws the row it is in', async () => {
    const c = await open(chat(3000))
    const input = await openFind(c)
    await type(input, 'memory')
    await wait(3000)
    expect(c.host.textContent).toContain('1 of 1000')
    expect(marked(c)).toHaveLength(1)
    expect(marked(c)[0].closest('[data-row]')!.dataset.row).toBe('e1')
    await act(async () => { props(c.host.querySelector('input')!).onKeyDown({ key: 'Enter', shiftKey: true, preventDefault() {} }) })
    expect(c.host.textContent).toContain('1000 of 1000')
    expect(marked(c)[0].closest('[data-row]')!.dataset.row).toBe('e2998')
  })
  it('Find says so when earlier messages are not read yet', async () => {
    const c = await open(chat(60), { start: 500 })
    await openFind(c)
    expect(c.host.textContent).toContain('Searching the messages read so far.')
  })
  it('Prompts goes to your message above, also one far out of the page', async () => {
    const c = await open(chat(3000))
    const up = () => act(async () => { props(c.host.all().find((e) => e.getAttribute('aria-label') === 'Previous prompt')!).onClick({}) })
    await up()
    const first = inView(c.list()).seen.map((r) => r.id)
    for (let k = 0; k < 30; k++) await up()
    const at = inView(c.list())
    expect(at.empty).toBe(0)
    expect(Number(at.seen[0].id.slice(1))).toBeLessThan(Number(first[0].slice(1)) - 80)
    expect(at.seen.some((r) => Number(r.id.slice(1)) % 3 === 0 && Math.abs(r.top - 16) < 2)).toBe(true)
  }, HEAVY)
  it('a card you opened is still open when you come back to it', async () => {
    const c = await open(chat(600))
    const card = () => c.rows().find((e) => e.dataset.row === 'e599')!.querySelector('button')!
    await act(async () => { props(card()).onClick({}) })
    expect(card().getAttribute('aria-expanded')).toBe('true')
    await c.scroll(0)
    expect(c.rows().some((e) => e.dataset.row === 'e599')).toBe(false)
    await c.scroll(1e9)
    expect(card().getAttribute('aria-expanded')).toBe('true')
  })
  it('the row the keyboard is in stays in the page, with the ones beside it', async () => {
    const c = await open(chat(600))
    const button = c.rows().find((e) => e.dataset.row === 'e599')!.querySelector('button')
    Object.assign(page.page.document, { activeElement: button })
    await c.scroll(0)
    expect(c.rows().map((e) => e.dataset.row)).toEqual(expect.arrayContaining(['e0', 'e597', 'e598', 'e599']))
    expect(button!.isConnected).toBe(true)
  })
  it('all rows of a selection stay in the page, so it is copied whole', async () => {
    const c = await open(chat(600))
    await c.scroll(9000)
    const from = c.rows()[5]
    page.page.selection = { anchorNode: from.querySelector('p') ?? from, focusNode: from }
    for (let k = 0; k < 12; k++) {
      page.page.selection.focusNode = c.rows().at(-1)!
      await c.scroll(c.list().scrollTop + 500)
    }
    const ids = c.rows().map((e) => Number(e.dataset.row!.slice(1)))
    expect(ids[0]).toBe(Number(from.dataset.row!.slice(1)))
    expect(ids).toEqual(ids.map((_, i) => ids[0] + i))
    expect(ids.length).toBeGreaterThan(40)
  })
  it('a screen reader hears which row of how many it is on', async () => {
    const c = await open(chat(600))
    expect(c.rows().at(-1)!.getAttribute('aria-posinset')).toBe('600')
    expect(c.rows().at(-1)!.getAttribute('aria-setsize')).toBe('600')
  })
})
