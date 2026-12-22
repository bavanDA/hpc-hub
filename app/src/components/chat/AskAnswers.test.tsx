// The question card: a command whose first lines were missing could be approved without a word about it, several
// choices could not be picked, and "Type something else" had nowhere to type.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { sameScreen } from './state'
import type { Ask, Screen } from './model'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('../useToast', () => ({ useToast: () => () => {} }))
const { AskAnswers, AskDetail } = await import('./AskAnswers')

const CUT: Ask = { id: 'a1', question: 'Do you want to proceed?', detail: 'echo step 30\nchmod +x run.sh', permission: true, cut: 27,
  options: [{ key: '1', label: 'Yes', look: true }, { key: '2', label: 'No' }] }
const nothing = async () => null
const card = (ask: Ask, more: { looked?: boolean; phone?: boolean } = {}) => renderToStaticMarkup(
  <><AskDetail ask={ask} phone={!!more.phone} /><AskAnswers ask={ask} tabKey="t" who="Claude" phone={!!more.phone}
    looked={!!more.looked} press={nothing} write={nothing} fail={() => {}} /></>)
// what stands between the tags
const textOf = (inner: string) => [...`>${inner}<`.matchAll(/>([^<]*)</g)].map((m) => m[1]).join('')
const buttons = (html: string) => [...html.matchAll(/<button([^>]*)>(.*?)<\/button>/g)]
  .map(([, attrs, inner]) => ({ text: textOf(inner), off: / disabled=""/.test(attrs), attrs }))

describe('a question whose start is missing', () => {
  it('says how much is missing, and Yes waits until you looked; No does not', () => {
    const html = card(CUT)
    expect(html).toContain('27 lines above are missing here')
    expect(buttons(html).map((b) => b.off)).toEqual([true, false])
    expect(buttons(card(CUT, { looked: true })).map((b) => b.off)).toEqual([false, false])
    expect(card({ ...CUT, cut: -1 })).toContain('The start is missing here')
  })
  it('on a phone, which has no terminal, only No can be said', () => {
    const html = card(CUT, { phone: true, looked: true })
    expect(html).toContain('on your computer')
    expect(buttons(html).map((b) => b.off)).toEqual([true, false])
  })
  it('a whole one has no note, and its long lines wrap', () => {
    const html = card({ ...CUT, cut: 0, options: [{ key: '1', label: 'Yes' }] })
    expect(html).not.toContain('missing')
    expect(html).toContain('whitespace-pre-wrap')
    expect(buttons(html)[0].off).toBe(false)
  })
})

it('several choices are boxes to check, with a button that sends them', () => {
  const html = card({ id: 'b.10', question: 'Which fruits?', detail: '', permission: false, options: [
    { key: '1', label: 'Apple', checked: true }, { key: '2', label: 'Pear', checked: false },
    { key: 'move:+2', label: 'Submit', done: true }] })
  const all = buttons(html)
  expect(all[0].attrs).toContain('role="checkbox" aria-checked="true"')
  expect(all[1].attrs).toContain('aria-checked="false"')
  expect(all[2]).toMatchObject({ text: 'Submit', off: false })
  expect(all.map((b) => b.text)).toEqual(['☑Apple', '☐Pear', 'Submit'])
})

it('the mode last seen stays only while a question hides it', () => {
  const was: Screen = { busy: false, mode: 'plan', ask: null }
  expect(sameScreen(was, { busy: false, mode: '', ask: CUT }).mode).toBe('plan')
  expect(sameScreen(was, { busy: false, mode: '', ask: null }).mode).toBe('')
  expect(sameScreen(was, { busy: false, mode: 'plan', ask: null })).toBe(was)
  expect(sameScreen(null, { busy: false, mode: '', ask: null }).mode).toBe('')
})

it('Bypass has its own name, and is no mode to pick', async () => {
  const { MODES, OTHER_MODES } = await import('./model')
  expect(MODES.map((m) => m.value)).toEqual(['ask', 'edits', 'plan', 'auto'])
  expect(OTHER_MODES.bypass.label()).toBe('Bypass: asks nothing')
  expect(OTHER_MODES.bypass.note('Claude')).toContain('without asking you')
  expect(OTHER_MODES.auto).toBeUndefined()
})

describe('having looked in the terminal', () => {
  it('counts for that question only, however you went there, and also once the Chat view was gone meanwhile', async () => {
    const { looked, toTerminal } = await import('./looked')
    const { chatState } = await import('./useChat')
    const tab = chatState('t1')
    toTerminal('t1')
    expect(looked('t1', undefined)).toBe(false)  // nothing was asked
    tab.screen = { busy: false, mode: '', ask: CUT }
    expect(looked('t1', 'a1')).toBe(false)
    toTerminal('t1')
    expect(looked('t1', 'a1')).toBe(true)
    expect(looked('t1', 'a2')).toBe(false)
    expect(looked('t2', 'a1')).toBe(false)
  })
  it('is set by the Chat | Terminal switch and by the card\'s own link', async () => {
    const terminal = (await import('../terminals/TerminalView.tsx?raw')).default
    expect(terminal).toMatch(/const setView = [^\n]+\n\s+if \(v === 'terminal'\) toTerminal\(tab\.key\)/)
    expect(terminal).toContain("onTerminal={() => setView('terminal')}")
    expect((await import('./ChatView.tsx?raw')).default).toContain('looked={looked(tab.key, ask.id)}')
  })
})

it('a backend from before, which names no question, still gets answers it knows', async () => {
  const hook = (await import('./useChat.ts?raw')).default
  expect(hook).toContain("ask === undefined ? { ...where, key: k }")
  const view = (await import('./ChatView.tsx?raw')).default
  expect(view).toContain('(ask.id ?? ask.question).split')
  expect(buttons(card({ ...CUT, id: undefined, cut: undefined, options: [{ key: '1', label: 'Yes' }] }))[0].off).toBe(false)
})
