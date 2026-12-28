// What you put in a chat's message box, its text and what goes with it, and your messages on their way. They lived in
// the chat view, so looking at the terminal or another page threw them away: the text came back alone and went without
// its pictures, and a message waiting its turn was gone from the chat (2026-12-22).
// The storage of this computer holds them, and every window of the app reads the same one: a tab moved to a window of
// its own, or back, brings along what is there now. So a change is made to what the storage has at that moment, never
// to what this window saw last. Only what can't be written down is this window's own: a picture's or file's upload,
// and the picture itself.
import { useState, useSyncExternalStore } from 'react'

import { DRAFT, loadDraft, saveDraft, type Sent } from './draft'
import type { Pending } from './pending'

export type Pic = { id: number; url?: string; path: string | null }  // url: the picture itself, when pasted in this window
export type HeldFile = { id: number; name: string; path: string | null; percent: number }
/** sent: your last message, while the agent's own box may still show it on its way in. */
export type Held = { text: string; pics: Pic[]; files: HeldFile[]; pending: Pending[]; sent: { current: Sent | null } }

type Place = { cluster: string; session: string }
const ATTACHED = 'hpchub-chat-attached:'
const PENDING = 'hpchub-chat-pending:'
const placeOf = (t: Place) => `${t.cluster}/${t.session}`

const all = new Map<string, Held>()
type Raw = { text: string; attached: string | null; pending: string | null }
const raws = new Map<string, Raw>()  // the storage as this window last read or left it: anything else is news
const watchers = new Set<() => void>()
let ids = Math.floor(Math.random() * 2 ** 40)  // from anywhere, so two windows never give the same one
/** A number for each thing pasted or sent, never used again. */
export const newId = () => ++ids

export const held = (t: Place): Held => all.get(placeOf(t)) ?? fresh(t)

/** What is held there now, with what another window changed since this one looked. */
function fresh(t: Place): Held {
  const at = placeOf(t)
  const h = all.get(at) ?? { text: '', pics: [], files: [], pending: [], sent: { current: null } }
  const was = raws.get(at) ?? { text: '', attached: null, pending: null }
  const now = read(t) ?? was
  const next = { ...h, ...(now.text !== was.text && { text: now.text }),
    ...(now.attached !== was.attached && attached(now.attached, h)), ...(now.pending !== was.pending && pending(now.pending, h)) }
  raws.set(at, now)
  const same = all.has(at) && now.text === was.text && now.attached === was.attached && now.pending === was.pending
  if (!same) all.set(at, next)
  return same ? h : next
}

function read(t: Place): Raw | null {
  try {
    return { text: loadDraft(t), attached: localStorage.getItem(ATTACHED + placeOf(t)), pending: localStorage.getItem(PENDING + placeOf(t)) }
  } catch { return null }  // quiet: no storage: this window's own is all there is
}

function parsed<T>(raw: string | null): Partial<T> {
  try { return (JSON.parse(raw ?? '{}') ?? {}) as Partial<T> } catch { return {} }  // quiet: not ours to read
}

/** The written pictures and files, as this window knows them, and its own still going up. */
function attached(raw: string | null, h: Held): Pick<Held, 'pics' | 'files'> {
  const was = parsed<{ pics: string[]; files: { name: string; path: string }[] }>(raw)
  return {
    pics: [...(was.pics ?? []).map((path) => h.pics.find((x) => x.path === path) ?? { id: newId(), path }), ...h.pics.filter((x) => !x.path)],
    files: [...(was.files ?? []).map((f) => h.files.find((x) => x.path === f.path) ?? { id: newId(), ...f, percent: 100 }),
      ...h.files.filter((x) => !x.path)],
  }
}

/** The written messages. The last one another window sent may show in the agent's box on its way in: here too it is no
 * text to bring back. */
function pending(raw: string | null, h: Held): Pick<Held, 'pending' | 'sent'> {
  const list = parsed<{ list: Pending[] }>(raw).list ?? []
  const last = list.at(-1)
  const news = last && !h.pending.some((x) => x.id === last.id) && last.at > (h.sent.current?.at ?? 0)
  return { pending: list, sent: news ? { current: { text: last.text, at: last.at, seen: false } } : h.sent }
}

function put(t: Place, h: Held) {
  const at = placeOf(t), was = all.get(at), raw = raws.get(at)
  all.set(at, h)
  if (h.text !== was?.text) saveDraft(t, h.text)
  if (h.pics !== was?.pics || h.files !== was?.files) {
    const pics = h.pics.flatMap((x) => x.path ? [x.path] : [])
    const files = h.files.flatMap((x) => x.path ? [{ name: x.name, path: x.path }] : [])
    write(ATTACHED + at, raw?.attached, pics.length || files.length ? JSON.stringify({ pics, files }) : null)
  }
  if (h.pending !== was?.pending) {
    write(PENDING + at, raw?.pending, h.pending.length ? JSON.stringify({ list: h.pending }) : null)
  }
  raws.set(at, read(t) ?? raw ?? { text: '', attached: null, pending: null })
  for (const fn of watchers) fn()
}

