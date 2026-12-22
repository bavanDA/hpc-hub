// Before anything lands on a name that is taken: ask what to do with what is there. The backend refuses a taken name
// without an answer, so a page that forgets to ask replaces nothing.
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Clip } from '../../types/files'
import { basename, parent } from './format'

export type Answer = 'replace' | 'keep' | 'skip'
/** A name that is taken; folder: a folder is there. */
export type There = { name: string; folder: boolean }
/** others: for every name without its own answer ("" when each was answered by itself). */
export type Answers = { answers: Record<string, Answer>; others: Answer | '' }
/** count: how many there are when there holds only some of them. */
export type Question = { there: There[]; count: number; done: (a: Answers | null) => void }

const waiting: Question[] = []
let show: ((q: Question | null) => void) | null = null

/** TakenHost shows one question at a time. */
export function onQuestion(fn: (q: Question | null) => void) {
  show = fn
  fn(waiting[0] ?? null)
  return () => { if (show === fn) show = null }
}

/** What to do with these names; null: closed without an answer, so nothing is to be done. Asks nothing about none. */
export function askTaken(there: There[], count = there.length): Promise<Answers | null> {
  if (!there.length) return Promise.resolve({ answers: {}, others: '' })
  return new Promise((resolve) => {
    waiting.push({ there, count, done: (a) => { waiting.shift(); show?.(waiting[0] ?? null); resolve(a) } })
    if (waiting.length === 1) show?.(waiting[0])
  })
}

/** The answers so far and one more: for this name, or for it and all the rest. */
export function answered(q: Question, got: Record<string, Answer>, at: number, a: Answer, rest: boolean): Answers {
  const answers = { ...got }
  for (const x of rest ? q.there.slice(at) : [q.there[at]]) answers[x.name] = a
  return { answers, others: rest ? a : '' }
}

/** A second click of a double click, on a question that has just changed to the next name under the pointer. */
export const tooSoon = (changed: number, now: number) => now - changed < 400

type Into = { cluster: string; dir: string }

async function askFor({ cluster, dir }: Into, names: string[]) {
  const there = names.length ? await call<There[]>('files.taken', { cluster, folder: dir, names }) : []
  const got = await askTaken(there)
  if (!got) return null
  const folders = new Set(there.filter((x) => x.folder).map((x) => x.name))
  return { ...got, folders }
}

/** Upload paths of this computer into a folder, asking first. The transfer's id; '' when nothing was to upload (every
 *  file stays out), null when the question was closed. */
export async function uploadInto(into: Into, paths: string[]): Promise<string | null> {
  const got = await askFor(into, paths.map((p) => basename(p.replace(/\\/g, '/'))))
  if (!got) return null
  const go = paths.filter((p) => {
    const name = basename(p.replace(/\\/g, '/'))
    return got.answers[name] !== 'skip' || got.folders.has(name)  // a folder still gets the files it doesn't have
  })
  if (!go.length) return ''
  return (await call<{ id: string }>('files.upload', { cluster: into.cluster, local_paths: go, remote_dir: into.dir,
    answers: got.answers })).id
}

/** Copy clips into a folder, asking first. started: each copy as it starts; failed: one that couldn't. False when the
 *  question was closed. A copy into its own folder isn't asked about: it becomes "name (1)". */
export async function copyInto(into: Into, clips: Clip[], how: Record<string, unknown>,
  { started, failed, none }: { started: (id: string, c: Clip) => void; failed: (e: Error) => void; none: (text: string) => void },
): Promise<boolean> {
  const own = (c: Clip) => c.cluster === into.cluster && parent(c.path) === (into.dir.replace(/\/+$/, '') || '/')
  let got
  try {
    got = await askFor(into, clips.filter((c) => !own(c)).map((c) => c.name))
  } catch (e) { failed(e as Error); return true }
  if (!got) return false
  let n = 0
  for (const c of clips) {
    const exists = got.answers[c.name] ?? ''
    if (exists === 'skip' && !(c.folder && got.folders.has(c.name))) continue
    n++
    await call<{ id: string }>('files.copy', { src_cluster: c.cluster, src_path: c.path, dst_cluster: into.cluster,
      dst_dir: into.dir, folder: c.folder, exists, ...how }).then(({ id }) => started(id, c)).catch(failed)
  }
  if (!n) none(t('code.files.taken.skippedAll'))
  return true
}

/** Unpack an archive where it is, asking about the files that are there. False when the question was closed. */
export async function extractHere(cluster: string, path: string): Promise<boolean> {
  const inside = await call<{ names: string[]; count: number }>('files.taken_inside', { cluster, path })
  const got = await askTaken(inside.names.map((name) => ({ name, folder: false })), inside.count)
  if (!got) return false
  await call('files.extract', { cluster, path, ...got })
  return true
}
