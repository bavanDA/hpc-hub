// Papers' files with text that isn't on the cluster yet: still there after you visit another page (in memory), and
// after the app was closed (a copy in the browser storage, next to Code's drafts).
import type { OpenedFile } from '../../types/code'
import { paperDrafts, setPaperDraft } from '../code/drafts'

export type Held = { path: string; text: string; saved: string; sha: string; eol: OpenedFile['eol']; readOnly: string
  sent: string[] }  // texts whose save got no answer: one of them may be on the cluster

const EVERY = 500  // ms between two copies to the storage while you type
const WAIT = 1500  // a storage that doesn't answer never keeps a paper, or the closing window, waiting

const all = new Map<string, Held>()
const changed = new Set<string>()
const back = new Set<string>()  // from before the app was closed, and not shown yet
let timer: ReturnType<typeof setTimeout> | undefined
let found: Promise<unknown> | undefined

const soon = (p: Promise<unknown>) => Promise.race([p, new Promise((ok) => setTimeout(ok, WAIT))])
const touch = (key: string) => {
  changed.add(key)
  timer ??= setTimeout(() => void keepNow(), EVERY)
}

/** Copies what you typed since the last copy: before the app closes. */
export async function keepNow(): Promise<void> {
  clearTimeout(timer)
  timer = undefined
  const keys = [...changed]
  changed.clear()
  await soon(Promise.all(keys.map((key) => setPaperDraft(key, all.get(key)))))
}

/** Text of an earlier run of the app, once. Its last save may have arrived without an answer, so it counts as sent. */
const find = async () => {
  for (const [key, o] of await paperDrafts()) {
    if (all.has(key) || changed.has(key)) continue
    all.set(key, { ...o, sent: [...o.sent.slice(-4), o.text] })
    back.add(key)
  }
}

export const kept = {
  get: (key: string) => all.get(key),
  entries: () => [...all.entries()],
  set: (key: string, o: Held) => { all.set(key, o); touch(key) },
  delete: (key: string) => { back.delete(key); if (all.delete(key)) touch(key) },
  ready: () => soon(found ??= find()),
  /** Whether to say that this file's text is from before: true once. */
  isBack: (key: string) => back.delete(key),
}
// a phone may end the app any time once it is out of sight
if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => { if (document.hidden) void keepNow() })
}
