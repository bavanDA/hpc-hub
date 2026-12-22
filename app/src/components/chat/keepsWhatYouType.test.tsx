// What a person typed, pasted or sent stays until it is sent or taken out, and the view says only what is so
// (2026-12-22: pictures gone after a look at the terminal, a waiting message gone too, a model shown that was refused).
import { act as reactAct } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { testPage, type PageElement } from '../../testPage'
import type { Tab } from '../terminals/tabs'
import type { ChatEvent, Screen } from './model'

type Done = { ok: (v: unknown) => void; no: (e: Error) => void }
const h = vi.hoisted(() => ({ screen: {} as object, down: '', calls: [] as { method: string; args: Record<string, unknown> }[],
  waits: new Map<string, unknown[]>(), hold: new Set<string>() }))
vi.mock('../markdown/MarkdownView', async () => {
  const { createElement } = await import('react')
  return { MarkdownView: ({ text }: { text: string }) => createElement('p', { 'data-md': '' }, text) }
})
vi.mock('../../rpc', () => ({ on: () => () => {}, call: vi.fn((method: string, args: Record<string, unknown>) => {
  h.calls.push({ method, args })
  if (h.hold.has(method)) return new Promise((ok, no) => { h.waits.set(method, [...h.waits.get(method) ?? [], { ok, no }]) })
  if (method === 'chat.read' || method === 'chat.screen') {
    return h.down ? Promise.reject(new Error(h.down)) : Promise.resolve(method === 'chat.read' ? {} : { ...h.screen })
  }
  return Promise.resolve(method.endsWith('_models') ? [] : method.includes('profile') ? { profiles: [] } : null)
}) }))
vi.mock('../app/platform', () => ({ inTauri: false, isMac: false }))
vi.mock('../app/clipboard', () => ({ copyText: async () => {}, readClipboard: async () => '', readImage: async () => null }))

const IDLE: Screen = { busy: false, mode: 'ask', ask: null, ready: true, box: true }
const QUESTION = { question: 'Do you want to proceed?', detail: 'sbatch job.sh', options: [{ key: '1', label: 'Yes' }], permission: true }

let page: ReturnType<typeof testPage>
let roots: Root[]
let store: Map<string, string>
beforeEach(() => {
  vi.useFakeTimers()
  page = testPage({ height: 600, isList: (e) => e.getAttribute('data-list') !== null, row: () => 200 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  store = new Map()
  vi.stubGlobal('localStorage', { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v) },
    removeItem: (k: string) => { store.delete(k) } })
  roots = []
  Object.assign(h, { screen: IDLE, down: '', calls: [], waits: new Map(), hold: new Set() })
})
afterEach(async () => {
  await reactAct(async () => { for (const r of roots) r.unmount() })
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.resetModules()
})
const act = async (fn: () => unknown) => {
  await reactAct(async () => { await fn() })
  await reactAct(async () => { await vi.advanceTimersByTimeAsync(20) })
  await reactAct(async () => page.resized())
}
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const props = (e: PageElement) => Object.entries(e).find(([k]) => k.startsWith('__reactProps'))![1] as Record<string, (e?: unknown) => void>
const tab = { key: 'k', cluster: 'wulver', session: 'hpchub-claude-1-ab12cd34', node: '', ended: false } as unknown as Tab
const TALK: ChatEvent[] = [{ kind: 'user', id: 'u1', text: 'Hi' }, { kind: 'text', id: 'a1', text: 'Hello' }]

