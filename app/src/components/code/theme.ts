import { HighlightStyle, syntaxHighlighting } from '@codemirror/language'
import type { Extension } from '@codemirror/state'
import { EditorView } from '@codemirror/view'

import { RULES } from './colors'

export { ensureVars } from './colors'

const style = HighlightStyle.define(RULES)

export const highlight: Extension = syntaxHighlighting(style)

/** Sizes, surfaces and selection. dark only tells CodeMirror which built-in defaults to use. The font and size are
 * the ones picked in Settings (fonts.ts: --font-mono, --code-size), unless a size is given. */
export function editorTheme(dark: boolean, fontSize?: number): Extension {
  return EditorView.theme({
    '&': { height: '100%', fontSize: fontSize ? `${fontSize}px` : 'var(--code-size, 13px)', backgroundColor: 'var(--color-view)',
      color: 'var(--color-text)' },
    '.cm-scroller': { fontFamily: 'var(--font-mono, monospace)', lineHeight: '1.55' },
    '.cm-content': { caretColor: 'var(--color-text)', padding: '8px 0 40vh' },
    '.cm-gutters': { backgroundColor: 'var(--color-view)', color: 'var(--code-gutter)', border: 'none',
      paddingLeft: '6px' },
    '.cm-activeLineGutter': { backgroundColor: 'transparent', color: 'var(--color-text)' },
    '.cm-activeLine': { backgroundColor: 'var(--code-active-line)' },
    '&.cm-focused .cm-cursor': { borderLeftColor: 'var(--color-text)' },
    '&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground':
      { backgroundColor: 'var(--code-selection) !important' },
    '.cm-line': { padding: '0 16px 0 10px' },
    '&.cm-focused': { outline: 'none' },
    '.cm-searchMatch': { backgroundColor: 'var(--code-match)' },
    '.cm-searchMatch-selected': { backgroundColor: 'var(--code-match-current)' },
    '.cm-selectionMatch': { backgroundColor: 'var(--code-active-line)' },
    '.cm-matchingBracket, &.cm-focused .cm-matchingBracket': { backgroundColor: 'var(--code-selection)',
      outline: 'none' },
    // the shell mode calls these lines comments; the Slurm colors win over that
    '.cm-sbatch, .cm-sbatch span': { color: 'var(--code-meta) !important', fontWeight: '600',
      fontStyle: 'normal !important' },
    '.cm-sbatch-flag, .cm-sbatch-flag span': { color: 'var(--code-property) !important',
      fontStyle: 'normal !important' },
    '.cm-sbatch-value, .cm-sbatch-value span': { color: 'var(--code-string) !important',
      fontStyle: 'normal !important' },
    '.cm-tooltip': { backgroundColor: 'var(--color-raised, var(--color-view))', color: 'var(--color-text)',
      border: '1px solid var(--color-line)', borderRadius: '8px' },
    '.cm-tooltip-autocomplete > ul > li[aria-selected]': { backgroundColor: 'var(--color-accent)', color: '#fff' },
  }, { dark })
}
