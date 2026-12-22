// A formula KaTeX can't draw shows its source; it never takes the page down.
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'

import { Ctx, type ReaderContext } from './context'
import { Tex } from './Tex'

const ctx = { doc: { labels: {}, macros: {} }, pdf: null, body: 10, query: '' } as unknown as ReaderContext
const draw = (tex: string, display = false) =>
  renderToStaticMarkup(<Ctx.Provider value={ctx}><Tex tex={tex} display={display} /></Ctx.Provider>)

it('draws a formula', () => {
  expect(draw('x^2')).toContain('class="katex"')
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
