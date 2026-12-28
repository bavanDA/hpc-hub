// The app is closed with unsaved text in a paper: the text is back in the next run, and saving it still asks when the
// file changed meanwhile.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import './kept'
import './openDoc'

// Both are imported above so their first load, seconds on a busy computer, is in no test's time. Each run of the app
// still gets the code anew, from memory.
vi.resetModules()

const h = vi.hoisted(() => ({ files: {} as Record<string, string>, disk: new Map<string, string>(), lost: false, wait: 0,
  full: false, broken: false, unseen: false, slow: 0, fails: 0, writing: 0, old: [] as string[][], kept: [] as boolean[],
  clusters: [{ id: 'w' }] }))
vi.mock('../clusters/store', () => ({ clusterSnapshot: () => ({ clusters: h.clusters }),
  clusterLabel: (id: string) => id.toUpperCase() }))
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
vi.mock('../code/draftNews', () => ({
  noteKept: (works: boolean) => { h.kept.push(works) },
  sayOld: (files: string[]) => { if (!h.unseen) h.old.push(files); return !h.unseen },  // [] takes it away
}))
vi.mock('../code/drafts', () => ({
  paperDrafts: async () => {
    if (h.broken) throw new Error('not read')
    const found = [...h.disk].map(([key, held]) => [key, JSON.parse(held)])
    if (h.wait) await new Promise((ok) => setTimeout(ok, h.wait))
    return found
  },
  setPaperDraft: async (key: string, held?: object, say = true) => {
    if (h.full) { if (say) h.kept.push(false); return false }
    h.writing++
    const fails = h.fails-- > 0
    if (h.slow) await new Promise((ok) => setTimeout(ok, h.slow))
    if (fails) return false
    if (held) h.disk.set(key, JSON.stringify(held))
    else h.disk.delete(key)
    return true
  },
}))

const A = '/p/a.tex', B = '/p/b.tex'
let back: string[] = [], over: string[] = []
const runs: (() => Promise<unknown>)[] = []  // closed after the test: no copy of theirs comes in the next one
afterEach(async () => { await Promise.all(runs.splice(0).map((quit) => quit())) })
const say = (path: string) => { back.push(path); return () => over.push(path) }
/** A new run of the app: nothing is left in memory. */
async function run(folder = '/p') {
  vi.resetModules()
  h.wait = 0
  const { openDocs } = await import('./openDoc')
  const { keepNow } = await import('./kept')
  runs.push(keepNow)
  const docs = openDocs('w', folder, { save: () => {}, read: () => {}, back: say })
  await docs.start(`${folder}/a.tex`)
  return { docs, quit: keepNow, type: (text: string) => docs.edit(text, docs.state().doc!.version) }
}

