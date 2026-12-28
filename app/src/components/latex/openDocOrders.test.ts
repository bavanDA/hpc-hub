// Orders of typing, saving, answers that come late or never, a co-author, renames and page changes, made from fixed
// seeds: no text anyone wrote may go missing, except what the person gave up.
import { expect, it, vi } from 'vitest'

import type { OpenedFile } from '../../types/code'

vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })  // platform.ts looks at window
type Args = { path: string; text: string; base_sha: string; eol: string }
type Call = { method: string; args: Args; served: boolean; result?: unknown; error?: Error
  done: (ok: boolean, value: unknown) => void }
const h = vi.hoisted(() => ({ files: {} as Record<string, string>, waiting: [] as unknown[], versions: [] as string[] }))
vi.mock('../../rpc', () => ({ on: () => () => {}, call: (method: string, args: Args) => new Promise((ok, no) => {
  h.waiting.push({ method, args, served: false, done: (good: boolean, v: unknown) => good ? ok(v) : no(v) })
}) }))
import { combine } from '../code/combine'
import { editorText } from '../code/lineEnds'
import { openDocs, type Docs } from './openDoc'

const SEEDS = [...Array(60).keys(), 124, 1427]
const STEPS = 60
const sha = (text: string | undefined) => text === undefined ? '' : `sha:${text}`
const settle = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); await new Promise((r) => setTimeout(r)) }

function opened(path: string): OpenedFile {
  const there = h.files[path]
  const n = there.split('\n').length - 1, crlf = n > 0 && there.split('\r\n').length - 1 === n
  return { path, text: crlf ? there.replace(/\r\n/g, '\n') : there, sha: sha(there), eol: crlf ? 'crlf' : 'lf',
    writable: true, readonly_reason: '', lossy: false, mtime: 1, size: 1 }
}

/** The cluster does what a call asks, once; its answer may come later, or never. */
function serve(c: Call) {
  if (c.served) return
  c.served = true
  const { path, text, eol, base_sha } = c.args, there = h.files[path]
  if (c.method === 'latex.read') {
    if (there === undefined) c.error = new Error('No such file')
    else c.result = opened(path)
    return
  }
  const data = eol === 'crlf' ? text.replace(/\n/g, '\r\n') : text
  if (sha(there) !== base_sha && there !== data) {
    c.result = { saved: false, conflict: true, sha: sha(there), mtime: 1 }
    return
  }
  h.files[path] = data
  h.versions.push(data)
  c.result = { saved: true, sha: sha(data), mtime: 1 }
}

