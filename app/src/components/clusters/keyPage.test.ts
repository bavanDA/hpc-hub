// The key page's window (review of PR #17): a failure to open it is said, never a silent switch to the browser
// (with HPC Hub's own VPN the browser can't reach the page either), and it keeps its cookies apart from the VPN
// sign-in window's: WebView2 refuses a second environment with other browser args on the same folder.
import { beforeEach, describe, expect, it, vi } from 'vitest'

import sso from '../../../src-tauri/src/sso.rs?raw'
import type { Cluster } from '../../types/clusters'

const invoke = vi.fn()
const call = vi.fn()
const openLink = vi.fn()
vi.mock('../app/platform', () => ({ inTauri: true, inWebDemo: false }))
vi.mock('../../rpc', () => ({ call: (...a: unknown[]) => call(...a) }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: (...a: unknown[]) => invoke(...a) }))
vi.mock('../app/openLink', () => ({ openLink: (...a: unknown[]) => openLink(...a) }))

const { openKeyPage } = await import('./useKeySignIn')
const c = { id: 'demo', name: 'Demo', key_page: 'https://keys.example.edu/' } as unknown as Cluster

describe('openKeyPage', () => {
  beforeEach(() => { invoke.mockReset(); call.mockReset(); openLink.mockReset() })

  it("says why the window didn't open, and doesn't open the browser instead", async () => {
    call.mockResolvedValue({ url: 'https://keys.example.edu/', proxy: 'http://127.0.0.1:41234' })
    invoke.mockRejectedValue('WebView2 could not start')
    const fail = vi.fn()
    await openKeyPage(c, fail)
    expect(invoke).toHaveBeenCalledWith('open_key_page',
      { url: 'https://keys.example.edu/', proxyUrl: 'http://127.0.0.1:41234', title: 'Demo' })
    expect(openLink).not.toHaveBeenCalled()
    expect(fail).toHaveBeenCalledWith("The key page couldn't open: WebView2 could not start")
  })

  it('says so when the backend fails too', async () => {
    call.mockRejectedValue(new Error('not connected'))
    const fail = vi.fn()
    await openKeyPage(c, fail)
    expect(openLink).not.toHaveBeenCalled()
    expect(fail).toHaveBeenCalledWith("The key page couldn't open: not connected")
  })

  it('opens the browser through openLink when no local proxy is needed (campus, or a VPN of your own)', async () => {
    call.mockResolvedValue({ url: 'https://keys.example.edu/', proxy: '' })
    const fail = vi.fn()
    await openKeyPage(c, fail)
    expect(openLink).toHaveBeenCalledWith('https://keys.example.edu/')
    expect(invoke).not.toHaveBeenCalled()
    expect(fail).not.toHaveBeenCalled()
  })
})

describe("the key page window's data folder", () => {
  it('is its own, not the sign-in window\'s', () => {
    const keyPage = sso.slice(sso.indexOf('pub async fn open_key_page'))
    const signIn = sso.slice(sso.indexOf('pub async fn sso_open'), sso.indexOf('pub fn sso_show'))
    expect(signIn).toContain('data_directory(dir.join("sign-in"))')
    expect(keyPage).not.toContain('dir.join("sign-in")')
    expect(keyPage).toContain('data_directory(dir.join("key-page"))')
  })
})
