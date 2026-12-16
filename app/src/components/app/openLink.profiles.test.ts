// Chrome's profiles are kept once found, never a miss: one failed or empty answer (the backend busy at start, Chrome
// rewriting its file) left links without the picker and Settings' "Default for links" greyed out on "System browser"
// until HPC Hub restarted (2026-12-16 owner: "it used to ask which browser, we can select, the default doesn't work").
import { beforeEach, describe, expect, it, vi } from 'vitest'

const call = vi.fn()
vi.mock('./platform', () => ({ inTauri: false, inWebDemo: false }))
vi.mock('../../rpc', () => ({ call: (...a: unknown[]) => call(...a) }))

const { chromeProfilesListed, forgetProfiles, getProfiles, openLink, setAsk } = await import('./openLink')

const UNI = { profiles: [{ folder: 'Profile 2', name: 'Uni' }], default: 'Uni' }

describe("Chrome's profiles", () => {
  beforeEach(() => { call.mockReset(); forgetProfiles(); setAsk(null) })

  it('are asked again after a call that failed', async () => {
    call.mockRejectedValueOnce(new Error('busy')).mockResolvedValue(UNI)
    expect((await getProfiles()).profiles).toEqual([])
    expect(await getProfiles()).toEqual(UNI)
    expect(chromeProfilesListed()).toBe(true)
  })

  it('are asked again after none were found', async () => {
    call.mockResolvedValueOnce({ profiles: [], default: '' }).mockResolvedValue(UNI)
    expect((await getProfiles()).profiles).toEqual([])
    expect(await getProfiles()).toEqual(UNI)
  })

  it('are read once when found', async () => {
    call.mockResolvedValue(UNI)
    await getProfiles()
    await getProfiles()
    expect(call).toHaveBeenCalledTimes(1)
  })

  it('a link asks which one after an earlier miss, with the default picked', async () => {
    const ask = vi.fn()
    setAsk(ask)
    call.mockRejectedValueOnce(new Error('busy')).mockResolvedValue(UNI)
    await getProfiles()  // the chat's look at start, while the backend was busy
    await openLink('https://example.org/a')
    expect(ask).toHaveBeenCalledWith('https://example.org/a', UNI)
  })
})
