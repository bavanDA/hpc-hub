// Papers' files with text that isn't on the cluster yet: still there after you visit another page (in memory), and
// after the app was closed (a copy in the browser storage, next to Code's drafts).
import type { OpenedFile } from '../../types/code'
import { paperDrafts, setPaperDraft } from '../code/drafts'

export type Held = { path: string; text: string; saved: string; sha: string; eol: OpenedFile['eol']; readOnly: string
  sent: string[]  // texts whose save got no answer: one of them may be on the cluster
  at?: number }  // when it was typed, or last shown
/** As it is stored: older are texts of earlier runs that weren't shown yet. */
export type Stored = Held & { older?: Held[] }

const DAYS = 30  // text of a paper you never open again goes after that
const EVERY = 500  // ms between two copies to the storage while you type
const WAIT = 1500  // a storage that doesn't answer never keeps a paper, or the closing window, waiting

const all = new Map<string, Held>()
const changed = new Set<string>()
const back = new Map<string, Held[]>()  // from before the app was closed, and not shown yet: newest first
let timer: ReturnType<typeof setTimeout> | undefined
let found: Promise<unknown> | undefined
let waited: Promise<unknown> | undefined

const soon = (p: Promise<unknown>) => Promise.race([p, new Promise((ok) => setTimeout(ok, WAIT))])
const touch = (key: string) => {
  changed.add(key)
  timer ??= setTimeout(() => void keepNow(), EVERY)
}

/** Copies what you typed since the last copy: before the app closes. */
export async function keepNow(): Promise<void> {
  clearTimeout(timer)
  timer = undefined
  await soon((found ??= find()).then(() => {  // never over text in the storage that wasn't read yet
    const keys = [...changed]
    changed.clear()
    return Promise.all(keys.map(async (key) => {
      const [first, ...older] = [all.get(key) ?? [], back.get(key) ?? []].flat()
      if (await setPaperDraft(key, first && { ...first, older }) === false) changed.add(key)  // again with the next one
    }))
  }))
}

/** Text of an earlier run of the app, once. Its last save may have arrived without an answer, so it counts as sent. */
const find = async () => {
  const now = Date.now()
  for (const [key, { older = [], ...o }] of await paperDrafts()) {
    const list = [o, ...older], stay = list.filter((x) => now - (x.at ?? now) < DAYS * 24 * 3600_000)
    if (stay.length < list.length) touch(key)
    if (stay.length) back.set(key, stay.map((x) => ({ ...x, sent: [...x.sent.slice(-4), x.text] })))
  }
}

export const kept = {
  get: (key: string) => all.get(key),
  /** Every file with unsaved text, also from before. */
  paths: () => [...all, ...[...back].map(([key, [o]]) => [key, o!] as const)],
  set: (key: string, o: Held) => { o.at = Date.now(); all.set(key, o); touch(key) },
  delete: (key: string) => { if (all.delete(key)) touch(key) },
  /** Resolves once the text from before is here, or the storage takes too long: then that text waits in back. */
  ready: () => waited ??= soon(found ??= find()),
  /** The text from before, to show now, if the file has no newer text that isn't saved. */
  takeBack: (key: string): Held | undefined => {
    const [o, ...older] = back.get(key) ?? []
    if (!o || all.has(key)) return undefined
    kept.set(key, o)
    if (older.length) back.set(key, older)
    else back.delete(key)
    return o
  },
  /** The file was deleted: none of its texts is needed any more. */
  forget: (key: string) => { if (back.delete(key)) touch(key); kept.delete(key) },
  /** The file has a new path. */
  rename: (from: string, to: string, path: string) => {
    const older = back.get(from)
    kept.forget(from)
    if (!older) return
    back.set(to, [...older.map((o) => ({ ...o, path })), ...back.get(to) ?? []])
    touch(to)
  },
}
// a phone may end the app any time once it is out of sight
if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => { if (document.hidden) void keepNow() })
}
