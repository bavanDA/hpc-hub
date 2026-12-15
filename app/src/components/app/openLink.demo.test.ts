// The website's demo (npm run build:demo) opens no link: its addresses are made up (a VS Code tunnel on a demo node,
// a sign-in page), and the page must not reach past itself. It says so in a toast instead.
import { afterEach, describe, expect, it, vi } from 'vitest'

const open = vi.fn()
vi.mock('./platform', () => ({ inTauri: false, inWebDemo: true }))
vi.mock('../../rpc', () => ({ call: vi.fn(async () => ({ profiles: [], default: '' })) }))
vi.stubGlobal('window', { open })

const { openLink, openSystem, setDemoLinkNote } = await import('./openLink')

describe('a link in the web demo', () => {
  afterEach(() => { open.mockReset(); setDemoLinkNote(null) })

  it('opens nothing and is said instead', async () => {
    const said = vi.fn()
    setDemoLinkNote(said)
    await openSystem('https://vscode.dev/tunnel/n0111/home/jdoe')
    await openLink('https://slurm.schedmd.com/sbatch.html')
    expect(open).not.toHaveBeenCalled()
    expect(said.mock.calls).toEqual([['https://vscode.dev/tunnel/n0111/home/jdoe'], ['https://slurm.schedmd.com/sbatch.html']])
  })

  it('opens nothing before the page can say it either', async () => {
    await openSystem('https://github.com/login/device')
    expect(open).not.toHaveBeenCalled()
  })
})
