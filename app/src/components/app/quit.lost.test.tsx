// Quitting with text in Papers that the storage of this device didn't take: the app asks first, however it is closed.
import { act as reactAct } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })  // platform.ts looks at window

import { en } from '../../i18n'
import { testPage, type PageElement } from '../../testPage'
import '../latex/kept'
import './quit'

vi.resetModules()  // each test is a new run of the app

type Close = { preventDefault: () => void }
const h = vi.hoisted(() => ({ ended: 0, onClose: async (_e: object) => {}, full: false, slow: 0, copies: 0,
  sessions: [] as object[], during: () => {} }))
vi.mock('@tauri-apps/api/window', () => ({ getCurrentWindow: () => ({
  destroy: async () => { h.ended++ },
  onCloseRequested: async (fn: (e: object) => Promise<void>) => { h.onClose = fn; return () => {} } }) }))
vi.mock('./platform', () => ({ inTauri: true }))
vi.mock('../../rpc', () => ({ on: () => () => {},
  call: async (m: string) => m === 'sessions.list' ? h.sessions : [] }))
vi.mock('../code/draftNews', () => ({ noteKept: () => {}, sayOld: () => true }))
vi.mock('../code/drafts', () => ({ paperDrafts: async () => [], setPaperDraft: async () => {
  h.copies++
  h.during()
  if (h.slow) await new Promise((ok) => setTimeout(ok, h.slow))
  return !h.full
} }))

let page: ReturnType<typeof testPage>
let root: Root
let type: (text: string) => void
let app: { quit: () => Promise<void>; disconnectAndQuit: () => Promise<void> }
const go = async (ms = 0) => { await reactAct(async () => { await vi.advanceTimersByTimeAsync(ms) }) }
beforeEach(async () => {
  vi.useFakeTimers()
  page = testPage({ height: 600, isList: () => false, row: () => 0 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  Object.assign(h, { ended: 0, full: false, slow: 0, copies: 0, sessions: [], during: () => {} })
  const { useQuit } = await import('./quit')
  const { kept } = await import('../latex/kept')
  type = (text) => kept.set('w:/p/a.tex',
    { path: '/p/a.tex', text, saved: 'one', sha: 's', eol: 'lf', readOnly: '', sent: [] })
  const App = () => {
    const all = useQuit()
    app = all
    return all.dialog
  }
  const host = (page.page.document as unknown as { createElement: (n: string) => PageElement }).createElement('div')
  page.body.appendChild(host)
  root = createRoot(host as unknown as HTMLElement)
  await reactAct(async () => root.render(<App />))
  await go()
})
afterEach(async () => {
  await reactAct(async () => root.unmount())
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.resetModules()
})
/** X: the window closes unless that is prevented, as Tauri does it. */
const pressX = async () => {
  let stay = false
  await h.onClose({ preventDefault: () => { stay = true } } satisfies Close)
  if (!stay) h.ended++
}
const words = en.app.quit
const asks = () => page.body.textContent.includes(words.notKeptAsk)
const click = async (label: string) => {
  const button = page.body.querySelectorAll('button').find((b) => b.textContent === label)!
  const props = Object.entries(button).find(([k]) => k.startsWith('__reactProps'))![1] as { onClick: () => void }
  await reactAct(async () => { props.onClick() })
  await go()
}
const run = async (fn: () => Promise<void>, ms = 5000) => {
  await reactAct(async () => { const p = fn(); await vi.advanceTimersByTimeAsync(ms); await p })
}

it('closes without a question when nothing was typed, or what you typed is kept', async () => {
  h.full = true
  await run(pressX)
  expect([h.ended, asks()]).toEqual([1, false])
  h.full = false
  type('mine')
  await run(app.quit)
  expect([h.ended, asks(), h.copies]).toEqual([2, false, 1])
})
it.each([['X', pressX], ['the menu', () => app.quit()], ['Disconnect and quit', () => app.disconnectAndQuit()]])(
  'asks when it is closed with %s; Keep it open keeps it, and it asks again', async (_, leave) => {
    h.full = true
    type('mine')
    for (let k = 0; k < 2; k++) {
      await run(leave)
      expect([h.ended, asks()]).toEqual([0, true])
      await click(words.keepOpen)
      expect([h.ended, asks()]).toEqual([0, false])
    }
    await run(pressX)
    expect([h.ended, asks()]).toEqual([0, true])
    await click(words.quit)
    expect(h.ended).toBe(1)
  })
it('asks when the storage takes too long, after a second and a half', async () => {
  h.slow = 60_000
  type('mine')
  await run(pressX, 1600)
  expect([h.ended, asks()]).toEqual([0, true])
})
it('X pressed twice, or X while the menu quits, does not close past the question', async () => {
  for (const first of [pressX, () => app.quit()]) {
    Object.assign(h, { slow: 400, full: true })
    type('mine')
    await reactAct(async () => {
      const both = [first()]
      await vi.advanceTimersByTimeAsync(200)
      both.push(pressX())
      await vi.advanceTimersByTimeAsync(5000)
      await Promise.all(both)
    })
    expect([h.ended, asks()]).toEqual([0, true])
    await click(words.keepOpen)
  }
})
it('a letter typed while it waits is kept too, without a question', async () => {
  h.slow = 100
  h.during = () => { if (h.copies === 1) type('mine and more') }
  type('mine')
  await run(pressX)
  expect([h.ended, asks(), h.copies]).toEqual([1, false, 2])
})
it('a sign-in that runs is asked about first', async () => {
  h.sessions = [{ id: 'w', state: 'Signing in' }]
  h.full = true
  type('mine')
  await run(pressX)
  expect([h.ended, asks(), page.body.textContent.includes(words.stillConnecting)]).toEqual([0, false, true])
  await click(words.quit)
  await go(100)
  expect([h.ended, asks()]).toEqual([0, true])
})
