import katex from 'katex'

import { useCtx } from './context'
import { mathFor } from './latex/math'

const rendered = new Map<string, string | null>()  // null: KaTeX can't draw it
const numbers = new WeakMap<object, number>()
let last = { text: '', number: 0 }
/** A number for a paper's macros, in each formula's key: other macros, another picture. Their text is written once for
 *  each time a paper is read, not for each formula; read again with the same macros, it keeps its pictures. */
function numberOf(macros: Record<string, string>): number {
  let n = numbers.get(macros)
  if (n === undefined) {
    const text = JSON.stringify(macros)
    if (text !== last.text) last = { text, number: last.number + 1 }
    numbers.set(macros, n = last.number)
  }
  return n
}

export function Tex({ tex, display = false }: { tex: string; display?: boolean }) {
  const { doc } = useCtx()
  const src = mathFor(tex, doc.labels)
  const key = `${numberOf(doc.macros)}${display ? 'D' : 'I'}${src}`
  let html = rendered.get(key)
  if (html === undefined) {
    try {
      html = katex.renderToString(src, { displayMode: display, throwOnError: false, strict: 'ignore', trust: false,
        macros: { ...doc.macros }, output: 'html' })
    } catch {  // quiet: thousands of nested braces, which throwOnError doesn't cover; its source shows instead
      html = null
    }
    rendered.set(key, html)
    if (rendered.size > 3000) rendered.delete(rendered.keys().next().value!)
  }
  if (html === null) {  // as KaTeX shows a formula it can't read
    const source = <span className="katex-error" style={{ color: '#cc0000' }}>{src}</span>
    return display ? <div className="reader-tex">{source}</div> : source
  }
  return display ? <div className="reader-tex" dangerouslySetInnerHTML={{ __html: html }} />
    : <span dangerouslySetInnerHTML={{ __html: html }} />
}
