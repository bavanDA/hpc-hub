// What a person typed, pasted or sent stays until it is sent or taken out, and the view says only what is so
// (2026-12-22: pictures gone after a look at the terminal, a waiting message gone too, a model shown that was refused).
import { act as reactAct } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { testPage, type PageElement } from '../../testPage'
import type { Tab } from '../terminals/tabs'
import type { ChatEvent, Screen } from './model'
import en from '../../../../hpc_hub/locales/en.json'
import './ChatView'
import './draft'
import './held'
import './useChat'

// The chat view is imported above so its first load, seconds on a busy computer, is in no test's time: a test past its limit
// goes on, and broke every test after it. Each test still gets the code anew, from memory.
vi.resetModules()

type Done = { ok: (v: unknown) => void; no: (e: Error) => void }
const h = vi.hoisted(() => ({ screen: {} as object, down: '', calls: [] as { method: string; args: Record<string, unknown> }[],
  waits: new Map<string, unknown[]>(), hold: new Set<string>(), toasts: [] as unknown[][] }))
vi.mock('../useToast', () => ({ useToast: () => (...said: unknown[]) => { h.toasts.push(said); return () => {} } }))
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
  if (method === 'chat.elsewhere') return Promise.resolve({ ago: null })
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
  // every window reads the same storage, and is told what another one changed
  const say = (k: string, v: string | null) => { if (v === null) store.delete(k); else store.set(k, v)
    setTimeout(() => page.win.listeners.get('storage')?.forEach((fn) => fn({ key: k, newValue: v }))) }
  vi.stubGlobal('localStorage', { getItem: (k: string) => store.get(k) ?? null, setItem: say, removeItem: (k: string) => say(k, null),
    get length() { return store.size }, key: (n: number) => [...store.keys()][n] ?? null })
  roots = []
  Object.assign(h, { screen: IDLE, down: '', calls: [], waits: new Map(), hold: new Set(), toasts: [] })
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

/** The app's code as one window has it. After vi.resetModules() the next one is another window: a tab moved out. */
const appWindow = async () => ({ ...await import('./ChatView'), ...await import('./useChat'), ...await import('./held'), ...await import('./draft') })
/** A chat on the page; leave: you look at the terminal or another page, and it is gone from this one. */
async function open(events = TALK, over = false, from?: Awaited<ReturnType<typeof appWindow>>, extra: object = {}) {
  const { ChatView, chatState } = from ?? await appWindow()
  Object.assign(chatState('k'), { events, file: 'f', waiting: false, offset: 9, using: { model: 'claude-opus-5-6', effort: 'high' } })
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(host)
  const root = createRoot(host as unknown as HTMLElement)
  roots.push(root)
  await act(() => root.render(<ChatView tab={tab} shown over={over} title="" toggle="" onTerminal={() => {}} {...extra} />))
  await wait(1600)
  const box = () => host.querySelector('textarea')!
  const buttons = () => host.querySelectorAll('button')
  const button = (words: string) => buttons().find((b) => b.textContent.includes(words) || b.getAttribute('aria-label') === words)!
  return { host, box, button, text: () => host.textContent,
    leave: () => act(() => { root.unmount(); roots.splice(roots.indexOf(root), 1); host.parentNode?.removeChild(host) }),
    type: (value: string) => act(() => props(box()).onChange({ target: { value } })),
    typed: () => box().value || (props(box()) as unknown as { value: string }).value,
    press: (key: string, more = {}) => act(() => props(box()).onKeyDown({ key, ...more, preventDefault() {}, stopPropagation() {}, nativeEvent: {} })),
    paste: (files: object[]) => act(() => props(box()).onPaste({ preventDefault() {}, currentTarget: box(),
      clipboardData: { getData: () => '', types: ['Files'], items: files.map((f) => ({ kind: 'file', type: (f as { type: string }).type, getAsFile: () => f })) } })),
    click: (words: string) => act(() => props(button(words)).onClick()),
    pictures: () => host.querySelectorAll('img').length,
    inBox: () => buttons().filter((b) => b.getAttribute('aria-label') === en.terminals.chat.picture.remove).length }
}
const LOOKED = 72_000  // by then a chat that ended was read a last time (ending.ts)
const picture = (name: string) => ({ name, type: 'image/png', arrayBuffer: async () => new Uint8Array([1]).buffer })
const waiting = (method: string) => h.waits.get(method) as Done[]
const sent = () => h.calls.filter((c) => c.method === 'chat.send').map((c) => c.args.text)
const PATHS = ['a', 'b', 'c'].map((x) => `/home/jdoe/.hpc-hub/pastes/paste-${x}.png`)

