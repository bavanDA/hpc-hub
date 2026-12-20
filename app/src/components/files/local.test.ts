// "Open on this computer" opens documents only; a file that can start a program is shown in its folder, and
// the page says why instead of seeming to do nothing.
import { describe, expect, it, vi } from 'vitest'

vi.mock('../../rpc', () => ({ on: () => () => {}, call: vi.fn(async () => 'shown') }))
vi.mock('../app/platform', () => ({ inTauri: true }))

describe('opening a saved file here', () => {
  it('says why a file that can start a program was shown in its folder', async () => {
    const { openHere, openedWords } = await import('./local')
    const how = await openHere('/home/jdoe/Downloads/HPC Hub/wulver/run.bat')
    expect(openedWords(how, '/home/jdoe/Downloads/HPC Hub/wulver/run.bat')).toMatch(/run\.bat.*can run what is in it.*shown in its folder/)
    expect(openedWords('opened', '/x/notes.pdf')).toBe('')
    expect(openedWords(null, '/x/notes.pdf')).toBe('')  // an older backend answers nothing
  })
})

describe('opening a page a terminal named', () => {
  it('asks for the page to open in the browser, not as any saved file', async () => {
    const rpc = await import('../../rpc')
    const local = await import('./local') as Record<string, unknown>
    const openPage = local.openPage as (path: string) => Promise<unknown>
    await openPage('/home/jdoe/Downloads/HPC Hub/wulver/pages/out-1a2b3c/index.html')
    expect(rpc.call).toHaveBeenLastCalledWith('files.open_page',
      { path: '/home/jdoe/Downloads/HPC Hub/wulver/pages/out-1a2b3c/index.html' })
  })
})