function write(key: string, was: string | null | undefined, now: string | null) {
  if (now === (was ?? null)) return  // an upload's percent: nothing to tell the other windows
  try {
    if (now) localStorage.setItem(key, now)
    else localStorage.removeItem(key)
  } catch { /* quiet: storage off or full: kept while the window is open */ }
}

type Kept = Omit<Held, 'sent'>
export function change<K extends keyof Kept>(t: Place, what: K, to: Held[K] | ((was: Held[K]) => Held[K])) {
  const h = fresh(t)
  const next = typeof to === 'function' ? to(h[what]) : to
  if (next !== h[what]) put(t, { ...h, [what]: next })
}

const place = (at: string): Place => ({ cluster: at.slice(0, at.indexOf('/')), session: at.slice(at.indexOf('/') + 1) })

/** What a paste came to, wherever it is kept by now (its chat may have been opened again under another name); null: it
 * failed, and goes. */
export function landed(id: number, to: Partial<Pic & HeldFile> | null) {
  const set = <T extends { id: number }>(list: T[]) => !list.some((x) => x.id === id) ? list
    : to ? list.map((x) => x.id === id ? { ...x, ...to } : x) : list.filter((x) => x.id !== id)
  for (const at of [...all.keys()]) {
    const h = fresh(place(at))
    const pics = set(h.pics), files = set(h.files)
    if (pics !== h.pics || files !== h.files) put(place(at), { ...h, pics, files })
  }
}

export function useHeld(t: Place): Held {
  useState(() => fresh(t))  // the view opens on what is there now, not on what this window saw when it last showed it
  return useSyncExternalStore(watch, () => held(t))
}

function watch(fn: () => void) {
  if (!watchers.size) window.addEventListener('storage', heard)
  watchers.add(fn)
  lookAgain()
  return () => {
    watchers.delete(fn)
    if (!watchers.size) window.removeEventListener('storage', heard)
  }
}

/** Another window changed something (the storage says so only to the others). */
function heard(e: StorageEvent) {
  if (e.key === null || [DRAFT, ATTACHED, PENDING].some((p) => e.key!.startsWith(p))) lookAgain()
}

/** The storage was changed beside this store: every chat held here takes it over. */
export function lookAgain() {
  for (const at of [...all.keys()]) fresh(place(at))
  for (const fn of watchers) fn()
}

const going = new Set<Promise<unknown>>()
/** An upload or a message on its way, with what follows on it: a window that closes waits for it (onTheWay). */
export function during<T>(p: Promise<T>): Promise<T> {
  going.add(p)
  const over = () => { going.delete(p) }
  p.then(over, over)
  return p
}
const WAIT_MS = 60_000
/** Once nothing of this window's is on its way: closed before, a picture would be gone, and so would the text of a
 * message that is refused. */
export async function onTheWay(ms = WAIT_MS) {
  const end = Date.now() + ms
  while (going.size && Date.now() < end) {
    await Promise.race([Promise.allSettled([...going]), new Promise((ok) => setTimeout(ok, end - Date.now()))])
  }
}

/** With the text (draft.ts moveDraft): the chat came back under a new session name. So does each message nobody knows the
 * fate of; one that was not sent went with the text. */
export function moveHeld(cluster: string, from: string, to: string) {
  const old = fresh({ cluster, session: from })
  if (!old.pics.length && !old.files.length && !old.pending.length) return
  const there = fresh({ cluster, session: to })
  const lost = old.pending.filter((p) => p.fate !== 'notSent').map((p): Pending => ({ ...p, fate: 'unsure' }))
  put({ cluster, session: to }, { ...there, pics: [...old.pics, ...there.pics], files: [...old.files, ...there.files],
    pending: [...lost, ...there.pending] })
  put({ cluster, session: from }, { ...old, pics: [], files: [], pending: [] })
}

/** With the drafts (Settings > Clear chat previews and drafts); your messages on their way stay in this window. */
export function clearHeld(from: Pick<Storage, 'length' | 'key' | 'removeItem'>) {
  const keys = Array.from({ length: from.length }, (_, i) => from.key(i))
    .filter((k) => k?.startsWith(ATTACHED) || k?.startsWith(PENDING))
  for (const k of keys) from.removeItem(k!)
  for (const [at, h] of all) {
    all.set(at, { ...h, text: '', pics: [], files: [], pending: h.pending.filter((p) => !p.fate || p.fate === 'checking') })
    raws.set(at, { text: '', attached: null, pending: null })
  }
  for (const fn of watchers) fn()
}
