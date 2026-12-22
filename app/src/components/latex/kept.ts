// Papers' files with text that isn't on the cluster yet: still there after you visit another page (in memory), and
// after the app was closed (a copy in the browser storage, next to Code's drafts).
import type { OpenedFile } from '../../types/code'
import { noteKept, sayOld } from '../code/draftNews'
import { paperDrafts, setPaperDraft } from '../code/drafts'
import { noted } from '../report/recent'

export type Held = { path: string; text: string; saved: string; sha: string; eol: OpenedFile['eol']; readOnly: string
  sent: string[]  // texts whose save got no answer: one of them may be on the cluster
  at?: number  // when it was typed, or last shown
  warned?: number  // when it was said to be old
  seen?: number }  // the last start of the app that found it
/** As it is stored: older are texts of earlier runs that weren't shown yet. */
export type Stored = Held & { older?: Held[] }

const DAY = 24 * 3600_000
const DAYS = 30  // text of a paper you don't open is old after that: it is said, and goes a week later
const WEEK = 7 * DAY
const EVERY = 500  // ms between two copies to the storage while you type
const WAIT = 1500  // a storage that doesn't answer never keeps a paper, or the closing window, waiting

const all = new Map<string, Held>()
const changed = new Set<string>()
const back = new Map<string, Held[]>()  // from before the app was closed, and not shown yet: newest first
let timer: ReturnType<typeof setTimeout> | undefined
let found: Promise<unknown> | undefined
let waited: Promise<unknown> | undefined

/** Whether p was done, and in time. */
const soon = (p: Promise<unknown>) => Promise.race([
  p.then(() => true, noted('Papers: unsaved text could not be read or kept', false)),
  new Promise<boolean>((ok) => setTimeout(() => ok(false), WAIT))])
const touch = (key: string) => {
  changed.add(key)
  timer ??= setTimeout(() => void keepNow(), EVERY)
}

const writing = new Set<Promise<unknown>>()
/** Copies what you typed since the last copy, and waits for copies still being written: before the app closes. */
export async function keepNow(): Promise<void> {
  clearTimeout(timer)
  timer = undefined
  if (changed.size) {
    const copy = read().then(async () => {  // never over text in the storage that wasn't read yet
      const keys = [...changed]
      changed.clear()
      await Promise.all(keys.map(async (key) => {
        const [first, ...older] = [all.get(key) ?? [], back.get(key) ?? []].flat()
        if (await setPaperDraft(key, first && { ...first, older }) === false) changed.add(key)  // again with the next one
      }))
    }).finally(() => writing.delete(copy))
    writing.add(copy)
  }
  if (writing.size && !await soon(Promise.all(writing)) && all.size) noteKept(false)
}

/** A text at a start of the app: undefined when it goes. Only text that was said to be old goes, a week or more after
 *  that. A clock that was changed, or an app not opened for long (that looks the same), starts the days again. */
function aged(x: Held, now: number): Held | undefined {
  const last = Math.max(x.at ?? now, x.warned ?? 0, x.seen ?? 0)
  if (last > now || now - last > DAYS * DAY) return { ...x, at: now, warned: undefined, seen: now }
  if (x.warned && now - x.warned >= WEEK) return undefined
  return { ...x, at: x.at ?? now, seen: now }
}

/** Text of an earlier run of the app, once. Its last save may have arrived without an answer, so it counts as sent. */
async function find() {
  const now = Date.now()
  for (const [key, { older = [], ...o }] of await paperDrafts()) {
    const stay = [o, ...older].flatMap((x) => aged(x, now) ?? [])
    if (stay.length) back.set(key, stay.map((x) => ({ ...x, sent: [...x.sent.slice(-4), x.text] })))
    touch(key)
  }
  setTimeout(() => {  // later: a paper that opens right now shows its text itself
    const old = [...back].flatMap(([key, list]) => list.filter((x) => !x.warned && now - x.at! >= DAYS * DAY)
      .map((x) => ({ key, x })))
    if (!old.length || !sayOld([...new Set(old.map(({ x }) => x.path.split('/').slice(-2).join('/')))])) return
    old.forEach(({ key, x }) => { x.warned = now; touch(key) })
  }, 5000)
}
/** Reads the storage once. When that fails it is tried again the next time, and nothing is written before it worked. */
const read = () => found ??= find().catch((e) => { found = undefined; throw e })

export const kept = {
  get: (key: string) => all.get(key),
  /** Every file with unsaved text, also from before. */
  paths: () => [...all, ...[...back].map(([key, [o]]) => [key, o!] as const)],
  set: (key: string, o: Held) => {
    Object.assign(o, { at: Date.now(), warned: undefined, seen: undefined })
    all.set(key, o)
    touch(key)
  },
  delete: (key: string) => { if (all.delete(key)) touch(key) },
  /** Resolves once the text from before is here, or the storage takes too long: then that text waits in back. */
  ready: () => waited ??= soon(read()),
  /** The text from before, to show now, if the file has no newer text that isn't saved. */
  takeBack: (key: string): Held | undefined => {
    const [o, ...older] = back.get(key) ?? []
    if (!o || all.has(key)) return undefined
    kept.set(key, o)
    if (older.length) {  // their days start again too
      back.set(key, older.map((x) => ({ ...x, at: Date.now(), warned: undefined, seen: undefined })))
    } else back.delete(key)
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
