// Saving keeps a file's line ends (types/code.ts: "eol from code.open keeps the line endings"). Sibling of H08 and
// VA-eol1: the Code page's Save and an agent change's Undo sent no eol, so code.save took its default, LF, and a
// CRLF file opened and saved from the app was rewritten with LF line ends.
import { describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({ saves: [] as Record<string, unknown>[] }))
vi.mock('../../rpc', () => ({
  on: () => () => {},
  call: vi.fn(async (m: string, a: Record<string, unknown>) => {
    if (m === 'code.open') {
      return { path: a.path, text: 'echo one\n', sha: 'sha-a', mtime: 1, size: 10, eol: 'crlf', writable: true,
        readonly_reason: '', lossy: false }
    }
    if (m === 'code.save') {
      h.saves.push(a)
      return { saved: true, sha: 'sha-b', mtime: 2 }
    }
    return {}
  }),
}))

describe('saving a CRLF file from the app', () => {
  it.fails('sends the line ends it was opened with, from Save and from Undo', async () => {
    const { openFile, saveFile, setText, getFile } = await import('./store')
    const { undoAgentChange } = await import('./watch')
    await openFile('wulver', '/home/jdoe/run.bat')
    const key = 'wulver:/home/jdoe/run.bat'
    expect(getFile(key)!.eol).toBe('crlf')
    setText(key, 'echo two\n')
    expect((await saveFile(key)).saved).toBe(true)
    expect(await undoAgentChange(key, 'echo one\n')).toBe(true)
    expect(h.saves.map((s) => s.eol)).toEqual(['crlf', 'crlf'])
  })
})
