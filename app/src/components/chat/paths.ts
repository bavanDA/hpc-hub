// File paths in the agent's replies ("I put it in reports/out.html"): found while drawing (no call per path), and
// opened in Code on a click (openSpot.ts).

import { dropEnd } from '../../text'

export type Spot = { path: string; line?: number; col?: number }

const NAME = /^[\w.+@%-]+$/
const EXT = /^[A-Za-z0-9]*$/
// a name with no folder only in `code`, and only with an extension files have (so `os.path.join` stays code)
const KNOWN = new Set(('py ipynb js jsx ts tsx mjs json md txt html htm css sh bash zsh slurm yaml yml toml cfg ini '
  + 'conf cc cpp hpp cu f90 rmd jl rs java sql xml csv tsv tex bib out err pdf png jpg jpeg svg lock npy npz h5 pkl').split(' '))

/** text as a path, maybe with :line or :line:col (or #L12), or null. code: it was all of a `code` piece. */
export function spot(text: string, code = false): Spot | null {
  const m = /^(.+?)(?::(\d+)(?::(\d+))?|#L(\d+)(?:-L?\d+)?)?$/.exec(text.trim())
  if (!m) return null
  const path = dropEnd(m[1], /\./)
  const line = Number(m[2] ?? m[4]) || undefined, col = Number(m[3]) || undefined
  const parts = path.split('/')
  const abs = parts[0] === '' || parts[0] === '~'
  const rest = abs ? parts.slice(1) : parts
  if (!rest.length || !rest.every((p, i) => NAME.test(p) || (i === rest.length - 1 && p === '' && rest.length > 1))) return null
  const last = parts.filter(Boolean).at(-1) ?? ''
  if (abs) {
    // "/model" is a command, "/home/jdoe" a folder; "~/notes" is always a path
    if (parts[0] === '' && rest.filter(Boolean).length < 2) return null
  } else if (parts.length > 1) {
    const dot = last.lastIndexOf('.'), ext = last.slice(dot + 1)
    if (dot < 0 || !EXT.test(ext) || !/[A-Za-z]/.test(ext)) return null
    if (parts[0].includes('.') && !parts[0].startsWith('.')) return null  // example.com/a.html is an address
  } else if (!code || !KNOWN.has(last.split('.').slice(1).at(-1)?.toLowerCase() ?? '') || last.startsWith('.')) {
    return null
  }
  return { path, ...(line ? { line } : {}), ...(col ? { col } : {}) }
}

const FIND = /(^|[\s([{"'<,;])((?:~|\.{1,2})?\/?(?:[\w.+@%-]+\/)*[\w.+@%-]+\/?(?::\d+(?::\d+)?)?)/g

/** The paths in a run of plain text, by where they are. */
export function findPaths(text: string): { at: number; text: string; spot: Spot }[] {
  const out: { at: number; text: string; spot: Spot }[] = []
  for (const m of text.matchAll(FIND)) {
    const s = dropEnd(m[2], /\./)  // a sentence's full stop is not part of it
    const found = spot(s)
    if (found) out.push({ at: m.index! + m[1].length, text: s, spot: found })
  }
  return out
}

/** path made whole: relative ones from the chat's folder (home when it isn't known), with . and .. worked out. */
export function resolve(path: string, cwd: string): string {
  const full = path.startsWith('/') || path === '~' || path.startsWith('~/') ? path : `${cwd || '~'}/${path}`
  const out: string[] = []
  for (const p of full.split('/')) {
    if (p === '.' || (p === '' && out.length)) continue
    if (p === '..') { if (out.length > 1) out.pop(); continue }
    out.push(p)
  }
  return out.join('/') || '/'
}
