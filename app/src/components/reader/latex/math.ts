import { replaceBraced } from '../../../text'
import type { Doc } from '../model'

/** Math as KaTeX takes it: \ref and \eqref become their numbers, labels go. */
export function mathFor(tex: string, labels: Doc['labels']): string {
  const refs = replaceBraced(tex, /\\(eqref|ref|cref|Cref|autoref)\s*\{([^}]*)\}/g, (_, how, key) => {
    const l = labels[key.trim()]
    const n = l ? l.num : '??'
    return `\\text{${how === 'eqref' ? `(${n})` : n}}`
  })
  return replaceBraced(refs, /\\label\s*\{[^}]*\}/g, '').replace(/\\intertext\s*\{/g, '\\text{')
}