beforeEach(() => {
  Object.assign(h, { files: { [A]: 'one', [B]: 'two', '/q/a.tex': 'other' }, lost: false, full: false,
    broken: false, unseen: false, slow: 0, fails: 0, writing: 0, old: [], kept: [], clusters: [{ id: 'w' }] })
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
  runs.push(keepNow)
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
/** A run some days later in which another paper is open, for longer than it takes to say that text is old. */
async function elsewhere(days: number) {
  vi.setSystemTime(Date.now() + days * 24 * 3600_000)
  const other = await run('/q')
  await vi.advanceTimersByTimeAsync(6000)
  await other.quit()
  return [h.old.length, h.disk.size]  // how often it was said, and whether the text is there
}
describe('text nobody opens', () => {
  beforeEach(async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    const first = await run()
    first.type('mine')
    await first.quit()
  })
  afterEach(() => { vi.useRealTimers() })

  it('is said to be old after 30 days, once, and goes a week later', async () => {
    expect(await elsewhere(29)).toEqual([0, 1])
    expect(await elsewhere(2)).toEqual([1, 1])
    expect(h.old).toEqual([['p/a.tex']])
    expect(await elsewhere(6)).toEqual([1, 1])
    expect(await elsewhere(1)).toEqual([1, 1])  // a week: the paper can still be opened in this run
    expect(await elsewhere(0)).toEqual([1, 1])  // also when the app is started again right away
    expect(await elsewhere(1)).toEqual([1, 0])
  })
  it('is still there after some weeks away, for the paper you open then', async () => {
    await elsewhere(29)
    expect(await elsewhere(2)).toEqual([1, 1])
    expect(await elsewhere(20)).toEqual([1, 1])
    const next = await run()
    expect(next.docs.text()).toBe('mine')
    await next.quit()
    for (const days of [1, 27]) expect(await elsewhere(days)).toEqual([1, 1])
  })
  it('of every file stays when the paper is opened, and the message names the paper', async () => {
    const sub = '/p/sections/results.tex'
    h.files[sub] = 'three'
    const [[, one]] = [...h.disk]
    h.disk.set(`w:${sub}`, JSON.stringify({ ...JSON.parse(one), path: sub, text: 'results, mine', saved: 'three', sha: 'sha:three' }))
    await elsewhere(29)
    expect(await elsewhere(2)).toEqual([1, 2])
    expect(h.old).toEqual([['p/a.tex', 'p/sections/results.tex']])
    await (await run()).quit()  // shows one of the two
    for (const days of [8, 20]) expect(await elsewhere(days)).toEqual([1, 2])
    expect(await elsewhere(3)).toEqual([2, 2])
    const last = await run()
    await last.docs.load(sub)
    expect(last.docs.text()).toBe('results, mine')
  })
  it('is no longer named once its paper is open, and the message goes with the last one', async () => {
    const q = await run('/q')
    q.type('other, mine')
    await q.quit()
    await elsewhere(29).then(() => elsewhere(0))
    vi.setSystemTime(Date.now() + 2 * 24 * 3600_000)
    h.files['/r/a.tex'] = 'third'
    await run('/r')
    await vi.advanceTimersByTimeAsync(6000)
    const { openDocs } = await import('./openDoc')  // of the same run
    const open = (folder: string) => openDocs('w', folder, { save: () => {}, read: () => {}, back: say }).start(`${folder}/a.tex`)
    const said = h.old.at(-1)!
    expect(said).toEqual(['p/a.tex'])  // q was opened by elsewhere
    await open('/p')
    expect(h.old.at(-1)).toEqual([])
    const n = h.old.length
    await open('/q')
    expect(h.old.length).toBe(n)
  })
  /** The app runs with another paper open; then /p is opened on this cluster, long after the storage has answered. */
  async function laterOpened(cluster: string) {
    const q = await run('/q')
    await vi.advanceTimersByTimeAsync(6000)
    const { openDocs } = await import('./openDoc')  // of the same run
    await openDocs(cluster, '/p', { save: () => {}, read: () => {}, back: say }).start(A)
    await q.quit()
  }
  it('of its other files stays too when the storage had answered long before', async () => {
    const [[, one]] = [...h.disk]
    h.disk.set(`w:${B}`, JSON.stringify({ ...JSON.parse(one), path: B }))
    await elsewhere(29)
    expect(await elsewhere(2)).toEqual([1, 2])
    await laterOpened('w')
    for (const days of [8, 2, 2]) expect(await elsewhere(days)).toEqual([1, 2])
  })
  it('of the same paper on two clusters is named with its cluster, and only the one you open stays', async () => {
    const [[, one]] = [...h.disk]
    h.disk.set(`x:${A}`, one)  // x isn't in the list: not there yet, or removed since
    await elsewhere(29)
    vi.setSystemTime(Date.now() + 2 * 24 * 3600_000)
    await laterOpened('w')
    expect(h.old).toEqual([['p/a.tex on W', 'p/a.tex on X'], ['p/a.tex on X']])
    for (const days of [8, 2]) await elsewhere(days)
    expect([...h.disk.keys()]).toEqual([`w:${A}`])
  })
  it('names the cluster too when you have others', async () => {
    h.clusters = [{ id: 'w' }, { id: 'x' }]
    await elsewhere(29).then(() => elsewhere(2))
    expect(h.old).toEqual([['p/a.tex on W']])
  })
  it('stays when its paper is opened before the storage has answered', async () => {
    await elsewhere(29)
    expect(await elsewhere(2)).toEqual([1, 1])
    expect(await elsewhere(8)).toEqual([1, 1])
    vi.setSystemTime(Date.now() + 2 * 24 * 3600_000)
    vi.resetModules()
    h.wait = 3000
    const { openDocs } = await import('./openDoc')
    const { keepNow } = await import('./kept')
    runs.push(keepNow)
    const started = openDocs('w', '/p', { save: () => {}, read: () => {} }).start(A)
    await vi.advanceTimersByTimeAsync(9000)
    await started
    await keepNow()
    expect(h.disk.size).toBe(1)
  })
  it('stays when it is opened after that, and its days start again', async () => {
    await elsewhere(29)
    expect(await elsewhere(2)).toEqual([1, 1])
    const next = await run()
    expect(next.docs.text()).toBe('mine')
    await next.quit()
    expect(await elsewhere(8)).toEqual([1, 1])
    expect(await elsewhere(23)).toEqual([2, 1])
  })
  it('is not said to be old when nobody could see that, so it stays', async () => {
    h.unseen = true
    await elsewhere(29)
    expect(await elsewhere(2)).toEqual([0, 1])
    expect(await elsewhere(8)).toEqual([0, 1])
  })
  it('starts its days again when the clock jumps, or the app was closed for long', async () => {
    for (const days of [400, -400, 31]) expect(await elsewhere(days)).toEqual([0, 1])
    expect(await elsewhere(29)).toEqual([0, 1])
    expect(await elsewhere(1)).toEqual([1, 1])
    for (const days of [31, -31]) expect(await elsewhere(days)).toEqual([1, 1])  // also after it was said
    expect((await run()).docs.text()).toBe('mine')
  })
})
it('closing waits for a copy that is still being written', async () => {
  const first = await run()
  h.slow = 400
  first.type('mine')
  await vi.waitFor(() => expect(h.writing).toBe(1), 2000)  // the copy made while you type
  expect(await first.quit()).toBe(true)
  expect(h.disk.size).toBe(1)
})
it('text typed while closing waits is not kept before its own copy is, and closing waits for that one too', async () => {
  const first = await run()
  const { keepLast } = await import('./kept')
  const stored = () => JSON.parse(h.disk.get(`w:${A}`)!).text
  for (const [close, text, answer] of [[first.quit, 'mine', false], [keepLast, 'mine and more', true]] as const) {
    h.slow = 300
    h.writing = 0
    first.type('mine')
    const closing = close().then((kept) => [kept, stored()])
    await vi.waitFor(() => expect(h.writing).toBe(1), 2000)
    h.slow = 900
    first.type('mine and more')
    void first.quit()  // as the timer does, while closing still waits for the first copy
    expect(await closing).toEqual([answer, text])
    expect([await first.quit(), stored()]).toEqual([true, 'mine and more'])
  }
}, 10_000)
it('a copy that never ends is no question once newer text, or the same text again, is in the storage', async () => {
  const first = await run()
  h.slow = 60_000
  first.type('mine')
  expect([await first.quit(), h.kept]).toEqual([false, [false]])
  h.slow = 0
  expect([await first.quit(), JSON.parse(h.disk.get(`w:${A}`)!).text]).toEqual([true, 'mine'])  // nothing typed since
  h.slow = 60_000
  first.type('newer')
  expect(await first.quit()).toBe(false)
  h.slow = 0
  first.type('newest')
  expect([await first.quit(), JSON.parse(h.disk.get(`w:${A}`)!).text]).toEqual([true, 'newest'])
  expect(h.kept).toEqual([false, false])  // said for the two that weren't kept, and not again
}, 10_000)
it('a storage slower than closing waits is a question once: the copy that ends meanwhile counts', async () => {
  const first = await run()
  h.slow = 1800
  first.type('mine')
  expect(await first.quit()).toBe(false)
  expect([await first.quit(), JSON.parse(h.disk.get(`w:${A}`)!).text]).toEqual([true, 'mine'])
  first.type('newer')
  expect(await first.quit()).toBe(false)  // a copy of the text before does not
}, 10_000)
it('a copy of another file that never ends is no question about the one you typed in', async () => {
  const before = await run()
  before.type('from before')
  await before.quit()
  h.slow = 60_000
  const next = await run('/q')  // the text from before is copied with its days, and that never ends
  expect(await next.quit()).toBe(true)
  h.slow = 0
  next.type('mine')
  expect([await next.quit(), h.kept]).toEqual([true, []])
}, 10_000)
it('an older copy that fails late does not count for newer text that is kept', async () => {
  const first = await run()
  h.slow = 700
  h.fails = 1
  first.type('mine')
  await vi.waitFor(() => expect(h.writing).toBe(1), 2000)
  h.slow = 0
  first.type('newer')
  expect(await first.quit()).toBe(true)
  await new Promise((ok) => setTimeout(ok, 800))
  expect([await first.quit(), h.writing, JSON.parse(h.disk.get(`w:${A}`)!).text]).toEqual([true, 2, 'newer'])
}, 10_000)
it('a storage that never answers is said when you type', async () => {
  const next = await early(60_000)
  expect([h.kept, await next.quit()]).toEqual([[], true])  // nothing to lose
  next.type('mine')
  expect(await next.quit()).toBe(false)  // so closing asks first
  expect(h.kept).toEqual([false])
}, 10_000)
it('a storage that could not be read is said, keeps the text from before, and is read again', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  h.broken = true
  const next = await run()
  next.type('newer')
  await next.quit()
  expect([JSON.parse([...h.disk.values()][0]!).text, h.kept]).toEqual(['mine', [false]])
  h.broken = false
  await next.quit()
  const { text, older } = JSON.parse([...h.disk.values()][0]!)
  expect([text, older.map((o: { text: string }) => o.text)]).toEqual(['newer', ['mine']])
})
it('text a full storage did not take is tried again', async () => {
  const first = await run()
  h.full = true
  first.type('mine')
  expect([await first.quit(), h.kept]).toEqual([false, [false]])
  h.full = false
  expect(await first.quit()).toBe(true)
  expect((await run()).docs.text()).toBe('mine')
})
it('a full storage is no message when nothing was typed', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  h.full = true
  const next = await run('/q')
  expect([await next.quit(), h.kept, h.disk.size]).toEqual([true, [], 1])
})
it('a storage that hangs is no question either when nothing was typed', async () => {
  const first = await run()
  first.type('mine')
  await first.quit()
  h.slow = 60_000
  const next = await run('/q')  // the text from before is copied with its days
  expect([await next.quit(), h.writing, h.kept]).toEqual([true, 2, []])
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
