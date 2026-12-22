// A full storage takes the text at first and says no only when the whole step ends: that has to be said, once.
import { beforeEach, expect, it, vi } from 'vitest'

vi.mock('../report/recent', () => ({ noted: () => () => {} }))
vi.mock('./store', () => ({ isDirty: () => false, openFiles: () => [], subscribe: () => () => {} }))
import { sayOld, setDraftNews } from './draftNews'
import { paperDrafts, setPaperDraft } from './drafts'

let full = false, broken = false
/** A request says yes at once; only the end of its step tells whether that was true. */
vi.stubGlobal('indexedDB', { open: () => {
  const ask = (result?: unknown) => {
    const req = { result, onsuccess: () => {}, onerror: () => {} }
    setTimeout(() => broken ? req.onerror() : req.onsuccess())
    return req
  }
  return ask({ transaction: () => {
    const step = { oncomplete: () => {}, onabort: () => {}, objectStore: () => ({
      put: () => { setTimeout(() => full ? step.onabort() : step.oncomplete(), 5); return ask() },
      delete: () => ask(), getAll: () => ask([]) }) }
    return step
  } })
} })

const over = vi.fn(), said = vi.fn(() => over)
const held = { path: '/p/a.tex', text: 'mine', saved: '', sha: '', eol: 'lf' as const, readOnly: '', sent: [] }
const keep = async (isFull: boolean) => { full = isFull; return setPaperDraft('w:/p/a.tex', held) }
const times = () => [said.mock.calls.length, over.mock.calls.length]
beforeEach(async () => {
  broken = false
  setDraftNews(said)
  await keep(false)
  vi.clearAllMocks()
})

it('says once that text is not kept, takes that away when it works, and says it again after that', async () => {
  expect([await keep(true), await keep(true), times()]).toEqual([false, false, [1, 0]])
  expect([await keep(false), times()]).toEqual([true, [1, 1]])
  expect([await keep(true), times()]).toEqual([false, [2, 1]])
})
it('text that is no longer needed takes the message away too', async () => {
  await keep(true)
  expect([await setPaperDraft('w:/p/a.tex'), times()]).toEqual([true, [1, 1]])
})
it('a storage that could not be read is not an empty one', async () => {
  expect(await paperDrafts()).toEqual([])
  broken = true
  await expect(paperDrafts()).rejects.toThrow('could not be read')
})
it('old text counts as said only when it was shown', () => {
  expect([sayOld(['p/a.tex']), said.mock.calls]).toEqual([true, [[{ kind: 'old', files: ['p/a.tex'] }]]])
  setDraftNews(null)
  expect(sayOld(['p/a.tex'])).toBe(false)
})
