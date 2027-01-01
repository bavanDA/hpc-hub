// A paused push: when one file is refused, the ones before it are settled, and only the spots left are picked again.
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { testPage } from '../../../testPage'
import { useSync } from './useSync'

const MOVED = 'Everything was left as it is now.'
const REFUSED = 'Keep theirs, or press Stop.'
const h = vi.hoisted(() => ({ told: [] as string[], sent: [] as string[], refuse: true, running: '',
  end: (() => {}) as (e: unknown) => void }))
const state = (...paths: string[]) => ({ push: true, stage: 'back', spots: paths.map((path) => ({ path, index: 0 })) })
vi.mock('../../../rpc', () => ({ on: () => () => {}, call: vi.fn(async (method: string, p: { path?: string; to?: string }) => {
  h.sent.push(p.path ? `${method} ${p.path}` : method)
  if (method === 'latex.git_settle' && p.path === 'b.tex' && h.refuse) throw new Error(REFUSED)
  if (method === 'latex.git_sync') h.sent[h.sent.length - 1] += ` to=${p.to}`
  if (method === 'latex.git_sync_state') return { ...state('b.tex'), running: h.running }
  if (method === 'latex.git_sync_stop') return { stopped: true, kept: true, written: '', said: MOVED }
  return { id: 'ab12cd' }
}) }))
vi.mock('../../../hooks', () => ({ useEvent: (_: string, fn: (e: unknown) => void) => { h.end = fn } }))
vi.mock('../../useToast', () => ({ useToast: () => (text: string) => { h.told.push(text) } }))

const ARGS = { where: { cluster: 'c', folder: '~/paper' }, commits: () => [], onSave: async () => true,
  onPause: () => {}, onFiles: () => {}, refresh: async () => {}, setSel: () => {} } as Parameters<typeof useSync>[0]
let root: Root
let got: ReturnType<typeof useSync>
function Page() {
  got = useSync(ARGS)
  return null
}
beforeEach(async () => {
  const page = testPage({ height: 600, isList: () => false, row: () => 40 })
  for (const [k, v] of Object.entries(page.globals)) vi.stubGlobal(k, v)
  h.told.length = h.sent.length = 0
  h.refuse = true
  h.running = ''
  const host = (page.page.document as unknown as { createElement: (n: string) => HTMLElement }).createElement('div')
  root = createRoot(host)
  await act(async () => { root.render(<Page />) })
})
afterEach(async () => {
  await act(async () => { root.unmount() })
  vi.unstubAllGlobals()
})

it('after a refused file only the spots that are left are shown, and it goes on with those', async () => {
  await act(async () => { await got.settle({ 'a.tex': [{ take: 'mine' }], 'b.tex': [{ take: 'mine' }] }) })
  expect([h.told, got.paused?.spots.map((s) => s.path)]).toEqual([[REFUSED], ['b.tex']])
  h.refuse = false
  h.sent.length = 0
  await act(async () => { await got.settle({ 'b.tex': [{ take: 'theirs' }] }) })
  expect([h.sent, got.paused]).toEqual([['latex.git_settle b.tex', 'latex.git_sync_continue'], null])
})

it('asks where a push goes, and sends the answer', async () => {
  await act(async () => { await got.start(true) })
  await act(async () => { h.end({ id: 'ab12cd', done: true, ok: false, error: 'Where?', error_kind: 'push-where',
    details: { branch: 'work', target: 'main', remote: 'origin' } }) })
  expect(got.run?.where).toEqual({ branch: 'work', target: 'main' })
  await act(async () => { await got.start(true, 'own') })
  expect(h.sent).toEqual(['latex.git_sync to=', 'latex.git_sync to=own'])
})

it('Stop says what was left as it is', async () => {
  await act(async () => { await got.stop() })
  expect(h.told).toEqual([MOVED])
})

it('a push that still runs, from another window, is followed to its end and not offered to continue', async () => {
  h.running = 'ef34ab'
  await act(async () => { await got.resume({ syncing: true } as Parameters<typeof got.resume>[0]) })
  expect([got.paused, got.run?.id]).toEqual([null, 'ef34ab'])
  await act(async () => { h.end({ id: 'ef34ab', done: true, ok: true, result: state('b.tex') }) })
  expect(got.paused?.spots.length).toBe(1)
})
