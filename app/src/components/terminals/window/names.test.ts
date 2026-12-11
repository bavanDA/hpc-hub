// 2026-12-10: the branch's first run on Windows showed a white main window. tabWindow.ts and TabWindow.tsx sat in
// this folder, and an import of the page found the logic module instead (Vite: "'.../window/TabWindow.ts' does not
// provide an export named 'TabWindow'"). On Linux they are different files, so nothing showed there.
import { readdirSync } from 'node:fs'

import { describe, expect, it } from 'vitest'

import main from '../../../main.tsx?raw'

describe('the files of a tab window', () => {
  it('have names apart on Windows and macOS too, where case does not tell files apart', () => {
    const names = readdirSync(__dirname).map((f) => f.replace(/\.[^.]+$/, '').toLowerCase())
    const seen = new Set<string>()
    for (const n of names) {
      expect(seen.has(n), `${n} is two files, apart only in case or extension`).toBe(false)
      seen.add(n)
    }
  })

  it('the page is imported by its own name', () => {
    expect(main).toContain("import { TabWindow } from './components/terminals/window/TabWindowPage'")
  })
})