describe("what you type in the agent's terminal", () => {
  const TERMINAL = { shown: false, terminal: true, barShown: true, slot: () => {} }
  it('never comes into the chat box, and back in Chat only what is still there does', async () => {
    const from = await appWindow()
    const c = await open(TALK, false, from, TERMINAL)
    for (const draft of ['rm -r', 'rm -rf old and then', '']) { h.screen = { ...IDLE, draft }; await wait(7000) }
    expect(c.typed()).toBe('')
    h.screen = { ...IDLE, draft: 'half' }
    await wait(7000)
    h.screen = { ...IDLE, draft: '' }  // sent there just now: the last look still holds the half
    const back = (extra: object) => act(() => roots[0].render(<from.ChatView tab={tab} shown over={false} title="" toggle="" onTerminal={() => {}} {...extra} />))
    await back({ slot: () => {} })
    await wait(1600)
    expect(c.typed()).toBe('')
    await back(TERMINAL)
    h.screen = { ...IDLE, draft: 'still there' }
    await wait(7000)
    await back({ slot: () => {} })
    await wait(1600)
    expect(c.typed()).toBe('still there')
    await back(TERMINAL)
    h.screen = { ...IDLE, draft: '' }  // gone there (sent, or the agent restarted): yours here stays, never lost
    await wait(7000)
    await back({ slot: () => {} })
    await wait(1600)
    expect(c.typed()).toBe('still there')
  })
})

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
  it('to an agent that has ended is back in the box, and no bug report is offered', async () => {
    h.hold.add('chat.send')
    const c = await open()
    for (const [kind, offered] of [['agent-ended', { report: false }], ['', {}]] as const) {
      await c.type('go on')
      await c.press('Enter')
      await act(() => waiting('chat.send').at(-1)!.no(Object.assign(new Error('Not sent'), { kind })))
      expect(c.typed()).toBe('go on')
      expect(h.toasts.at(-1)).toEqual(['Not sent', { kind: 'error', ...offered }])
    }
  })
  it('goes once, however fast Enter comes again', async () => {
    const c = await open()
    await c.type('only once')
    const enter = props(c.box()).onKeyDown
    await act(() => { for (let i = 0; i < 2; i++) enter({ key: 'Enter', preventDefault() {}, nativeEvent: {} }) })
    expect(sent()).toEqual(['only once'])
  })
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
    expect(c.text()).toContain('Checking whether Claude took it')
    expect(c.typed()).toBe('')
    await wait(LOOKED)
    expect(c.typed()).toBe('never taken')
    await c.type('')
    await c.leave()
    c = await open(TALK, true)
    await wait(LOOKED)
    expect(c.typed()).toBe('')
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
  it('that ends a word being composed (Chinese, Japanese) is the input method\'s; so is Enter', async () => {
    h.screen = { ...IDLE, busy: true }
    const c = await open()
    await c.type('你好')
    await c.press('Escape', { keyCode: 229 })
    await c.press('Enter', { keyCode: 229 })
    expect(stops()).toBe(0)
    expect(sent()).toEqual([])
    expect(c.typed()).toBe('你好')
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
  it('and a command, a path or a date among them as it is written', async () => {
    const said = 'این را با --force اجرا کن:\n./run.sh -n 4\nتا 2026-12-22'
    const c = await open([{ kind: 'user', id: 'u', text: said }])
    expect(c.host.querySelectorAll('bdi').map((e) => e.textContent)).toEqual(['--force', './run.sh -n 4', '2026-12-22'])
    expect(c.text()).toContain(said)
  })
})

