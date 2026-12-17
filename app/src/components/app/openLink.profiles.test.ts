// Chrome's profiles are kept once found, never a miss: one failed or empty answer (the backend busy at start, Chrome
// rewriting its file) left links without the picker and Settings' "Default for links" greyed out on "System browser"
// until HPC Hub restarted (2026-12-16 owner: "it used to ask which browser, we can select, the default doesn't work").
import { beforeEach, describe, expect, it, vi } from 'vitest'

import authHelp from '../clusters/AuthenticatorHelp.tsx?raw'
import keyHelp from '../clusters/KeyHelpLink.tsx?raw'
import keySignIn from '../clusters/useKeySignIn.ts?raw'
import communityRows from '../community/CommunityRows.tsx?raw'
import globusTask from '../globus/TaskRow.tsx?raw'
import tabWindow from '../terminals/window/TabWindowPage.tsx?raw'

const call = vi.fn()
vi.mock('./platform', () => ({ inTauri: false, inWebDemo: false }))
vi.mock('../../rpc', () => ({ call: (...a: unknown[]) => call(...a) }))

const { chromeProfilesListed, followProfiles, forgetProfiles, getProfiles, openLink, setAsk } = await import('./openLink')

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

  it('drops its cached list when another window changes Settings (followProfiles)', async () => {
    const listeners = new Map<string, Set<(e: StorageEvent) => void>>()
    const stored: Record<string, string> = {}
    const origWin = globalThis.window
    const origLs = globalThis.localStorage
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: {
        addEventListener: (k: string, fn: (e: StorageEvent) => void) => {
          (listeners.get(k) ?? listeners.set(k, new Set()).get(k)!).add(fn)
        },
        removeEventListener: (k: string, fn: (e: StorageEvent) => void) => { listeners.get(k)?.delete(fn) },
      },
    })
    Object.defineProperty(globalThis, 'localStorage', {
      configurable: true,
      value: { setItem: (k: string, v: string) => { stored[k] = v } },
    })
    try {
      const WORK = { profiles: [{ folder: 'Profile 1', name: 'Work' }], default: 'Work' }
      call.mockResolvedValueOnce(UNI).mockResolvedValueOnce(WORK)
      const stop = followProfiles()
      expect(await getProfiles()).toEqual(UNI)
      // another window saves Settings -> forgetProfiles writes the key, and this window hears storage
      forgetProfiles()
      const key = Object.keys(stored)[0]
      expect(key).toBeTruthy()
      // simulate the cache still being populated in this window before the storage event arrives
      call.mockReset().mockResolvedValueOnce(UNI).mockResolvedValueOnce(WORK)
      expect(await getProfiles()).toEqual(UNI)
      expect(chromeProfilesListed()).toBe(true)
      listeners.get('storage')?.forEach((fn) => fn({ key } as StorageEvent))
      // the right-click menu's answer goes with the list: no "another profile" offered from a list now gone
      expect(chromeProfilesListed()).toBe(false)
      expect(await getProfiles()).toEqual(WORK)
      stop()
    } finally {
      Object.defineProperty(globalThis, 'window', { configurable: true, value: origWin })
      Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: origLs })
    }
  })

  it('web link callers use openLink (never bypassing the Chrome profile with openSystem)', () => {
    for (const [name, src] of [['useKeySignIn', keySignIn], ['KeyHelpLink', keyHelp], ['AuthenticatorHelp', authHelp],
      ['CommunityRows', communityRows], ['TaskRow', globusTask]] as const) {
      expect(src, name).toContain('openLink')
      expect(src, name).not.toContain('openSystem')
    }
    expect(tabWindow).toContain('followProfiles()')
  })
})
