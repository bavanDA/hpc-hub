// What you put in a chat's message box besides its text, and your messages on their way, kept for as long as the text
// is (draft.ts). They lived in the chat view, so looking at the terminal or another page threw them away: the text came
// back alone and went without its pictures, and a message waiting its turn was gone from the chat (2026-12-22).
// What is on the cluster already is written down as well, so a reload keeps it too.
import { useSyncExternalStore } from 'react'

import type { Sent } from './draft'
import type { Pending } from './pending'

export type Pic = { id: number; url?: string; path: string | null }  // url: the picture itself, when pasted in this window
export type HeldFile = { id: number; name: string; path: string | null; percent: number }
/** sent: your last message, while the agent's own box may still show it on its way in. */
export type Held = { pics: Pic[]; files: HeldFile[]; pending: Pending[]; sent: { current: Sent | null }
  back: string }  // a message that could not be sent, on its way back into the box

type Place = { cluster: string; session: string }
const PREFIX = 'hpchub-chat-attached:'
const placeOf = (t: Place) => `${t.cluster}/${t.session}`

const all = new Map<string, Held>()
const watchers = new Set<() => void>()
let ids = 0
/** A number for each thing pasted or sent, never used again in this window. */
export const newId = () => ++ids

export function held(t: Place): Held {
  const at = placeOf(t)
  let h = all.get(at)
  if (!h) { h = { pics: [], files: [], pending: [], sent: { current: null }, back: '', ...stored(at) }; all.set(at, h) }
  return h
}

function stored(at: string): Partial<Held> {
  try {
    const was = JSON.parse(localStorage.getItem(PREFIX + at) ?? '{}') as { pics?: string[]; files?: { name: string; path: string }[] }
    return { pics: (was.pics ?? []).map((path) => ({ id: newId(), path })),
      files: (was.files ?? []).map((f) => ({ id: newId(), name: f.name, path: f.path, percent: 100 })) }
  } catch { return {} }  // quiet: no storage, or not ours to read
}

function store(at: string, h: Held) {
  const pics = h.pics.flatMap((x) => x.path ? [x.path] : [])
  const files = h.files.flatMap((x) => x.path ? [{ name: x.name, path: x.path }] : [])
  try {
    if (pics.length || files.length) localStorage.setItem(PREFIX + at, JSON.stringify({ pics, files }))
    else localStorage.removeItem(PREFIX + at)
  } catch { /* quiet: storage off or full: kept while the window is open */ }
}

function put(at: string, h: Held) {
  all.set(at, h)
  store(at, h)
  for (const fn of watchers) fn()
}

type Lists = Pick<Held, 'pics' | 'files' | 'pending' | 'back'>
export function change<K extends keyof Lists>(t: Place, what: K, to: Held[K] | ((was: Held[K]) => Held[K])) {
  const h = held(t)
  const next = typeof to === 'function' ? to(h[what]) : to
  if (next !== h[what]) put(placeOf(t), { ...h, [what]: next })
}

/** What a paste came to, wherever it is kept by now (its chat may have been opened again under another name); null: it
 * failed, and goes. */
export function landed(id: number, to: Partial<Pic & HeldFile> | null) {
  const set = <T extends { id: number }>(list: T[]) => !list.some((x) => x.id === id) ? list
    : to ? list.map((x) => x.id === id ? { ...x, ...to } : x) : list.filter((x) => x.id !== id)
  for (const [at, h] of all) {
    const pics = set(h.pics), files = set(h.files)
    if (pics !== h.pics || files !== h.files) put(at, { ...h, pics, files })
  }
}

export function useHeld(t: Place): Held {
  return useSyncExternalStore(watch, () => held(t))
}
function watch(fn: () => void) {
  watchers.add(fn)
  return () => { watchers.delete(fn) }
}

/** With the text (draft.ts moveDraft): the chat came back under a new session name. */
export function moveHeld(cluster: string, from: string, to: string) {
  const old = held({ cluster, session: from })
  if (!old.pics.length && !old.files.length) return
  const there = held({ cluster, session: to })
  put(placeOf({ cluster, session: to }), { ...there, pics: [...old.pics, ...there.pics], files: [...old.files, ...there.files] })
  put(placeOf({ cluster, session: from }), { ...old, pics: [], files: [] })
}

/** With the drafts (Settings > Clear chat previews and drafts); your messages on their way stay. */
export function clearHeld(from: Pick<Storage, 'length' | 'key' | 'removeItem'>) {
  const keys = Array.from({ length: from.length }, (_, i) => from.key(i)).filter((k) => k?.startsWith(PREFIX))
  for (const k of keys) from.removeItem(k!)
  for (const [at, h] of all) if (h.pics.length || h.files.length) put(at, { ...h, pics: [], files: [] })
}
