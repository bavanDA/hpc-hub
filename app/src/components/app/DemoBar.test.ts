// The website's demo says it is one on every screen, and nothing typed leaves the page (owner, 2026-12-15).
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import main from '../../main.tsx?raw'
import bar from './DemoBar.tsx?raw'

// Vitest empties CSS imports (even ?raw): read from disk, by a name (textWrap.test.ts)
const NODE_FS = 'node:fs'
const fs: { readFileSync(path: URL, encoding: 'utf8'): string } = await import(/* @vite-ignore */ NODE_FS)
const css = fs.readFileSync(new URL('../../index.css', import.meta.url), 'utf8')

describe('the demo bar', () => {
  it('says the data is made up and nothing typed is sent', () => {
    expect((en as { app: { demoBar: string } }).app.demoBar)
      .toBe('Demo with made-up data. Nothing you type is sent anywhere.')
    expect(bar).toContain("t('app.demoBar')")
  })

  it('shows in the website demo only, over every screen', () => {
    expect(main).toMatch(/\{inWebDemo && <DemoBar \/>\}/)
    expect(main).toMatch(/if \(inWebDemo\) document\.documentElement\.classList\.add\('web-demo'\)/)
    expect(bar).toMatch(/fixed inset-x-0 top-0/)
  })

  it('pushes the app down by its own height, so nothing hides under it', () => {
    expect(bar).toMatch(/\bh-7\b/)
    expect(css).toMatch(/\.web-demo #root \{ height: calc\(100% - 1\.75rem\); margin-top: 1\.75rem; \}/)
  })
})
