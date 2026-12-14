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