/** A chat on the page; leave: you look at the terminal or another page, and it is gone from this one. */
async function open(events = TALK, over = false) {
  const { ChatView } = await import('./ChatView')
  const { chatState } = await import('./useChat')
  Object.assign(chatState('k'), { events, file: 'f', waiting: false, offset: 9, using: { model: 'claude-opus-5-6', effort: 'high' } })
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(host)
  const root = createRoot(host as unknown as HTMLElement)
  roots.push(root)
  await act(() => root.render(<ChatView tab={tab} shown over={over} title="" toggle="" onTerminal={() => {}} />))
  await wait(1600)
  const box = () => host.querySelector('textarea')!
  const buttons = () => host.querySelectorAll('button')
  const button = (words: string) => buttons().find((b) => b.textContent.includes(words) || b.getAttribute('aria-label') === words)!
  return { host, box, button, text: () => host.textContent,
    leave: () => act(() => { root.unmount(); roots.splice(roots.indexOf(root), 1); host.parentNode?.removeChild(host) }),
    type: (value: string) => act(() => props(box()).onChange({ target: { value } })),
    typed: () => box().value || (props(box()) as unknown as { value: string }).value,
    press: (key: string) => act(() => props(box()).onKeyDown({ key, preventDefault() {}, stopPropagation() {}, nativeEvent: {} })),
    paste: (files: object[]) => act(() => props(box()).onPaste({ preventDefault() {}, currentTarget: box(),
      clipboardData: { getData: () => '', types: ['Files'], items: files.map((f) => ({ kind: 'file', type: (f as { type: string }).type, getAsFile: () => f })) } })),
    click: (words: string) => act(() => props(button(words)).onClick()),
    pictures: () => host.querySelectorAll('img').length }
}
const picture = (name: string) => ({ name, type: 'image/png', arrayBuffer: async () => new Uint8Array([1]).buffer })
const waiting = (method: string) => h.waits.get(method) as Done[]
const sent = () => h.calls.filter((c) => c.method === 'chat.send').map((c) => c.args.text)
const PATHS = ['a', 'b', 'c'].map((x) => `/home/jdoe/.hpc-hub/pastes/paste-${x}.png`)

describe('what you pasted', () => {
  it('is there after a look at another page, in its order, and goes with your message', async () => {
    h.hold.add('terminals.paste_image')
    let c = await open()
    await c.paste(['a.png', 'b.png', 'c.png'].map(picture))
    expect(c.pictures()).toBe(3)
    await c.leave()
    await act(() => waiting('terminals.paste_image').forEach((w, i) => w.ok(PATHS[i])))  // they land meanwhile
    c = await open()
    expect(c.pictures()).toBe(3)
    await c.type('what are these?')
    await c.press('Enter')
    expect(sent()).toEqual([`what are these? ${PATHS.join(' ')}`])
    await c.leave()
    expect((await open()).pictures()).toBe(3)  // in your message, on its way; the box is empty
    expect([...store.keys()].filter((k) => k.includes('attached'))).toEqual([])
  })
  it('a PDF copied with a picture comes too', async () => {
    const c = await open()
    await c.paste([picture('a.png'), { ...picture('paper.pdf'), type: 'application/pdf' }])
    expect(h.calls.map((x) => x.method)).toEqual(expect.arrayContaining(['terminals.paste_image', 'terminals.paste_file']))
  })
})

describe('a message on its way', () => {
  it('is still there after a look at another page', async () => {
    let c = await open()
    await c.type('and the other runs?')
    await c.press('Enter')
    expect(c.text()).toContain('and the other runs?')
    await c.leave()
    c = await open()
    expect(c.text()).toContain('and the other runs?')
  })
  it('refused while you were on another page: it is in the box again, with its pictures', async () => {
    let c = await open()
    h.hold.add('chat.send')
    h.hold.add('terminals.paste_image')
    await c.paste([picture('a.png')])
    await act(() => waiting('terminals.paste_image')[0].ok(PATHS[0]))
    await c.type('look at this')
    await c.press('Enter')
    await c.leave()
    await act(() => waiting('chat.send')[0].no(new Error('Claude asks something')))
    c = await open()
    expect(c.typed()).toBe('look at this')
    expect(c.pictures()).toBe(1)
  })
  it('refused while you typed the next one: both are in the box', async () => {
    const c = await open()
    h.hold.add('chat.send')
    await c.type('the first')
    await c.press('Enter')
    await c.type('the second')
    await act(() => waiting('chat.send')[0].no(new Error('Claude asks something')))
    expect(c.typed()).toBe('the second\n\nthe first')
  })
  it('back in the box once its session ended, and only once', async () => {
    let c = await open()
    await c.type('never taken')
    await c.press('Enter')
    await c.leave()
    c = await open(TALK, true)
    expect(c.typed()).toBe('never taken')
    await c.type('')
    await c.leave()
    expect((await open(TALK, true)).typed()).toBe('')
  })
})

