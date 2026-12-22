// Nothing is replaced without an answer: what is asked, and what each answer sends.
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Clip } from '../../types/files'
import { TakenDialog } from './TakenHost'
import { answered, askTaken, copyInto, extractHere, onQuestion, tooSoon, uploadInto, type Answers, type Question, type There } from './taken'

const rpc = vi.hoisted(() => ({ answers: {} as Record<string, unknown>, calls: [] as [string, Record<string, unknown>][] }))
vi.mock('../../rpc', () => ({ on: () => () => {}, call: vi.fn(async (method: string, params: Record<string, unknown>) => {
  rpc.calls.push([method, params])
  return rpc.answers[method]
}) }))
vi.mock('../ui/OnTop', () => ({ OnTop: ({ children }: { children: unknown }) => children }))

const file = (name: string): There => ({ name, folder: false })
const clip = (path: string, folder = false, cluster = 'yale'): Clip =>
  ({ cluster, clusterName: cluster, path, name: path.split('/').pop()!, folder })
const into = { cluster: 'wulver', dir: '/home/jdoe/data' }
const sent = (method: string) => rpc.calls.filter(([m]) => m === method).map(([, p]) => p)

/** Answers every question with this. */
const answer = (a: Answers | null) => { const asked: Question[] = []; onQuestion((q) => { if (q) { asked.push(q); queueMicrotask(() => q.done(a)) } }); return asked }

beforeEach(() => {
  rpc.calls = []
  rpc.answers = { 'files.taken': [], 'files.copy': { id: 'c1' }, 'files.upload': { id: 'u1' } }
})

describe('an upload', () => {
  it('asks nothing when no name is taken', async () => {
    const asked = answer(null)
    expect(await uploadInto(into, ['/tmp/a.txt', 'C:\\Users\\me\\b.txt'])).toBe('u1')
    expect(asked).toHaveLength(0)
    expect(sent('files.taken')).toEqual([{ cluster: 'wulver', folder: into.dir, names: ['a.txt', 'b.txt'] }])
  })
  it('sends the answers, and leaves out files that stay out', async () => {
    rpc.answers['files.taken'] = [file('a.txt'), file('b.txt'), { name: 'res', folder: true }]
    const answers = { 'a.txt': 'skip', 'b.txt': 'replace', res: 'skip' } as const
    answer({ answers, others: '' })
    await uploadInto(into, ['/t/a.txt', '/t/b.txt', '/t/res', '/t/new'])
    expect(sent('files.upload')).toEqual([{ cluster: 'wulver', remote_dir: into.dir, answers,
      local_paths: ['/t/b.txt', '/t/res', '/t/new'] }])  // the folder still gets the files it doesn't have
  })
  it('sends nothing when the question is closed or every file stays out', async () => {
    rpc.answers['files.taken'] = [file('a.txt')]
    answer(null)
    expect(await uploadInto(into, ['/t/a.txt'])).toBe(null)
    answer({ answers: { 'a.txt': 'skip' }, others: 'skip' })
    expect(await uploadInto(into, ['/t/a.txt'])).toBe('')
    expect(sent('files.upload')).toEqual([])
  })
})

