// The app is closed with unsaved text in a paper: the text is back in the next run, and saving it still asks when the
// file changed meanwhile.
import { beforeAll, beforeEach, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ files: {} as Record<string, string>, disk: new Map<string, string>(), lost: false, wait: 0,
  full: false }))
vi.mock('../../rpc', () => ({
  on: () => () => {},
  call: vi.fn(async (m: string, a: { path: string; text: string; base_sha: string }) => {
    const there = h.files[a.path]
    if (m === 'latex.read') return { path: a.path, text: there, sha: `sha:${there}`, eol: 'lf', writable: true }
    if (`sha:${there}` !== a.base_sha) return { saved: false, sha: `sha:${there}` }
    h.files[a.path] = a.text
    if (h.lost) throw new Error('Connection lost')
    return { saved: true, sha: `sha:${a.text}` }
  }),
}))
vi.mock('../code/drafts', () => ({
  paperDrafts: async () => {
    const found = [...h.disk].map(([key, held]) => [key, JSON.parse(held)])
    if (h.wait) await new Promise((ok) => setTimeout(ok, h.wait))
    return found
  },
  setPaperDraft: async (key: string, held?: object) => {
    if (h.full) return false
    if (held) h.disk.set(key, JSON.stringify(held))
    else h.disk.delete(key)
    return true
  },
}))

const A = '/p/a.tex', B = '/p/b.tex'
let back: string[] = [], over: string[] = []
const say = (path: string) => { back.push(path); return () => over.push(path) }
/** A new run of the app: nothing is left in memory. */
async function run(folder = '/p') {
  vi.resetModules()
  h.wait = 0
  const { openDocs } = await import('./openDoc')
  const { keepNow } = await import('./kept')
  const docs = openDocs('w', folder, { save: () => {}, read: () => {}, back: say })
  await docs.start(`${folder}/a.tex`)
  return { docs, quit: keepNow, type: (text: string) => docs.edit(text, docs.state().doc!.version) }
}

beforeAll(async () => { await import('./openDoc') }, 60_000)  // the first import can take seconds on a busy computer
beforeEach(() => {
  Object.assign(h, { files: { [A]: 'one', [B]: 'two', '/q/a.tex': 'other' }, lost: false, full: false })
  h.disk.clear()
  back = []
  over = []
})

it('text that was not saved is back in the next run, in its own paper, and saves', async () => {
  const first = await run()
  await first.docs.load(B)
  first.type('two, mine')
  await first.quit()
  expect((await run('/q')).docs.text()).toBe('other')
  expect(back).toEqual([])
  const next = await run()
  expect([next.docs.state().doc?.path, next.docs.text(), next.docs.state().dirty, back]).toEqual([B, 'two, mine', true, [B]])
  expect(await next.docs.save()).toBe(true)
  await next.quit()
  expect([h.files[B], h.disk.size]).toEqual(['two, mine', 0])
})
it('a file someone changed meanwhile is a question, not overwritten', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  h.files[A] = 'a co-author’s'
  const next = await run()
  expect(await next.docs.save()).toBe(false)
  expect([h.files[A], next.docs.text(), next.docs.from()]).toEqual(['a co-author’s', 'mine', 'one'])
  expect(next.docs.state().conflict?.path).toBe(A)
})
it('a save whose answer was lost is no question in the next run', async () => {
  const first = await run()
  first.type('mine')
  h.lost = true
  expect(await first.docs.save()).toBe(false)
  await first.quit()
  h.lost = false
  const next = await run()
  expect(await next.docs.save()).toBe(true)
  expect(next.docs.state().dirty).toBe(false)
})
/** The next run, whose storage answers after ms. The file is opened from the list before that. */
async function early(ms: number) {
  vi.resetModules()
  h.wait = ms
  const { openDocs } = await import('./openDoc')
  const { keepNow } = await import('./kept')
  const docs = openDocs('w', '/p', { save: () => {}, read: () => {}, back: say })
  void docs.start(A)
  await docs.load(A)
  return { docs, quit: keepNow, type: (text: string) => docs.edit(text, docs.state().doc!.version) }
}
it('a file opened before the storage has answered still shows the text from before', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  const next = await early(100)
  expect([next.docs.text(), back]).toEqual(['mine', [A]])
})
it('text from before that comes too late waits for its turn, and what you typed instead stays too', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  const next = await early(2000)
  expect(next.docs.text()).toBe('one')
  next.type('newer')
  await next.quit()
  const third = await run()
  expect(third.docs.text()).toBe('newer')
  expect(await third.docs.save()).toBe(true)
  await third.quit()
  back = []
  await third.docs.load(A)
  expect([third.docs.text(), back]).toEqual(['mine', [A]])
  expect(await third.docs.save()).toBe(false)  // older than what is there now: a question
  await third.docs.theirs()
  await third.quit()
  expect([third.docs.text(), h.disk.size]).toEqual(['newer', 0])
}, 10_000)
it('the message goes once it is no longer true, and Discard asks first', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  const next = await run()
  expect(over).toEqual([])
  next.docs.discard()
  expect([next.docs.state().conflict, next.docs.text(), over]).toEqual([{ path: A, sha: 'sha:one', discard: true }, 'mine', []])
  next.docs.keepEditing()
  expect([next.docs.text(), await next.docs.save(), over]).toEqual(['mine', true, [A]])
})
it('text nobody opened for 30 days goes, and opening it starts the 30 days again', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  try {
    const first = await run()
    first.type('mine')
    await first.quit()
    const later = (days: number) => vi.setSystemTime(Date.now() + days * 24 * 3600_000)
    later(29)
    const second = await run()
    expect(second.docs.text()).toBe('mine')
    await second.quit()
    later(29)
    await run('/q').then((other) => other.quit())  // another paper: this one isn't opened
    expect(h.disk.size).toBe(1)
    later(2)
    const last = await run()
    await last.quit()
    expect([last.docs.text(), h.disk.size]).toEqual(['one', 0])
  } finally { vi.useRealTimers() }
})
it('text a full storage did not take is tried again', async () => {
  const first = await run()
  h.full = true
  first.type('mine')
  await first.quit()
  h.full = false
  await first.quit()
  expect((await run()).docs.text()).toBe('mine')
})
it('text that was given up, and a deleted file, do not come back', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  const next = await run()
  await next.docs.theirs()
  expect(next.docs.text()).toBe('one')
  next.type('again')
  await next.quit()
  next.docs.deleted()
  await next.quit()
  expect(h.disk.size).toBe(0)
})
