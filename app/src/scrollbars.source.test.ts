// 2026-12-14: "I want all scrolls to hide and only shows when we hover over them" (as VS Code's)
import { expect, it } from 'vitest'

// vitest gives an empty string for a ?raw import of a stylesheet, so the file is read from disk; the name is in a
// variable because the app's tsconfig has no Node types
const NODE_FS = 'node:fs'
const fs: { readFileSync(path: URL, encoding: 'utf8'): string } = await import(/* @vite-ignore */ NODE_FS)
const css = fs.readFileSync(new URL('./index.css', import.meta.url), 'utf8')

it('every scrollbar is thin and hidden until the pointer is over what scrolls', () => {
  expect(css).toContain('  * { scrollbar-width: thin; scrollbar-color: transparent transparent; }')
  expect(css).toContain('  *:hover { scrollbar-color: color-mix(in srgb, var(--color-text) 30%, transparent) transparent; }')
  // in the base layer: a row that wants no scrollbar at all keeps its [scrollbar-width:none]
  const at = css.indexOf('* { scrollbar-width: thin;')
  expect(css.lastIndexOf('@layer base {', at)).toBeGreaterThan(-1)
})

it('hides the other scrollbars while a menu is open, in the Linux app only', () => {
  const rule = css.slice(css.indexOf('  :root[data-scrollbars-last]'), css.indexOf('scrollbar-width: none;'))
  expect(rule).toContain(':has(.menu-in:not(.stays), .on-top) *:not(.menu-in, .on-top, .menu-in *, .on-top *)')
  expect(rule).toContain(':has(.dialog-in:not(.stays)) *:not(.dialog-in, .menu-in, .on-top, .dialog-in *, .menu-in *, .on-top *)')
  expect(rule.match(/:root/g)).toHaveLength(rule.match(/:root\[data-scrollbars-last\]/g)!.length)
})

it('marks every menu and panel over the page, so that the rule above knows it is open', () => {
  const sources = import.meta.glob<string>('./components/**/*.tsx', { query: '?raw', import: 'default', eager: true })
  const menus = Object.entries(sources).filter(([path]) => !path.includes('.test.'))
    .flatMap(([path, text]) => [...text.matchAll(/<[a-z]+ [^<]*?role="(?:menu|dialog)"[^<]*?className=[{"`]+([^"`]*)/g)].map((m) => [path, m[1]]))
  expect(menus.length).toBeGreaterThan(5)
  expect(menus.filter(([, classes]) => !/menu-in|dialog-in|dialog-scrim|on-top|chat-in/.test(classes))).toEqual([])
})

it('keeps the scrollbars while only a notice or a card beside your work shows', () => {
  const sources = import.meta.glob<string>('./components/**/*.tsx', { query: '?raw', import: 'default', eager: true })
  for (const path of ['toast.tsx', 'latex/history/notes/SpotCard.tsx', 'latex/history/write/RunningCard.tsx', 'report/ReportDialog.tsx']) {
    expect(sources[`./components/${path}`], path).toMatch(/className="(menu|dialog)-in stays /)
  }
})