describe('a paste', () => {
  const said = () => ({ started: vi.fn(), failed: vi.fn(), none: vi.fn() })
  it('asks once for all and sends each its answer', async () => {
    rpc.answers['files.taken'] = [file('a.txt'), file('b.txt')]
    const asked = answer({ answers: { 'a.txt': 'keep', 'b.txt': 'skip' }, others: '' })
    const to = said()
    expect(await copyInto(into, [clip('/x/a.txt'), clip('/x/b.txt'), clip('/x/c.txt')], { how: 'laptop' }, to)).toBe(true)
    expect(asked).toHaveLength(1)
    expect(sent('files.copy').map((p) => [p.src_path, p.exists, p.how])).toEqual([['/x/a.txt', 'keep', 'laptop'], ['/x/c.txt', '', 'laptop']])
    expect(to.started).toHaveBeenCalledTimes(2)
    expect(to.none).not.toHaveBeenCalled()
  })
  it('does not ask about a copy into its own folder', async () => {
    const asked = answer(null)
    expect(await copyInto({ ...into, dir: into.dir + '/' }, [clip(into.dir + '/a.txt', false, 'wulver')], {}, said())).toBe(true)
    expect(asked).toHaveLength(0)
    expect(rpc.calls.map(([m]) => m)).toEqual(['files.copy'])
  })
  it('copies nothing when the question is closed, and says so when all stay out', async () => {
    rpc.answers['files.taken'] = [file('a.txt')]
    answer(null)
    expect(await copyInto(into, [clip('/x/a.txt')], {}, said())).toBe(false)
    answer({ answers: { 'a.txt': 'skip' }, others: '' })
    const to = said()
    expect(await copyInto(into, [clip('/x/a.txt')], {}, to)).toBe(true)
    expect(to.none).toHaveBeenCalledWith('Nothing copied. What was there stays.')
    expect(sent('files.copy')).toEqual([])
  })
})

describe('unpacking', () => {
  it('asks about the files that are there, then sends the answers', async () => {
    rpc.answers['files.taken_inside'] = { names: ['r/a', 'r/b'], count: 2000 }
    const asked = answer({ answers: { 'r/a': 'replace', 'r/b': 'replace' }, others: 'replace' })
    expect(await extractHere('wulver', '/h/r.zip')).toBe(true)
    expect(asked[0].count).toBe(2000)
    expect(sent('files.extract')).toEqual([{ cluster: 'wulver', path: '/h/r.zip',
      answers: { 'r/a': 'replace', 'r/b': 'replace' }, others: 'replace' }])
    answer(null)
    expect(await extractHere('wulver', '/h/r.zip')).toBe(false)
    expect(sent('files.extract')).toHaveLength(1)
  })
})

describe('the question', () => {
  const q = (there: There[], count = there.length): Question => ({ there, count, done: () => {} })
  it('one answer for all counts for the names not listed too', () => {
    const three = q([file('a'), file('b'), file('c')], 5)
    expect(answered(three, { a: 'keep' }, 1, 'skip', true)).toEqual({ answers: { a: 'keep', b: 'skip', c: 'skip' }, others: 'skip' })
    expect(answered(three, {}, 0, 'keep', false)).toEqual({ answers: { a: 'keep' }, others: '' })
  })
  it('a double click answers one name, not the next one too', () => {
    expect([tooSoon(1000, 1150), tooSoon(1000, 1500), tooSoon(-Infinity, 5)]).toEqual([true, false, false])
  })
  it('waits its turn behind another one', async () => {
    const seen: string[] = []
    let now: Question | null = null
    onQuestion((x) => { now = x; if (x) seen.push(x.there[0].name) })
    const first = askTaken([file('a')])
    const second = askTaken([file('b')])
    expect(seen).toEqual(['a'])
    now!.done(null)
    now!.done({ answers: { b: 'keep' }, others: '' })
    expect(await first).toBe(null)
    expect(await second).toEqual({ answers: { b: 'keep' }, others: '' })
    expect(now).toBe(null)
  })
  it('names the file, offers every answer, wraps on a phone, and offers one for all only when there are more', () => {
    const html = renderToStaticMarkup(<TakenDialog q={q([file('a.txt'), file('b.txt')], 4)} />)
    for (const words of ['a.txt is already there', 'Cancel', 'Leave it out', 'Replace', 'Keep both', 'Do the same for 3 more']) {
      expect(html).toContain(words)
    }
    expect(html).toMatch(/max-w-full/)
    expect(html).toMatch(/flex flex-wrap justify-end/)
    const one = renderToStaticMarkup(<TakenDialog q={q([{ name: 'res', folder: true }])} />)
    expect(one).toContain('Add what is missing')
    expect(one).not.toContain('Do the same')
  })
})