// a tab moved to a window of its own, and back: two windows, one storage
describe('in two windows', () => {
  const two = async () => {
    const main = await appWindow()
    vi.resetModules()
    const own = await appWindow()
    expect(main.held).not.toBe(own.held)  // two copies of the code, as in two windows
    return { main, own }
  }
  type Chat = Awaited<ReturnType<typeof open>>
  const paste = async (c: Chat, method: 'image' | 'file', path: string) => {
    h.hold.add(`terminals.paste_${method}`)
    h.waits.delete(`terminals.paste_${method}`)
    await c.paste([method === 'image' ? picture('a.png') : { ...picture('a.pdf'), type: 'application/pdf' }])
    await act(() => waiting(`terminals.paste_${method}`)[0].ok(path))
  }
  const PDF = '/p/tmp/pasted/a.pdf'
  const names = (c: Chat) => c.text().split('a.pdf').length - 1

  for (const both of [false, true]) {
    const when = both ? 'both open' : 'moved out and back'
    it(`sent there, a picture, a file and the text are gone here (${when})`, async () => {
      const { main, own } = await two()
      let m = await open(TALK, false, main)
      await paste(m, 'image', PATHS[0])
      await paste(m, 'file', PDF)
      await m.type('first')
      if (!both) await m.leave()
      const o = await open(TALK, false, own)
      expect([o.typed(), o.inBox(), names(o)]).toEqual(['first', 1, 1])
      await o.press('Enter')
      if (!both) { await o.leave(); m = await open(TALK, false, main) }
      expect(m.typed()).toBe('')
      await m.type('second')
      await m.press('Enter')
      expect(sent()).toHaveLength(2)
      expect(sent()[0]).toContain(PATHS[0])
      expect(sent()[0]).toContain(PDF)
      expect(sent()[1]).toBe('second')
    })
    it(`put in the box there, it is here (${when})`, async () => {
      const { main, own } = await two()
      let m = await open(TALK, false, main)
      await m.type('start')
      if (!both) await m.leave()
      const o = await open(TALK, false, own)
      await paste(o, 'image', PATHS[0])
      await paste(o, 'file', PDF)
      await o.type('start and more')
      if (!both) { await o.leave(); m = await open(TALK, false, main) }
      expect([m.typed(), m.inBox(), names(m)]).toEqual(['start and more', 1, 1])
      await paste(m, 'image', PATHS[1])
      await m.press('Enter')
      for (const x of [PATHS[0], PATHS[1], PDF]) expect(sent()[0]).toContain(x)
    })
    it(`a message on its way there shows here, and comes back once if never taken (${when})`, async () => {
      const { main, own } = await two()
      let m = await open(TALK, false, main)
      if (!both) await m.leave()
      const o = await open(TALK, false, own)
      await o.type('and the other runs?')
      await o.press('Enter')
      if (!both) { await o.leave(); m = await open(TALK, false, main) }
      expect(m.text().split('and the other runs?')).toHaveLength(2)
      await m.leave()
      m = await open(TALK, true, main)
      await wait(LOOKED)
      expect(m.typed()).toBe('and the other runs?')
      await m.type('')
      await m.leave()
      await o.leave()
      const again = [await open(TALK, true, own), await open(TALK, true, main)]
      await wait(LOOKED)
      expect(again.map((c) => c.typed())).toEqual(['', ''])
    })
    it(`refused there: in the box here, once (${when})`, async () => {
      const { main, own } = await two()
      let m = await open(TALK, false, main)
      if (!both) await m.leave()
      const o = await open(TALK, false, own)
      await paste(o, 'image', PATHS[0])
      await o.type('look')
      h.hold.add('chat.send')
      await o.press('Enter')
      if (!both) { await o.leave(); m = await open(TALK, false, main) }
      await m.type('the next one')
      await act(() => waiting('chat.send')[0].no(new Error('Claude asks something')))
      expect([m.typed(), m.inBox()]).toEqual(['the next one\n\nlook', 1])
      h.hold.delete('chat.send')
      await m.press('Enter')
      await m.leave()
      if (both) await o.leave()
      const again = await open(TALK, false, own)
      expect([again.typed(), again.inBox()]).toEqual(['', 0])
      expect(sent()).toHaveLength(2)
    })
  }
  it('two pasting at the same time lose nothing', async () => {
    const { main, own } = await two()
    const m = await open(TALK, false, main), o = await open(TALK, false, own)
    h.hold.add('terminals.paste_image')
    await m.paste([picture('a.png')])
    await o.paste([picture('b.png')])
    await act(() => waiting('terminals.paste_image').forEach((w, i) => w.ok(PATHS[i])))
    expect([m.inBox(), o.inBox()]).toEqual([2, 2])
  })
  it('a message the agent has, or holds in its box on the way in, is not put back into yours', async () => {
    const { main, own } = await two()
    let m = await open(TALK, false, main)
    await m.leave()
    const o = await open(TALK, false, own)
    await o.type('yes')
    await o.press('Enter')
    await o.leave()
    h.screen = { ...IDLE, draft: 'yes' }
    m = await open(TALK, false, main)
    expect(m.typed()).toBe('')
    // what this window's screen showed before the tab was away says nothing about now
    await m.leave()
    store.clear()
    main.chatState('k').screen = { ...IDLE, draft: 'from before' }
    h.screen = IDLE
    expect((await open(TALK, false, main)).typed()).toBe('')
  })
  it('ended with both open: each says the same, and it is in the box once', async () => {
    const { main, own } = await two()
    const o = await open(TALK, false, own), m = await open(TALK, false, main)
    await o.type('never taken')
    await o.press('Enter')
    h.screen = { ...IDLE, ended: true }
    await wait(1600)
    for (const c of [o, m]) expect(c.text()).toContain('Checking whether Claude took it')
    await wait(11_000)
    for (const c of [o, m]) {
      expect(c.text()).toContain("can't tell whether Claude took this")
      expect(c.typed()).toBe('')
    }
    await wait(LOOKED)
    for (const c of [o, m]) {
      expect(c.text()).toContain('Not sent: the chat ended')
      expect(c.typed()).toBe('never taken')
    }
    h.screen = IDLE  // started again in the same session
    await wait(3200)
    for (const c of [o, m]) {
      expect(c.text()).not.toContain('Not sent: the chat ended')
      expect(c.typed()).toBe('never taken')
    }
  })
  it('a short answer said before, further up than the other window read, is not taken for this one', async () => {
    const { main, own } = await two()
    const o = await open(TALK, false, own)
    await o.type('yes')
    await o.press('Enter')
    await o.leave()
    const longer: ChatEvent[] = [{ kind: 'user', id: 'u0', text: 'yes' }, { kind: 'text', id: 'a0', text: 'Fine' }, ...TALK]
    const m = await open(longer, true, main)
    await wait(LOOKED)
    expect(m.typed()).toBe('yes')
  })
  it('and the other way round: with less read, one that arrived is not offered again', async () => {
    const { main, own } = await two()
    const o = await open([{ kind: 'user', id: 'u0', text: 'yes' }, ...TALK], false, own)
    await o.type('yes')
    await o.press('Enter')
    await o.leave()
    const m = await open([...TALK, { kind: 'user', id: 'u2', text: 'yes' }], true, main)
    await wait(LOOKED)
    expect(m.typed()).toBe('')
  })
  it('a window that closes waits for what is on its way', async () => {
    const { own } = await two()
    const o = await open(TALK, false, own)
    h.hold.add('terminals.paste_image')
    await o.paste([picture('a.png')])
    let closed = false
    void own.onTheWay().then(() => { closed = true })
    await wait(5000)
    expect(closed).toBe(false)
    await act(() => waiting('terminals.paste_image')[0].ok(PATHS[0]))
    expect(closed).toBe(true)
    void own.onTheWay().then(() => { closed = false })
    await wait(1)
    expect(closed).toBe(false)  // nothing on its way: at once
  })
})

it('Clear chat previews and drafts: a message refused before it does not come back after', async () => {
  const from = await appWindow()
  let c = await open(TALK, false, from)
  h.hold.add('chat.send')
  await c.type('not taken')
  await c.press('Enter')
  await c.leave()
  await act(() => waiting('chat.send')[0].no(new Error('Claude asks something')))
  from.clearDrafts()
  c = await open(TALK, false, from)
  expect(c.typed()).toBe('')
  expect([...store.keys()].filter((k) => k.startsWith('hpchub-chat'))).toEqual([])
})
