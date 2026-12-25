import { t, tn } from '../../i18n'
import { nextOf, upToLast } from '../../text'
import type { BuildDone, Issue } from '../../types/latex'
import { basename, rel } from './bits'

export function counts(issues: Issue[]) {
  return { errors: issues.filter((i) => i.level === 'error').length,
    warnings: issues.filter((i) => i.level !== 'error').length }
}

/** The toast after a build; null when it was stopped. */
export function buildMessage(d: BuildDone): string | null {
  const { errors, warnings } = counts(d.issues)
  if (d.ok) return warnings ? tn('latex.issues.compiledWarnings', warnings) : t('latex.issues.compiled')
  if (d.stopped) return null
  return errors ? tn('latex.issues.failedErrors', errors) : t('latex.issues.failed')
}

/** The issues to show in the open file: those naming it, or those naming no file when it is the main file. */
export const issuesIn = (issues: Issue[], path: string, main: string) =>
  issues.filter((i) => i.file ? basename(path) === i.file : path === main)

/**
 * The project file an issue is about, relative to the folder. The log names a file as given to \input
 * ("results.tex" or "sections/results.tex"), so the open file wins over others with the same name.
 */
export function issueFile(i: Issue, files: string[], folder: string, main: string, open: string | null) {
  const same = (path: string) => path === i.file || path.endsWith(`/${i.file}`) || basename(path) === i.file
  if (!i.file) return rel(folder, main)
  if (open && same(rel(folder, open))) return rel(folder, open)
  return files.find(same)
}

/** The keys of a .bib file's entries: @article{key, … */
export function bibKeys(bib: string): string[] {
  const out: string[] = []
  const entry = /@\w+\s*\{\s*/g, end = nextOf(bib, /[,\s]/), after = nextOf(bib, /\S/)
  for (let m = entry.exec(bib); m; m = entry.exec(bib)) {
    const from = entry.lastIndex, to = end(from), comma = to < 0 ? -1 : after(to)
    if (to > from && bib[comma] === ',') {
      out.push(bib.slice(from, to))
      entry.lastIndex = comma + 1
    } else entry.lastIndex = m.index + 1
  }
  return out
}
export const labels = (tex: string) => [...upToLast(tex, '}').matchAll(/\\label\{([^}]+)\}/g)].map((m) => m[1])
