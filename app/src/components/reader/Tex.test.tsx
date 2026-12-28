// A formula KaTeX can't draw shows its source; it never takes the page down.
import katex from 'katex'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'

import { Ctx, type ReaderContext } from './context'
import { Tex } from './Tex'

const none = {}
const draw = (tex: string, display = false, macros: Record<string, string> = none) =>
  renderToStaticMarkup(<Ctx.Provider value={{ doc: { labels: {}, macros }, pdf: null, body: 10, query: '' } as unknown as
    ReaderContext}><Tex tex={tex} display={display} /></Ctx.Provider>)

it('draws a formula', () => {
  expect(draw('x^2')).toContain('class="katex"')
})
it('draws a formula again when only a macro changed: written, changed, too deep, mended', () => {
  const inside = (body?: string) => draw('\\mine', false, body === undefined ? {} : { '\\mine': body })
  expect(inside()).toContain('#cc0000')  // no such macro yet
  expect(inside('x')).toMatch(/>x</)
  expect(inside('y')).toMatch(/>y</)
  expect(inside('{'.repeat(50_000) + 'z' + '}'.repeat(50_000))).toContain('katex-error')
  const mended = inside('z')
  expect(mended).toMatch(/>z</)
  expect(mended).not.toContain('katex-error')
  expect(inside()).toContain('#cc0000')
})
it('draws each formula once, also when the paper is read again with the same macros', () => {
  const drawn = vi.spyOn(katex, 'renderToString'), written = vi.spyOn(JSON, 'stringify')
  for (let read = 0; read < 3; read++) {
    const macros = { '\\R': '\\mathbb{R}' }
    for (let i = 0; i < 200; i++) draw(`\\R^{${i}}`, false, macros)
  }
  expect([drawn.mock.calls.length, written.mock.calls.length]).toEqual([200, 3])
  drawn.mockRestore()
  written.mockRestore()
})
it('shows the source of thousands of nested braces, open or closed, in a line or by itself, each time', () => {
  const n = 50_000
  for (const tex of ['{'.repeat(n), `${'{'.repeat(n)}<b>${'}'.repeat(n)}`]) {
    const source = `<span class="katex-error" style="color:#cc0000">${tex.replace('<b>', '&lt;b&gt;')}</span>`
    for (let i = 0; i < 2; i++) {
      expect(draw(tex) === source).toBe(true)
      expect(draw(tex, true) === `<div class="reader-tex">${source}</div>`).toBe(true)
    }
  }
})
