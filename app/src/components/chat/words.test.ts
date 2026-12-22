// The chat's dictionary (Settings, Dictionary): which word a click is on, where its card goes, and that it is off
// until you turn it on (2026-11-30, owner's ask: "only when I enable the dictionary").
import { describe, expect, it } from 'vitest'

import { t } from '../../i18n'
import view from './ChatView.tsx?raw'
import setting from './dictionarySetting.ts?raw'
import prefs from '../app/Preferences.tsx?raw'
import { place, TAKEN, wordAt } from './words'

const at = (text: string, i: number) => wordAt(text, i)?.word ?? null

describe('the word a click lands on', () => {
  it('is the whole word, from any letter of it or just after it', () => {
    const t = 'The revised PDF builds to twelve pages'
    expect(at(t, 4)).toBe('revised')
    expect(at(t, 9)).toBe('revised')
    expect(at(t, 11)).toBe('revised')  // just after its last letter
    expect(wordAt(t, 6)).toEqual({ word: 'revised', start: 4, end: 11 })
  })
  it("keeps an apostrophe or a hyphen inside, and leaves quotes and dashes at its ends out", () => {
    expect(at("don't stop", 2)).toBe("don't")
    expect(at('a well-known method', 5)).toBe('well-known')
    expect(at("'acyclic' path", 3)).toBe('acyclic')
    expect(at('the end -- of it', 8)).toBe(null)
    expect(at('Let’s go', 1)).toBe('Let’s')
  })
  it('is nothing on a space, a number, a symbol, a single letter, a name with digits or another script', () => {
    expect(at('two  words', 4)).toBe(null)
    expect(at('ran 339 queries', 5)).toBe(null)
    expect(at('k = 80', 0)).toBe(null)
    expect(at('job k80 ran', 5)).toBe(null)
    expect(at('see run_2 now', 5)).toBe(null)
    expect(at('گزارش جدید', 2)).toBe(null)
    expect(at('x'.repeat(41), 3)).toBe(null)
  })
})

describe('what a click keeps doing instead', () => {
  it('links, paths, buttons, menus, text boxes and code are never looked up', () => {
    for (const t of ['a', 'button', 'input', 'textarea', 'code', 'pre', '[role="button"]', '[role="menuitem"]', '[data-no-dictionary]']) {
      expect(TAKEN).toContain(t)
    }
  })
})

describe('the card', () => {
  const box = { width: 800, height: 600 }
  it('goes under the word when there is room, over it near the bottom', () => {
    expect(place({ left: 100, top: 50, bottom: 70 }, box)).toMatchObject({ left: 100, top: 76, width: 340 })
    const low = place({ left: 100, top: 540, bottom: 560 }, box)
    expect(low.top).toBeUndefined()
    expect(low).toMatchObject({ bottom: 66 })
    expect(low.maxHeight).toBeLessThanOrEqual(380)
  })
  it('stays inside the chat on the right and in a narrow window', () => {
    expect(place({ left: 700, top: 50, bottom: 70 }, box).left).toBe(800 - 340 - 8)
    expect(place({ left: 10, top: 50, bottom: 70 }, { width: 300, height: 600 })).toMatchObject({ left: 8, width: 284 })
  })
})

describe('it is off until you turn it on', () => {
  it('starts off and follows Settings', () => {
    expect(setting).toContain('let enabled = false')
    expect(prefs).toContain('setDictionary(p.dictionary)')
    expect(prefs).toContain('save({ dictionary: on })')
  })
  it('a click looks a word up only while it is on, and the card shows only then', () => {
    expect(view).toContain('if (!dictionary || !content.current) return')
  })
  // 2026-11-30, owner: "maybe instead of one click, it should be double click"
  it('takes a double-click: a single click does nothing new', async () => {
    expect(view).toMatch(/onDoubleClick=\{\(e\) => \{[^\n]*\n\s*if \(!dictionary/)
    expect(view).not.toMatch(/onClick=\{\(e\) => \{\s*\n\s*if \(!dictionary/)
    expect(prefs).toContain("t('app.settings.lookUp'), t('app.settings.lookUpNote')")  // its words are in the text file
    expect(t('app.settings.lookUpNote')).toContain('Double-click a word in a chat')
    expect(view).toContain('{word && dictionary && area.current && <WordCard')
  })
})
