// 2026-12-12: "the user must be able to change the fonts size of settings and tab text and also change the fonts in
// terminal or code". The tests run without a browser: a document of a few lines stands in.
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

const vars: Record<string, string> = {}
const stored: Record<string, string> = {}
beforeAll(() => {
  Object.assign(globalThis, {
    window: new EventTarget(),
    document: { documentElement: { dataset: {} as Record<string, string>, style: { setProperty: (k: string, v: string) => { vars[k] = v } } } },
  })
  Object.defineProperty(globalThis, 'localStorage', { configurable: true,
    value: { getItem: (k: string) => stored[k] ?? null, setItem: (k: string, v: string) => { stored[k] = v } } })
})

describe('the text size', () => {
  it('scales the type scale of the window, and is remembered for the next start', async () => {
    const { setFonts, getFonts } = await import('./fonts')
    expect(vars['--text-scale']).toBe('1')
    setFonts({ text_size: 'large' })
    expect(vars['--text-scale']).toBe('1.15')
    expect(document.documentElement.dataset.text).toBe('large')
    expect(JSON.parse(stored['hpchub-fonts'])).toMatchObject({ text_size: 'large' })
    setFonts({ text_size: 'normal' })
    expect(vars['--text-scale']).toBe('1')
    expect(document.documentElement.dataset.text).toBeUndefined()
    expect(getFonts().text_size).toBe('normal')
  })
})

describe('the font of terminals and code', () => {
  it('is the one chosen first, with HPC Hub\'s own after it', async () => {
    const { monoFamily, OWN_MONO, setFonts } = await import('./fonts')
    expect(monoFamily('')).toBe(OWN_MONO)
    expect(monoFamily('Fira Code')).toBe(`"Fira Code", ${OWN_MONO}`)
    setFonts({ mono_font: 'Fira Code', code_font_size: 15 })
    expect(vars['--font-mono']).toBe(`"Fira Code", ${OWN_MONO}`)
    expect(vars['--code-size']).toBe('15px')
  })

  it('tells the terminals', async () => {
    const { onFonts, setFonts, terminalSize } = await import('./fonts')
    let told = 0
    const stop = onFonts(() => { told++ })
    setFonts({ terminal_font_size: 18 })
    expect([told, terminalSize()]).toEqual([1, 18])
    stop()
    setFonts({ terminal_font_size: 14 })
    expect(told).toBe(1)
  })

  it('takes only what it can show: sizes whole and within range, a family name alone', async () => {
    const { clean } = await import('./fonts')
    expect(clean({})).toEqual({ text_size: 'normal', mono_font: '', terminal_font_size: 14, code_font_size: 13 })
    expect(clean({ text_size: 'huge' as never, terminal_font_size: 200, code_font_size: 12.4 }))
      .toEqual({ text_size: 'normal', mono_font: '', terminal_font_size: 14, code_font_size: 12 })
    expect(clean({ mono_font: ' "JetBrains Mono" ' }).mono_font).toBe('JetBrains Mono')
    expect(clean({ terminal_font_size: 'abc' as never }).terminal_font_size).toBe(14)
  })

  it('a font is on the computer when text in it is not the width of the fallback', async () => {
    const { differs } = await import('./fonts')
    const widths: Record<string, number> = { monospace: 100, serif: 90, 'sans-serif': 95,
      '"Fira Code", monospace': 104, '"Fira Code", serif': 104, '"Fira Code", sans-serif': 104,
      '"Nope", monospace': 100, '"Nope", serif': 90, '"Nope", sans-serif': 95 }
    const width = (font: string) => widths[font]
    expect(differs(width, 'Fira Code')).toBe(true)
    expect(differs(width, 'Nope')).toBe(false)
  })
})

describe('a tab window follows the fonts picked in the main window', () => {
  it('shows what storage says, writes nothing back, and stops when told', async () => {
    const { followFonts, getFonts } = await import('./fonts')
    const before = stored['hpchub-fonts']
    const stop = followFonts()
    const say = (value: string | null, key = 'hpchub-fonts') => window.dispatchEvent(new StorageEvent('storage', { key, newValue: value }))
    say(JSON.stringify({ text_size: 'larger', mono_font: 'Hack', terminal_font_size: 16, code_font_size: 11 }))
    expect(getFonts()).toEqual({ text_size: 'larger', mono_font: 'Hack', terminal_font_size: 16, code_font_size: 11 })
    expect(vars['--text-scale']).toBe('1.3')
    expect(stored['hpchub-fonts']).toBe(before)
    say('not json')
    say('{"text_size":"small"}', 'something-else')
    expect(getFonts().text_size).toBe('larger')
    stop()
    say(JSON.stringify({ text_size: 'small' }))
    expect(getFonts().text_size).toBe('larger')
  })
})
