// Links open in front of HPC Hub (owner, 2026-12-02: "the tab will be open in background"): through the window's
// open_url (src-tauri/src/links.rs), which gives the browser Wayland's focus token; the opener only as a fallback.
import { beforeEach, describe, expect, it, vi } from 'vitest'

const invoke = vi.fn()
const openUrl = vi.fn()
vi.mock('./platform', () => ({ inTauri: true, inWebDemo: false }))
vi.mock('../../rpc', () => ({ call: vi.fn() }))
vi.mock('@tauri-apps/api/core', () => ({ invoke: (...a: unknown[]) => invoke(...a) }))
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: (...a: unknown[]) => openUrl(...a) }))

const { openSystem } = await import('./openLink')

describe('openSystem', () => {
  beforeEach(() => { invoke.mockReset(); openUrl.mockReset() })

  it("asks the window to open it, so the browser comes to the front", async () => {
    invoke.mockResolvedValue(undefined)
    await openSystem('https://github.com/login/device')
    expect(invoke).toHaveBeenCalledWith('open_url', { url: 'https://github.com/login/device' })
    expect(openUrl).not.toHaveBeenCalled()
  })

  it('falls back to the opener when the window has no open_url (an older one)', async () => {
    invoke.mockRejectedValue(new Error('command open_url not found'))
    await openSystem('https://github.com/login/device')
    expect(openUrl).toHaveBeenCalledWith('https://github.com/login/device')
  })
})
