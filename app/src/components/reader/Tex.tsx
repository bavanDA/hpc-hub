import katex from 'katex'

import { useCtx } from './context'
import { mathFor } from './latex/math'

const rendered = new Map<string, string | null>()  // null: KaTeX can't draw it

export function Tex({ tex, display = false }: { tex: string; display?: boolean }) {
  const { doc } = useCtx()
  const src = mathFor(tex, doc.labels)
  const key = `${display ? 'D' : 'I'}${src}`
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