async function run(seed: number) {
  let s = seed * 7919 + 13
  const rnd = (n: number) => { s = (Math.imul(s, 1103515245) + 12345) & 0x7fffffff; return (s >> 8) % n }
  const folder = `/p${seed}`, A = `${folder}/a.tex`, ENDS = ['\n', '\r\n']
  const text = (name: string) => {
    const e = rnd(3)
    return Array.from({ length: 4 }, (_, i) => `${name}${i}${e === 2 ? ENDS[rnd(2)] : ENDS[e]}`).join('') + (rnd(2) ? 'end' : '')
  }
  Object.assign(h, { waiting: [], versions: [], files: { [A]: text('a'), [`${folder}/b.tex`]: text('b') } })
  const waiting = h.waiting as Call[]
  const log: string[] = []
  const page = () => openDocs('w', folder, { save: () => {}, read: () => {} })
  let docs: Docs = page(), n = 0, view: { version: number; text: string } | null = null
  void docs.start(A)
  const typed = new Set<string>(), added = new Set<string>()  // what must still be somewhere
  const look = () => {  // the editor starts again only for a new version
    const doc = docs.state().doc
    if (!doc) view = null
    else if (view?.version !== doc.version) view = { version: doc.version, text: editorText(doc.text) }
  }
  const words = (what: string, by: 'T' | 'C') => what.match(new RegExp(`${by}\\d+\\.`, 'g')) ?? []
  const pick = () => waiting.length ? rnd(waiting.length) : -1
  const acts: Record<string, () => void> = {
    type: () => {
      if (!view || docs.state().conflict) return
      const at = rnd(view.text.length + 1)
      if (/[TC]\d*$/.test(view.text.slice(0, at))) return  // never inside a word that is looked for
      const word = `T${++n}.`
      view.text = view.text.slice(0, at) + word + (rnd(4) ? '' : '\n') + view.text.slice(at)
      docs.edit(view.text, view.version)
      typed.add(word)
    },
    save: () => { if (!docs.state().conflict) void docs.save() },
    serve: () => { const i = pick(); if (i >= 0) serve(waiting[i]) },
    answer: () => {
      const i = pick()
      if (i < 0) return
      const [c] = waiting.splice(i, 1)
      serve(c)
      c.done(!c.error, c.error ?? c.result)
    },
    lose: () => {
      const i = pick()
      if (i < 0) return
      const [c] = waiting.splice(i, 1)
      if (rnd(2)) serve(c)
      c.done(false, new Error('Not connected'))
    },
    switch: () => {
      const now = docs.state().doc?.path, all = Object.keys(h.files), to = all[rnd(all.length)]
      if (now && to !== now && !docs.state().conflict) void docs.saveAll().then((ok) => { if (ok) void docs.load(to) })
    },
    reload: () => { const doc = docs.state().doc; if (doc) void docs.load(doc.path) },
    coauthor: () => {
      const all = Object.keys(h.files), f = all[rnd(all.length)], word = `C${++n}.`
      h.files[f] += `${word}\n`
      added.add(word)
    },
    rename: () => {
      const doc = docs.state().doc
      if (!doc || docs.state().conflict || h.files[doc.path] === undefined) return
      const to = `${folder}/r${++n}.tex`
      h.files[to] = h.files[doc.path]
      delete h.files[doc.path]
      docs.renamed(to)
    },
    leave: () => {
      docs.stop()
      docs = page()
      view = null
      void docs.start(A)
    },
    keep: () => { if (docs.state().conflict) docs.keepEditing() },
    mine: () => {
      const c = docs.state().conflict
      if (!c) return
      if (sha(h.files[c.path]) === c.sha) words(h.files[c.path] ?? '', 'C').forEach((w) => added.delete(w))  // seen, and replaced
      void docs.mine()
    },
    theirs: () => {
      if (!docs.state().conflict) return
      const given = words(docs.text(), 'T')
      docs.keepEditing()
      void docs.theirs().then((why) => { if (!why) given.forEach((w) => { if (!docs.text().includes(w)) typed.delete(w) }) })
    },
    merge: () => {
      const c = docs.state().conflict
      if (!c || h.files[c.path] === undefined) return
      const r = opened(c.path)
      void docs.merged(combine(docs.from(), docs.text(), r.text), r)
    },
  }
  const often = ['type', 'type', 'type', 'save', 'serve', 'answer', 'answer', 'answer', 'coauthor', 'mine', 'merge',
    'theirs', ...Object.keys(acts)]
  const wrong: string[] = []
  const step = async (act: string) => {
    log.push(act)
    acts[act]()
    await settle()
    look()
    if (view && editorText(docs.text()) !== view.text) wrong.push(`the editor shows another text after ${log.length}`)
  }
  for (let k = 0; k < STEPS; k++) await step(often[rnd(often.length)])
  for (let k = 0; k < 80 && waiting.length; k++) await step('answer')
  const all = [...h.versions, ...Object.values(h.files), docs.text()].join('')
  const now = [...Object.values(h.files), docs.text()].join('')
  for (const w of typed) if (!all.includes(w)) wrong.push(`lost ${w}`)
  for (const w of added) if (!now.includes(w)) wrong.push(`lost ${w}`)
  docs.stop()
  return wrong.length ? `seed ${seed}: ${wrong.join(', ')} | ${log.join(' ')}` : ''
}

it('loses nothing in any order', async () => {
  const wrong: string[] = []
  for (const seed of SEEDS) {
    const bad = await run(seed)
    if (bad) wrong.push(bad)
  }
  expect(wrong).toEqual([])
}, 120_000)
