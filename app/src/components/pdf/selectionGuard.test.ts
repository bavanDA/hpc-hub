// The owner's report (0.2.11-beta.109, Linux, Terminals page): selecting text threw "Argument 1 ('element') to
// Window.getComputedStyle must be an instance of Element" from pdf.js's selection listener, with no PDF text on screen.
import { describe, expect, it } from 'vitest'

import viewer from 'pdfjs-dist/web/pdf_viewer.mjs?raw'
import config from '../../../vite.config.ts?raw'
import { guardSelection, pdfSelectionGuard } from './selectionGuard'

const ID = '/app/node_modules/pdfjs-dist/web/pdf_viewer.mjs'

describe("pdf.js's selection listener", () => {
  it('returns first when no PDF text is on screen, before it asks for a style', () => {
    const out = guardSelection(viewer)
    const start = out.indexOf('document.addEventListener("selectionchange"')
    const guard = out.indexOf('if (this.#textLayers.size === 0) return;', start)
    const style = out.indexOf('getComputedStyle(this.#textLayers.values().next().value)', start)
    expect(start).toBeGreaterThan(0)
    expect(guard).toBeGreaterThan(start)
    expect(style).toBeGreaterThan(guard)
    // the check is the listener's first line: nothing before it can reach the empty list
    expect(out.slice(start, guard)).not.toMatch(/getSelection|getComputedStyle/)
  })

  it('changes nothing else in pdf.js', () => {
    const out = guardSelection(viewer)
    expect(out.replace(/\n {6}if \(this\.#textLayers\.size === 0\) return; \/\/ HPC Hub[^\n]*/, '')).toBe(viewer)
  })

  it('stops the build when pdf.js no longer has that listener, so an update is checked', () => {
    expect(() => guardSelection('export const nothing = 1')).toThrow(/pdf\.js changed/)
    const twice = 'document.addEventListener("selectionchange", () => {}); document.addEventListener("selectionchange", () => {})'
    expect(() => guardSelection(twice)).toThrow(/pdf\.js changed/)
  })

  it("is applied to pdf.js's viewer only, also when Vite adds a query or Windows slashes", () => {
    const step = pdfSelectionGuard()
    const run = (code: string, id: string) => step.transform(code, id)
    expect(run(viewer, ID)?.code).toContain('#textLayers.size === 0')
    expect(run(viewer, `${ID}?v=abc123`)?.code).toContain('#textLayers.size === 0')
    expect(run(viewer, 'C:\\app\\node_modules\\pdfjs-dist\\web\\pdf_viewer.mjs')?.code).toContain('#textLayers.size === 0')
    expect(run('x', `${ID}?raw`)).toBeNull()
    expect(run('x', '/app/node_modules/pdfjs-dist/build/pdf.mjs')).toBeNull()
    expect(run('x', '/app/src/components/pdf/engine.ts')).toBeNull()
  })

  it('is in the build', () => {
    expect(config).toMatch(/plugins: \[react\(\), tailwindcss\(\), pdfSelectionGuard\(\)[,\]]/)
  })
})
