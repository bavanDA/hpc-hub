// The paper's editor never loses text: what is typed during a save, a read, a dropped connection or a page change.
import { beforeEach, describe, expect, it, vi } from 'vitest'

type Args = { path: string; text: string; base_sha: string; eol: string }
const h = vi.hoisted(() => ({
  files: {} as Record<string, string>, writes: [] as Record<string, unknown>[], hold: [] as (() => void)[], slow: false, down: false }))
vi.mock('../../rpc', () => ({
  on: () => () => {},
  call: vi.fn(async (m: string, a: Args) => {
    if (h.slow) await new Promise<void>((go) => { h.hold.push(go) })
    if (h.down) throw new Error('Not connected')
    const there = h.files[a.path]
    if (m === 'latex.read') {
      if (there === undefined) throw new Error('No such file')
      const old = there.startsWith('latin')
      return { path: a.path, text: there.replace(/\r\n/g, '\n'), sha: `sha:${there}`, mtime: 1, size: 1, lossy: old,
        eol: there.includes('\r\n') ? 'crlf' : 'lf', writable: !old, readonly_reason: old ? 'Not UTF-8' : '' }
    }
    h.writes.push(a)
    if ((there === undefined ? '' : `sha:${there}`) !== a.base_sha) {
      return { saved: false, conflict: true, sha: there === undefined ? '' : `sha:${there}`, mtime: 2 }
    }
    h.files[a.path] = a.eol === 'crlf' ? a.text.replace(/\n/g, '\r\n') : a.text
    return { saved: true, sha: `sha:${h.files[a.path]}`, mtime: 2 }
  }),
}))
import { openDocs, type Docs } from './openDoc'

const tick = () => new Promise((r) => setTimeout(r))
const A = '/p/a.tex', B = '/p/b.tex'
let said: string[] = []
let docs: Docs
const paper = () => openDocs('wulver', '/p', { save: (e) => said.push(e.message), read: (e) => said.push(e.message) })
const type = (text: string) => docs.edit(text, docs.state().doc!.version)
const go = async () => { h.slow = false; h.hold.splice(0).forEach((f) => f()); await tick() }

beforeEach(async () => {
  Object.assign(h, { files: { [A]: 'one', [B]: 'two' }, writes: [], hold: [], slow: false, down: false })
  said = []
  docs = paper()
  await docs.start(A)
  docs.deleted()  // nothing kept from the test before
  await docs.load(A)
})

describe('a paper’s open file', () => {
  it('keeps text typed during a save unsaved, and saves it next without a false question', async () => {
    type('one 2')
    h.slow = true
    const first = docs.save()
    await tick()
    type('one 2 3')
    const again = docs.save()  // Ctrl+S again, before the first answer
    h.hold.splice(0).forEach((f) => f())
    expect(await first).toBe(true)
    expect(h.files[A]).toBe('one 2')
    expect(docs.state().dirty).toBe(true)
    await tick()
    await go()
    expect(await again).toBe(true)
    expect([h.files[A], docs.state().dirty, docs.state().conflict]).toEqual(['one 2 3', false, null])
  })
  it('saves text typed during the save before it opens another file or closes', async () => {
    type('one 2')
    h.slow = true
    const all = docs.saveAll()
    await tick()
    type('one 2 3')
    await go()
    expect(await all).toBe(true)
    expect(h.files[A]).toBe('one 2 3')
  })
  it('saves text typed while the next file is read', async () => {
    h.slow = true
    const next = docs.load(B)
    await tick()
    type('one more')
    await go()
    await next
    expect(h.files[A]).toBe('one more')
    expect(docs.state().doc?.path).toBe(B)
  })
  it('keeps the text when the connection is lost', async () => {
    type('one 2')
    h.down = true
    expect(await docs.saveAll()).toBe(false)
    expect(docs.state().dirty).toBe(true)
    await docs.load(A)
    expect([docs.text(), docs.state().doc?.text, docs.state().dirty]).toEqual(['one 2', 'one 2', true])
    h.down = false
    expect(await docs.saveAll()).toBe(true)
    expect(h.files[A]).toBe('one 2')
    expect(said).toEqual(['Not connected'])
  })
  it('still has it after a visit to another page', async () => {
    await docs.load(B)
    type('two and more')
    docs = paper()
    await docs.start(A)
    expect([docs.state().doc?.path, docs.state().doc?.text, docs.state().dirty]).toEqual([B, 'two and more', true])
    await docs.save()
    expect(h.files[B]).toBe('two and more')
  })
  it('asks when the cluster has another version, and writes over only the one you saw', async () => {
    type('mine')
    h.files[A] = 'theirs'
    expect(await docs.saveAll()).toBe(false)
    expect(docs.state().conflict).toEqual({ path: A, sha: 'sha:theirs' })
    h.files[A] = 'theirs, newer'
    expect(await docs.mine()).toBe(false)
    expect(h.files[A]).toBe('theirs, newer')
    expect(await docs.mine()).toBe(true)
    expect([h.files[A], docs.state().dirty]).toEqual(['mine', false])
  })
  it('takes theirs only once it has it', async () => {
    type('mine')
    h.files[A] = 'theirs'
    await docs.save()
    h.down = true
    expect(await docs.theirs()).toBe('Not connected')
    expect([docs.text(), docs.state().dirty]).toEqual(['mine', true])
    h.down = false
    expect(await docs.theirs()).toBe('')
    expect([docs.text(), docs.state().dirty, docs.state().conflict]).toEqual(['theirs', false, null])
  })
  it('keeps the line ends of a Windows file', async () => {
    h.files[A] = 'a\r\nb\r\n'
    await docs.load(A)
    type('a\nB\n')
    await docs.save()
    expect(h.files[A]).toBe('a\r\nB\r\n')
  })
  it('never changes a file that is only there to read', async () => {
    h.files[B] = 'latin'
    await docs.load(B)
    expect(docs.state().doc?.readOnly).toBe('Not UTF-8')
    type('changed')
    expect(await docs.saveAll()).toBe(true)
    expect([h.files[B], h.writes]).toEqual(['latin', []])
  })
  it('shows what you typed after a rename, and saves it there', async () => {
    type('one 2')
    h.files['/p/c.tex'] = h.files[A]
    delete h.files[A]
    docs.renamed('/p/c.tex')
    expect([docs.state().doc?.text, docs.state().dirty]).toEqual(['one 2', true])
    await docs.save()
    expect(h.files).toEqual({ [B]: 'two', '/p/c.tex': 'one 2' })
  })
  it('lets no old editor change the next file', async () => {
    const old = docs.state().doc!.version
    await docs.load(B)
    docs.edit('text of a', old)
    expect([docs.text(), docs.state().dirty]).toEqual(['two', false])
  })
})
