// A full storage takes the text at first and says no only when the whole step ends: that has to be said, once.
import { expect, it, vi } from 'vitest'

vi.mock('../report/recent', () => ({ noted: () => () => {} }))
vi.mock('./store', () => ({ isDirty: () => false, openFiles: () => [], subscribe: () => () => {} }))
import { setNotKept, setPaperDraft } from './drafts'

let full = false
vi.stubGlobal('indexedDB', { open: () => {
  const req = { result: { transaction: () => {
    const step = { oncomplete: () => {}, onabort: () => {}, objectStore: () => ({ put: () => {
      setTimeout(() => full ? step.onabort() : step.oncomplete())
      return {}
    } }) }
    return step
  } }, onsuccess: () => {} }
  setTimeout(() => req.onsuccess())
  return req
} })

it('says once that text is not kept, and again after it worked', async () => {
  const said = vi.fn()
  setNotKept(said)
  const held = { path: '/p/a.tex', text: 'mine', saved: '', sha: '', eol: 'lf' as const, readOnly: '', sent: [] }
  const keep = async (isFull: boolean) => { full = isFull; return setPaperDraft('w:/p/a.tex', held) }
  expect([await keep(false), said.mock.calls.length]).toEqual([true, 0])
  expect([await keep(true), await keep(true), said.mock.calls.length]).toEqual([false, false, 1])
  expect([await keep(false), await keep(true), said.mock.calls.length]).toEqual([true, false, 2])
})
