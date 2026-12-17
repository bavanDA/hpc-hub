import { beforeEach, describe, expect, it, vi } from 'vitest'

const h = vi.hoisted(() => ({
  image: null as Blob | null,
  text: '' as string | null,
  pastedImages: [] as Blob[],
}))

vi.mock('../../rpc', () => ({ call: vi.fn(async () => ({ select_to_copy: true, right_click_paste: false })) }))
vi.mock('../../theme', () => ({ isDark: () => false }))
vi.mock('../app/clipboard', () => ({
  copyText: vi.fn(async () => {}),
  readClipboard: vi.fn(async () => h.text),
  readImage: vi.fn(async () => h.image),
}))
vi.mock('./pasteImage', () => ({
  pasteImage: vi.fn(async (_tab: unknown, blob: Blob) => { h.pastedImages.push(blob) }),
}))

const { clipboardKeys } = await import('./xterm')

function makeTab(session = 'hpchub-agy-123-abcd1234') {
  let keyHandler: ((e: KeyboardEvent) => boolean) | null = null
  const pasted: string[] = []
  const inputs: string[] = []
  const term = {
    attachCustomKeyEventHandler: (fn: (e: KeyboardEvent) => boolean) => { keyHandler = fn },
    hasSelection: () => false,
    getSelection: () => '',
    onSelectionChange: () => {},
    paste: (s: string) => { pasted.push(s) },
    input: (s: string) => { inputs.push(s) },
    focus: () => {},
    options: {} as Record<string, unknown>,
    modes: { mouseTrackingMode: 'none' },
  }
  const el = { addEventListener: () => {} }
  const notify = vi.fn()
  // minimal globals for dragSelects
  const prevWin = globalThis.window
  const prevNav = globalThis.navigator
  Object.defineProperty(globalThis, 'window', { value: { addEventListener: () => {} }, configurable: true })
  Object.defineProperty(globalThis, 'navigator', { value: { userAgent: 'Windows' }, configurable: true })
  clipboardKeys({ term, el, session, cluster: 'yale', kind: 'tmux' } as never, notify)
  return {
    press: (init: Partial<KeyboardEvent>) => {
      let prevented = false
      const ret = keyHandler!({
        type: 'keydown', ctrlKey: false, shiftKey: false, altKey: false, metaKey: false, key: '',
        preventDefault: () => { prevented = true },
        ...init,
      } as KeyboardEvent)
      return { ret, prevented }
    },
    pasted,
    inputs,
    notify,
    restore: () => {
      Object.defineProperty(globalThis, 'window', { value: prevWin, configurable: true })
      Object.defineProperty(globalThis, 'navigator', { value: prevNav, configurable: true })
    },
  }
}

describe('terminal Ctrl+V paste', () => {
  beforeEach(() => { h.image = null; h.text = ''; h.pastedImages = [] })

  it('pastes clipboard text on Ctrl+V instead of sending raw \\x16 to the remote CLI', async () => {
    h.text = 'hello from clipboard'
    const t = makeTab()
    try {
      const { ret, prevented } = t.press({ ctrlKey: true, key: 'v' })
      expect(ret).toBe(false)
      expect(prevented).toBe(true)
      await new Promise((r) => setTimeout(r, 0))
      expect(t.pasted).toEqual(['hello from clipboard'])
      expect(t.inputs).toEqual([])
    } finally {
      t.restore()
    }
  })

  it('uploads clipboard image on Ctrl+V when an image is on the clipboard', async () => {
    h.image = new Blob(['png'], { type: 'image/png' })
    const t = makeTab()
    try {
      const { ret, prevented } = t.press({ ctrlKey: true, key: 'v' })
      expect(ret).toBe(false)
      expect(prevented).toBe(true)
      await new Promise((r) => setTimeout(r, 0))
      expect(h.pastedImages).toEqual([h.image])
      expect(t.pasted).toEqual([])
      expect(t.inputs).toEqual([])
    } finally {
      t.restore()
    }
  })

  it('still pastes on Ctrl+Shift+V', async () => {
    h.text = 'shift paste'
    const t = makeTab()
    try {
      const { ret, prevented } = t.press({ ctrlKey: true, shiftKey: true, key: 'V' })
      expect(ret).toBe(false)
      expect(prevented).toBe(true)
      await new Promise((r) => setTimeout(r, 0))
      expect(t.pasted).toEqual(['shift paste'])
    } finally {
      t.restore()
    }
  })
})
