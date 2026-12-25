// Papers' files with text that isn't on the cluster yet: still there after you visit another page (in memory), and
// after the app was closed (a copy in the browser storage, next to Code's drafts).
import { t } from '../../i18n'
import type { OpenedFile } from '../../types/code'
import { clusterLabel, clusterSnapshot } from '../clusters/store'
import { noteKept, sayOld } from '../code/draftNews'
import { paperDrafts, setPaperDraft } from '../code/drafts'
import { noted } from '../report/recent'
import { basename, under } from './bits'

export type Held = { path: string; text: string; saved: string; sha: string; eol: OpenedFile['eol']; readOnly: string
  sent: string[]  // texts whose save got no answer: one of them may be on the cluster
  paper?: string  // the paper's folder
  at?: number  // when it was typed, or its paper last opened
  warned?: number  // when it was said to be old
  due?: number  // the first start a week or more after that
  seen?: number }  // the last start of the app that found it
/** As it is stored: older are texts of earlier runs that weren't shown yet. */
export type Stored = Held & { older?: Held[] }

const DAY = 24 * 3600_000
const DAYS = 30  // text of a paper you don't open is old after that: it is said, and goes a week or more later
const WEEK = 7 * DAY
const EVERY = 500  // ms between two copies to the storage while you type
const WAIT = 1500  // a storage that doesn't answer never keeps a paper, or the closing window, waiting

const all = new Map<string, Held>()
const changed = new Set<string>()
const back = new Map<string, Held[]>()  // from before the app was closed, and not shown yet: newest first
const opened = new Set<string>()  // the papers opened in this run
const told = new Map<string, string>()  // the files the message about old text names
let timer: ReturnType<typeof setTimeout> | undefined
let found: Promise<unknown> | undefined
let waited: Promise<unknown> | undefined
let late = false  // the storage didn't answer the last copy in time

/** Whether p was done, and in time. */
const soon = (p: Promise<unknown>) => Promise.race([
  p.then(() => true, noted('Papers: unsaved text could not be read or kept', false)),
  new Promise<boolean>((ok) => setTimeout(() => ok(false), WAIT))])
const turn = new Map<string, number>()  // how often each file's text changed
const touch = (key: string) => {
  turn.set(key, (turn.get(key) ?? 0) + 1)
  changed.add(key)
  timer ??= setTimeout(() => void keepNow(), EVERY)
}

const writing = new Map<string, Promise<void>>()  // each file's newest copy
async function copy() {
  await read()  // never over text in the storage that wasn't read yet
  const keys = [...changed]
  changed.clear()
  for (const key of keys) {
    const [first, ...older] = [all.get(key) ?? [], back.get(key) ?? []].flat()
    // text you typed in this run is said when it can't be kept; the days of older text aren't worth a message
    const now = turn.get(key)
    const one: Promise<void> = setPaperDraft(key, first && { ...first, older }, all.has(key))
      .catch(noted('Papers: unsaved text could not be kept', false)).then((done) => {
        const same = done && turn.get(key) === now  // also an older copy, when the text is still the same
        if (!same && writing.get(key) !== one) return
        writing.delete(key)
        if (same) changed.delete(key)
        else changed.add(key)  // again with the next one
      })
    writing.set(key, one)
  }
  await Promise.all(writing.values())
}
/** Copies what you typed since the last copy, and waits for copies still being written: before the app closes. False
 *  when text you typed isn't in the storage. */
export async function keepNow(): Promise<boolean> {
  clearTimeout(timer)
  timer = undefined
  late = !!(changed.size || writing.size) && !await soon(copy())
  if (late) [...writing.keys()].forEach((key) => changed.add(key))  // it may never end: again with the next one
  // writing: typed while this waited, and its copy, begun by the timer, isn't there yet
  const lost = [...all.keys()].some((key) => changed.has(key) || writing.has(key))
  if (late && lost) noteKept(false)
  return !lost
}
/** keepNow for an app that closes, and once more for what you typed while it waited. */
export const keepLast = async () => await keepNow() || (!late && await keepNow())

/** Its days start again. */
const again = <T extends Held>(x: T): T =>
  Object.assign(x, { at: Date.now(), warned: undefined, due: undefined, seen: undefined })

