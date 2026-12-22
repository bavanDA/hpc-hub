// Saving keeps a file's line ends (types/code.ts: "eol from code.open keeps the line endings"). The
// Code page's Save and an agent change's Undo used to send no eol, so code.save took its default, LF, and a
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
  it('sends the line ends it was opened with, from Save and from Undo', async () => {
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

describe('a file with mixed line ends in the Code page', () => {
  it('keeps the ends of the lines you did not touch, also when text comes from a diff', async () => {
    const { openFile, saveFile, setText, replaceText, getFile, isDirty } = await import('./store')
    const { call } = await import('../../rpc')
    vi.mocked(call).mockResolvedValueOnce({ path: '/h/mix.txt', text: 'a\r\nb\nc\r\n', sha: 's', mtime: 1, size: 9,
      eol: 'lf', writable: true, readonly_reason: '', lossy: false })
    await openFile('wulver', '/h/mix.txt')
    const key = 'wulver:/h/mix.txt'
    setText(key, 'a\nb\nc\n')
    expect(isDirty(getFile(key)!)).toBe(false)
    setText(key, 'a\nb\nC\n')
    await saveFile(key)
    expect(h.saves.at(-1)!.text).toBe('a\r\nb\nC\r\n')
    replaceText(key, 'a\nb\nD\n')
    expect(getFile(key)!.text).toBe('a\r\nb\nD\r\n')
  })
  it('starts a second save from the version the first one made', async () => {
    const { openFile, saveFile, setText } = await import('./store')
    await openFile('wulver', '/h/b.sh')
    const key = 'wulver:/h/b.sh'
    setText(key, 'echo 2\n')
    const first = saveFile(key)
    setText(key, 'echo 3\n')
    await Promise.all([first, saveFile(key)])
    expect(h.saves.slice(-2).map((s) => [s.text, s.base_sha])).toEqual([['echo 2\n', 'sha-a'], ['echo 3\n', 'sha-b']])
  })
})
