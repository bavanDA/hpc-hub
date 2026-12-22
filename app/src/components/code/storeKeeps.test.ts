// The Code page never loses what you type while it reads the file again, and never saves over a version you didn't see.
import { beforeEach, describe, expect, it, vi } from 'vitest'

type Args = { path: string; paths: string[]; text: string; base_sha: string }
const h = vi.hoisted(() => ({ files: {} as Record<string, string>, hold: '', lost: false, waiting: [] as (() => void)[] }))
vi.mock('../../rpc', () => ({
  on: () => () => {},
  call: async (m: string, a: Args) => {
    const now = h.files[a.path]
    if (h.hold === m) await new Promise<void>((go) => { h.waiting.push(go) })
    if (m === 'code.stat') return a.paths.map((path) => ({ path, exists: true, sha: 'sha:' + h.files[path], mtime: 1, size: 1 }))
    if (m === 'code.open') {
      return { path: a.path, text: now, sha: 'sha:' + now, mtime: 1, size: 1, eol: 'lf', writable: true,
        readonly_reason: '', lossy: false }
    }
    if (a.base_sha !== 'sha:' + h.files[a.path]) {
      return { saved: false, conflict: true, sha: 'sha:' + h.files[a.path], mtime: 1 }
    }
    h.files[a.path] = a.text
    if (h.lost) throw new Error('Connection lost')
    return { saved: true, sha: 'sha:' + a.text, mtime: 1 }
  },
}))
import { closeFile, getFile, isDirty, openFile, reloadFile, saveFile, setText } from './store'
import { startWatch } from './watch'

const tick = () => new Promise((r) => setTimeout(r, 2))
const release = async () => { h.hold = ''; h.waiting.splice(0).forEach((go) => go()); await tick() }
const KEY = 'c:/w'

beforeEach(async () => {
  closeFile(KEY)
  Object.assign(h, { files: { '/w': 'one\n' }, hold: '', lost: false, waiting: [] })
  await openFile('c', '/w')
})

describe('typing while the file is read again', () => {
  it('stays when an agent or a colleague changed the file', async () => {
    const seen: (() => void)[] = []
    vi.stubGlobal('document', { visibilityState: 'visible',
      addEventListener: (_: string, fn: () => void) => seen.push(fn), removeEventListener: () => {} })
    vi.stubGlobal('window', { setInterval: () => 1, addEventListener: () => {}, removeEventListener: () => {} })
    const stop = startWatch()
    h.files['/w'] = 'by the agent\none\n'
    h.hold = 'code.open'
    seen[0]()
    await tick()
    setText(KEY, 'one\nTYPED\n')
    await release()
    stop()
    vi.unstubAllGlobals()
    const f = getFile(KEY)!
    expect([f.text, f.saved, isDirty(f)]).toEqual(['by the agent\none\nTYPED\n', 'by the agent\none\n', true])
    expect((await saveFile(KEY)).saved).toBe(true)
  })
  it('stays when you chose the version of the cluster, and only that', async () => {
    setText(KEY, 'one\ngiven up\n')
    h.files['/w'] = 'theirs\n'
    h.hold = 'code.open'
    const read = reloadFile(KEY)
    await tick()
    setText(KEY, 'one\ngiven up\nTYPED\n')
    await release()
    await read
    expect(getFile(KEY)!.text).toBe('theirs\nTYPED\n')
  })
  it('stays when it was saved before the read ended', async () => {
    h.hold = 'code.open'
    const read = reloadFile(KEY)
    await tick()
    setText(KEY, 'one\nTYPED\n')
    expect((await saveFile(KEY)).saved).toBe(true)
    await release()
    await read
    const f = getFile(KEY)!
    expect([f.text, f.sha, isDirty(f)]).toEqual(['one\nTYPED\n', 'sha:one\nTYPED\n', false])
  })
})

describe('the version a save goes over', () => {
  it('is no question when it is a save of yours whose answer was lost', async () => {
    setText(KEY, 'one 2\n')
    h.lost = true
    expect((await saveFile(KEY)).saved).toBe(false)
    h.lost = false
    setText(KEY, 'one 2 3\n')
    expect((await saveFile(KEY)).saved).toBe(true)
    expect(h.files['/w']).toBe('one 2 3\n')
  })
})
