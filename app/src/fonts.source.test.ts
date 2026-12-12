// The fonts picked in Settings reach everything, read from the source (fonts.ts: the window's text, the terminals,
// the code editors). 2026-12-12.
import { describe, expect, it } from 'vitest'

import app from './App.tsx?raw'
import diff from './components/code/Diff.tsx?raw'
import editor from './components/code/Editor.tsx?raw'
import codeTheme from './components/code/theme.ts?raw'
import look from './components/latex/editor/look.ts?raw'
import makeTab from './components/terminals/makeTab.ts?raw'
import tabStore from './components/terminals/tabStore.ts?raw'
import page from './components/terminals/window/TabWindowPage.tsx?raw'
import settings from './components/app/Preferences.tsx?raw'

// Vitest empties CSS imports (even ?raw), so the stylesheet is read from disk, by a name (textWrap.test.ts says why)
const NODE_FS = 'node:fs'
const fs: { readFileSync(path: URL, encoding: 'utf8'): string } = await import(/* @vite-ignore */ NODE_FS)
const css = fs.readFileSync(new URL('./index.css', import.meta.url), 'utf8')

describe('the text size', () => {
  it('scales every size of the type scale, its line height too', () => {
    for (const name of ['xs', 'sm', 'base', 'md', 'lg', 'xl', '2xl']) {
      expect(css).toMatch(new RegExp(`--text-${name}: calc\\(\\d+px \\* var\\(--text-scale, 1\\)\\);`))
      expect(css).toMatch(new RegExp(`--text-${name}--line-height: calc\\(\\d+px \\* var\\(--text-scale, 1\\)\\);`))
    }
  })
})

describe('the font of terminals and code', () => {
  it('is what a terminal starts with, and what open ones take', () => {
    expect(makeTab).toContain("    fontFamily: monoFamily(), fontSize: terminalSize(),")
    expect(tabStore).toContain("    t.term.options.fontFamily = monoFamily()")
    expect(tabStore).toContain("    t.term.options.fontSize = terminalSize()")
    expect(tabStore).toContain("    t.fit.fit()")
  })

  it('is what the code editors, the diff view and the LaTeX editor read', () => {
    expect(codeTheme).toContain("fontSize: fontSize ? `${fontSize}px` : 'var(--code-size, 13px)'")
    expect(codeTheme).toContain("'.cm-scroller': { fontFamily: 'var(--font-mono, monospace)', lineHeight: '1.55' },")
    expect(editor).toContain("  fontSize, line: startLine,")  // no size of its own: the one picked
    expect(diff).toContain("  '&': { fontSize: 'var(--code-size, 13px)',")
    expect(look).toContain("  '&': { height: '100%', fontSize: 'var(--code-size, 13px)',")
    expect(look).toContain("  '.cm-scroller': { fontFamily: 'var(--font-mono, monospace)', lineHeight: '1.55' },")
  })
})

describe('where the fonts come from', () => {
  it('the backend at start, in the main window and in a tab window, and Settings when picked', () => {
    expect(app).toContain("      setFonts(fontsOf(p))")
    expect(page).toContain("    call<Preferences>('preferences.get').then((p) => { setAppearance(p.appearance); setFonts(fontsOf(p)) })")
    expect(settings).toContain("      setFonts(fontsOf(p))")
  })
})
