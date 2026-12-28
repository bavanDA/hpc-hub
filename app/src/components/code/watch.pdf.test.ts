// The watch's look at a PDF tab, end to end: code.stat answers the same sha each time, so nothing reloads.
import { describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ sha: 'sha-a', calls: [] as string[] }))
vi.mock('../../rpc', () => ({
  on: () => () => {},
  call: vi.fn(async (m: string, a: { paths?: string[] }) => {
    h.calls.push(m)
    if (m === 'code.stat') return (a.paths ?? []).map((path) => ({ path, exists: true, sha: h.sha, mtime: 1, size: 9 }))
    return {}
  }),
}))

import { getFile, openFile } from './store'
import { startWatch } from './watch'

describe('the watch and a PDF tab', () => {
  it('reads the PDF again only when its sha changes', async () => {
    vi.useFakeTimers()
    const quiet = { addEventListener: () => {}, removeEventListener: () => {} }  // no page here: just timers
    vi.stubGlobal('window', { ...quiet, setInterval: (f: () => void, ms: number) => setInterval(f, ms) })
    vi.stubGlobal('document', { ...quiet, visibilityState: 'visible' })
    await openFile('wulver', '/home/jdoe/paper_draft.pdf')
    const key = 'wulver:/home/jdoe/paper_draft.pdf'
    const v = getFile(key)!.version
    const stop = startWatch()
    for (let i = 0; i < 4; i++) await vi.advanceTimersByTimeAsync(10_000)  // 40 s of looks
    expect(h.calls.filter((c) => c === 'code.stat').length).toBeGreaterThanOrEqual(3)
    expect(getFile(key)!.version).toBe(v)  // drawn once, not every 10 s
    h.sha = 'sha-b'
    await vi.advanceTimersByTimeAsync(10_000)
    expect(getFile(key)!.version).toBe(v + 1)
    expect(h.calls).not.toContain('code.open')
    stop()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })
})
