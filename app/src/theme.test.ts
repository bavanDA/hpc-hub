// 2026-12-10, tried on Windows: a chat in a window of its own kept Frost while the main window turned Light. A window
// now follows the theme picked in another. The tests run without a browser: a window of a few lines stands in.
import { beforeAll, describe, expect, it } from 'vitest'

class StorageEvent extends Event {
  key: string | null
  newValue: string | null
  constructor(type: string, init: { key: string | null; newValue: string | null }) {
    super(type)
    this.key = init.key
    this.newValue = init.newValue
  }
}

beforeAll(() => {
  const win = Object.assign(new EventTarget(), { matchMedia: () => ({ matches: false, addEventListener: () => {},
    removeEventListener: () => {} }) })
  Object.assign(globalThis, { window: win, document: { documentElement: { dataset: {} as Record<string, string> } } })
})

const picked = (value: string | null, key = 'hpchub-appearance') =>
  window.dispatchEvent(new StorageEvent('storage', { key, newValue: value }))

describe('a window follows the theme picked in another window', () => {
  it('turns to what storage says, and stops when told', async () => {
    const { followAppearance, getAppearance } = await import('./theme')
    const stop = followAppearance()
    picked('light')
    expect(getAppearance()).toBe('light')
    expect(document.documentElement.dataset.theme).toBe('light')
    picked('frost')
    expect(getAppearance()).toBe('frost')
    expect(document.documentElement.dataset).toMatchObject({ theme: 'dark', tint: 'frost' })
    stop()
    picked('light')
    expect(getAppearance()).toBe('frost')
  })

  // PR 10 review: with two tab windows, each wrote what it heard, and they told each other old picks in turn
  it('never writes what it heard', async () => {
    const wrote: string[] = []
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: () => null,
      setItem: (_: string, v: string) => { wrote.push(v) } } })
    const { followAppearance, setAppearance } = await import('./theme')
    const stop = followAppearance()
    picked('frost')
    expect(wrote).toEqual([])
    setAppearance('dark')  // picked here: that is written
    expect(wrote).toEqual(['dark'])
    stop()
  })

  it('minds no other key, and no theme it does not know', async () => {
    const { followAppearance, getAppearance, setAppearance } = await import('./theme')
    setAppearance('dark')
    const stop = followAppearance()
    picked('light', 'something-else')
    expect(getAppearance()).toBe('dark')
    picked('neon')
    expect(getAppearance()).toBe('system')  // what setAppearance makes of a theme it does not know
    picked(null)
    expect(getAppearance()).toBe('system')
    stop()
  })
})