describe('the Model menu', () => {
  const model = (c: Awaited<ReturnType<typeof open>>) => c.host.querySelectorAll('button[aria-expanded]')
    .find((b) => b.textContent.startsWith('Model'))!.textContent
  const pick = async (c: Awaited<ReturnType<typeof open>>, name: string) => {
    await c.click('Model')
    await act(() => props(c.host.querySelectorAll('[role="menuitem"]').find((b) => b.textContent.startsWith(name))!).onClick())
  }
  it('shows what is on, not a pick that was refused', async () => {
    h.hold.add('chat.send')
    const c = await open()
    await pick(c, 'Haiku')
    expect(sent()).toEqual(['/model haiku'])
    await act(() => waiting('chat.send')[0].no(new Error('answer it first')))
    expect(model(c)).toBe('ModelOpus 5.6')
  })
  it('nor one Claude still asks about; what Claude says it switched to is on', async () => {
    const c = await open()
    await pick(c, 'Haiku')
    h.screen = { ...IDLE, box: false, ask: { ...QUESTION, question: 'Switch model?' } }
    await wait(1600)
    expect(model(c)).toBe('ModelOpus 5.6')
    await c.leave()
    h.screen = IDLE
    expect(model(await open([...TALK, { kind: 'note', id: 'n', text: 'Set model to `Haiku 5.5` and saved as your default' }]))).toContain('Haiku')
  })
  it('says that new sessions get it too', async () => {
    const c = await open()
    await c.click('Model')
    expect(c.text()).toContain('New Claude sessions will use it too.')
  })
})

describe('Esc', () => {
  const stops = () => h.calls.filter((c) => c.method === 'chat.stop').length
  const window = (k: string, e: object) => act(() => page.win.listeners.get(k)?.forEach((fn) => fn(e as Record<string, unknown>)))
  it('stops Claude while it works, from the message box, and only then', async () => {
    const c = await open()
    await c.press('Escape')
    expect(stops()).toBe(0)  // at rest a second Esc opens its rewind menu
    h.screen = { ...IDLE, busy: true }
    await wait(1600)
    expect(c.text()).toContain('Esc stops Claude')
    await c.press('Escape')
    expect(stops()).toBe(1)
  })
  it('closes an open menu and leaves Claude at work; so does a click beside it', async () => {
    h.screen = { ...IDLE, busy: true }
    const c = await open()
    const menu = () => c.host.querySelector('[role="menu"]')
    for (const which of ['Commands', 'Model', 'Effort']) {
      await c.click(which)
      expect(menu()).toBeTruthy()
      await c.press('Escape')
      await window('keydown', { key: 'Escape' })
      expect(menu()).toBeNull()
    }
    expect(stops()).toBe(0)
    await c.click('Commands')
    await window('mousedown', { target: c.box() })
    expect(menu()).toBeNull()
  })
})

describe('what the view says is so', () => {
  it('with the connection cut: that it tries again, not that Claude works', async () => {
    h.screen = { ...IDLE, busy: true }
    const c = await open()
    expect(c.text()).toContain('Claude is working')
    h.down = 'ssh: connect to host login01 port 22: Connection timed out'
    await wait(1600)
    expect(c.text()).not.toContain('Claude is working')
    expect(c.text()).toContain("Can't reach this chat right now. Trying again…")
    expect(c.host.querySelector('details')!.textContent).toContain('Connection timed out')
    h.down = ''
    await wait(1600)
    expect(c.text()).toContain('Claude is working')
  })
  it('a question below while you read further up is named', async () => {
    const c = await open(Array.from({ length: 30 }, (_, i) => ({ kind: 'text', id: `a${i}`, text: `Reply ${i}` })))
    await act(() => c.host.querySelector('[data-list]')!.scrollTo({ top: 100 }))
    expect(c.text()).not.toContain('is waiting for your answer')
    h.screen = { ...IDLE, box: false, ask: QUESTION }
    await wait(1600)
    expect(c.text()).toContain('Claude is waiting for your answer')
  })
  it('a plan is open to read, and a command of several lines opens whole', async () => {
    const c = await open([{ kind: 'tool', id: 't1', name: 'ExitPlanMode', input: { plan: '# Do it\n\nthe last step' } },
      { kind: 'tool', id: 't2', name: 'Bash', input: { command: 'cat > a.sh\nrm -r old' } }])
    expect(c.text()).toContain('the last step')
    expect(c.text()).not.toContain('rm -r old')
    await c.click('cat > a.sh')
    expect(c.host.querySelector('[data-command]')!.textContent).toBe('cat > a.sh\nrm -r old')
  })
  it('words read from the side their language does', async () => {
    const c = await open([{ kind: 'user', id: 'u', text: 'سلام' }])
    expect(c.box().getAttribute('dir')).toBe('auto')
    expect(c.host.querySelectorAll('[dir="auto"]').some((e) => e.textContent === 'سلام')).toBe(true)
  })
})