/** A text at a start of the app: undefined when it goes. Only text that was said to be old goes, a week or more after
 *  that, and not at the first start after that week: you may have been away, and can still open the paper. A clock that
 *  was changed, or an app not opened for long (that looks the same), starts the days again. */
function aged(x: Held, now: number): Held | undefined {
  const last = Math.max(x.at ?? now, x.warned ?? 0, x.seen ?? 0)
  if (last > now || now - last > DAYS * DAY) return { ...again({ ...x }), seen: now }
  if (x.due && now - x.due >= DAY) return undefined
  if (x.warned && now - x.warned >= WEEK) return { ...x, due: x.due ?? now, seen: now }
  return { ...x, at: x.at ?? now, seen: now }
}

/** Text of an earlier run of the app, once. Its last save may have arrived without an answer, so it counts as sent. */
async function find() {
  const now = Date.now()
  for (const [key, { older = [], ...o }] of await paperDrafts()) {
    const open = [...opened].some((paper) => under(key, paper))  // before the storage had answered
    const stay = [o, ...older].flatMap((x) => open ? again(x) : aged(x, now) ?? [])
    if (stay.length) back.set(key, stay.map((x) => ({ ...x, sent: [...x.sent.slice(-4), x.text] })))
    touch(key)
  }
  setTimeout(() => {  // later: a paper that opens right now shows its text itself
    const old = [...back].flatMap(([key, list]) => list.filter((x) => !x.warned && now - x.at! >= DAYS * DAY)
      .map((x) => ({ key, x })))
    const on = new Set(old.map(clusterOf))
    const many = on.size > 1 || (clusterSnapshot().clusters?.length ?? 0) > 1  // then it says which one
    const names = old.map((o) => many ? t('latex.doc.oldOn', { file: named(o.x), cluster: clusterLabel(clusterOf(o)) })
      : named(o.x))
    if (!old.length || !sayOld([...new Set(names)])) return
    old.forEach(({ key, x }, i) => { x.warned = now; told.set(key, names[i]); touch(key) })
  }, 5000)
}
/** The cluster in a text's key: cluster:path. */
const clusterOf = ({ key, x }: { key: string; x: Held }) => key.slice(0, -x.path.length - 1)
/** The paper's name and the file in it: survey/sections/results.tex. */
const named = ({ path, paper }: Held) => paper && under(path, paper) ? basename(paper) + path.slice(paper.length) : path
/** The message about old text names only files whose text is still going to go. */
function untell() {
  const before = told.size
  for (const key of [...told.keys()]) if (!back.get(key)?.some((x) => x.warned)) told.delete(key)
  if (told.size < before) sayOld([...new Set(told.values())])
}
/** Reads the storage once. When that fails it is tried again the next time, and nothing is written before it worked. */
const read = () => found ??= find().catch((e) => { found = undefined; throw e })

export const kept = {
  get: (key: string) => all.get(key),
  /** Every file with unsaved text, also from before. */
  paths: () => [...all, ...[...back].map(([key, [o]]) => [key, o!] as const)],
  set: (key: string, o: Held) => {
    all.set(key, again(o))
    touch(key)
  },
  delete: (key: string) => { if (all.delete(key)) touch(key) },
  /** Resolves once the text from before is here, or the storage takes too long: then that text waits in back. */
  ready: () => waited ??= soon(read()),
  /** You open a paper: the days of all its files' texts start again. */
  opened: (cluster: string, folder: string) => {
    const paper = `${cluster}:${folder}`
    opened.add(paper)
    for (const [key, list] of [...back, ...[...all].map(([k, o]) => [k, [o]] as const)]) {
      if (!under(key, paper)) continue
      list.forEach((o) => { again(o).paper ??= folder })
      touch(key)
    }
    untell()
  },
  /** The text from before, to show now, if the file has no newer text that isn't saved. */
  takeBack: (key: string): Held | undefined => {
    const [o, ...older] = back.get(key) ?? []
    if (!o || all.has(key)) return undefined
    kept.set(key, o)
    if (older.length) back.set(key, older.map(again))
    else back.delete(key)
    untell()
    return o
  },
  /** The file was deleted: none of its texts is needed any more. */
  forget: (key: string) => {
    if (back.delete(key)) touch(key)
    kept.delete(key)
    untell()
  },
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
