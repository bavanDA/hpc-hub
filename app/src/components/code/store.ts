import { useSyncExternalStore } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { OpenedFile, SaveResult } from '../../types/code'
import { arrived, combine } from './combine'
import { keepEnds } from './lineEnds'
import { movedPath } from './movedPath'

const MAX_OPEN = 10

export type Cursor = { line: number; col: number }  // 1-based line, 0-based column

export type OpenFile = {
  key: string             // "<cluster>:<path>"
  cluster: string
  path: string
  name: string            // the last part of the path
  text: string            // what the editor shows now
  saved: string           // the text as it was opened or last saved; text !== saved means unsaved edits
  sha: string             // of the bytes on the cluster that `saved` came from
  mtime: number
  size: number
  eol: OpenedFile['eol']
  writable: boolean
  readonlyReason: string  // '' when it can be edited
  lossy: boolean
  editing: boolean        // view mode until you tap Edit, so scrolling never opens the keyboard
  cursor: Cursor
  loading: boolean
  error: string
  version: number         // goes up when the text changes from outside the editor (reload, accepted proposal)
  sent?: string[]         // texts whose save got no answer: one of them may be on the cluster
  viewer?: 'pdf'          // shown in a viewer in the tab, not the editor (2026-12-01: "show it in here")
}

type SaveOutcome =
  | { saved: true }
  | { saved: false; conflict: true; sha: string; mtime: number }
  | { saved: false; conflict: false; error: string }

type State = { files: OpenFile[]; current: string | null }

/** The open files, outside React so they stay open on other pages; the phone and the desktop share them. */
let state: State = { files: [], current: null }
const subscribers = new Set<() => void>()

function changed(next: Partial<State>) {
  state = { ...state, ...next }
  subscribers.forEach((fn) => fn())
}

function patch(key: string, change: Partial<OpenFile>) {
  changed({ files: state.files.map((f) => (f.key === key ? { ...f, ...change } : f)) })
}

export const fileKey = (cluster: string, path: string) => `${cluster}:${path}`
export const isDirty = (f: OpenFile) => f.text !== f.saved
export const getFile = (key: string) => state.files.find((f) => f.key === key)
export const openFiles = () => state.files

export function useCode(): State {
  return useSyncExternalStore((fn) => { subscribers.add(fn); return () => subscribers.delete(fn) }, () => state)
}

/** Open files that moved on the cluster follow, so their tabs keep working (2026-12-08 owner: a PDF moved by
 * dragging it in the tree showed "is gone" in its tab). */
export function movedFiles(cluster: string, from: string, to: string) {
  const key = (f: OpenFile) => fileKey(f.cluster, f.path)
  let current = state.current
  const files = state.files.map((f) => {
    const now = f.cluster === cluster ? movedPath(f.path, from, to) : null
    if (now === null) return f
    const next = { ...f, path: now, name: now.slice(now.lastIndexOf('/') + 1) }
    const k = key(next)
    if (state.current === f.key) current = k
    return { ...next, key: k }
  })
  changed({ files, current })
}

/** Calls fn whenever the open files change; for drafts.ts and watch.ts. */
export function subscribe(fn: () => void): () => void {
  subscribers.add(fn)
  return () => { subscribers.delete(fn) }
}

function fromOpened(cluster: string, o: OpenedFile, editing: boolean, cursor: Cursor): Omit<OpenFile, 'version'> {
  const path = o.path
  return {
    key: fileKey(cluster, path), cluster, path, name: path.split('/').pop() || path, text: o.text, saved: o.text,
    sha: o.sha, mtime: o.mtime, size: o.size, eol: o.eol, writable: o.writable && !o.lossy,
    readonlyReason: o.lossy && !o.readonly_reason ? t('code.store.notUtf8') : o.readonly_reason, lossy: o.lossy,
    editing, cursor, loading: false, error: '',
  }
}

/** Opens a file (or shows it when it is open already). line moves the cursor there. */
export async function openFile(cluster: string, path: string, line?: number): Promise<void> {
  const key = fileKey(cluster, path)
  const open = getFile(key)
  if (open) {
    changed({ current: key })
    if (line) patch(key, { cursor: { line, col: 0 }, version: open.version + 1 })
    return
  }
  const placeholder: OpenFile = {
    key, cluster, path, name: path.split('/').pop() || path, text: '', saved: '', sha: '', mtime: 0, size: 0,
    eol: 'lf', writable: false, readonlyReason: '', lossy: false, editing: false,
    cursor: { line: line ?? 1, col: 0 }, loading: true, error: '', version: 0,
  }
  if (/\.pdf$/i.test(path)) {  // a PDF is a tab with the PDF viewer in it: the viewer reads it, not code.open
    changed({ files: trim([...state.files, { ...placeholder, loading: false, viewer: 'pdf' }]), current: key })
    return
  }
  changed({ files: trim([...state.files, placeholder]), current: key })
  try {
    const opened = await call<OpenedFile>('code.open', { cluster, path })
    if (!getFile(key)) return  // closed while loading
    // keep the path you asked for: the key must not change under the shell's feet
    patch(key, { ...fromOpened(cluster, opened, false, placeholder.cursor), key, path, version: 1 })
  } catch (e) {
    patch(key, { loading: false, error: (e as Error).message })
  }
}

/** Keeps at most MAX_OPEN files: the oldest ones without unsaved edits go first. */
function trim(files: OpenFile[]): OpenFile[] {
  const out = [...files]
  while (out.length > MAX_OPEN) {
    const i = out.findIndex((f) => !isDirty(f))
    if (i < 0) break
    out.splice(i, 1)
  }
  return out
}

export function selectFile(key: string | null) {
  changed({ current: key })
}

/** Closes a file. Unsaved edits are dropped, so the shell asks first (isDirty). */
export function closeFile(key: string) {
  const i = state.files.findIndex((f) => f.key === key)
  if (i < 0) return
  const files = state.files.filter((f) => f.key !== key)
  const current = state.current === key ? (files[Math.min(i, files.length - 1)]?.key ?? null) : state.current
  changed({ files, current })
}

export function closeOthers(key: string) {
  changed({ files: state.files.filter((f) => f.key === key || isDirty(f)), current: key })
}

/** The editor's text now. It only knows \n, so the file's own line ends go back in (lineEnds.ts). */
export function setText(key: string, edited: string) {
  const f = getFile(key)
  if (!f) return
  const text = keepEnds(f.saved, edited)
  if (f.text !== text) patch(key, { text })
}

export function setCursor(key: string, cursor: Cursor) {
  patch(key, { cursor })
}

/** Switches between view and edit mode; files that can't be saved stay in view mode. */
export function setEditing(key: string, editing: boolean) {
  const f = getFile(key)
  if (f) patch(key, { editing: editing && f.writable })
}

/** Puts text in the editor from outside it (a restored draft, an accepted proposal). It counts as an unsaved edit. */
export function replaceText(key: string, text: string) {
  const f = getFile(key)
  if (f) patch(key, { text: keepEnds(f.saved, text), version: f.version + 1 })
}

/** A viewer tab (a PDF) as the cluster has it now: the first look only notes the file's sha; a later, different one
 *  shows it again (a PDF LaTeX just rebuilt). Without the note every look counted as a change, and the PDF was read
 *  and drawn again every few seconds (2026-12-01: "lots of flickering"). Answers whether it changed. */
export function viewerSeen(key: string, sha: string): boolean {
  const f = getFile(key)
  if (!f?.viewer || !sha || sha === f.sha) return false
  const changed = f.sha !== ''
  patch(key, changed ? { sha, version: f.version + 1 } : { sha })
  return changed
}

/** Takes the file as it is on the cluster now, and gives up unsaved edits (given: the text to give up, what is there
 *  now). What you type while it is read stays, on top of it. The cursor stays. */
export async function reloadFile(key: string, given = getFile(key)?.text ?? ''): Promise<void> {
  const f = getFile(key)
  if (!f) return
  if (f.viewer) return patch(key, { version: f.version + 1 })  // the viewer reads the file again (PdfTab's key)
  try {
    const opened = await call<OpenedFile>('code.open', { cluster: f.cluster, path: f.path })
    const now = getFile(key)
    if (!now) return
    if (now.sha !== f.sha) return await reloadFile(key, now.saved)  // saved meanwhile: this is the version before
    const fresh = { ...fromOpened(f.cluster, opened, now.editing, now.cursor), key, path: f.path, name: f.name }
    if (now.text !== given && !fresh.writable) return  // what you typed couldn't be saved: keep the file as it was
    const text = now.text === given ? fresh.text : keepEnds(fresh.text, combine(given, now.text, fresh.text))
    patch(key, { ...fresh, text, sent: [], version: now.version + 1 })
  } catch (e) {
    patch(key, { error: (e as Error).message })
  }
}

/** Puts the text you picked from both versions in the editor, on top of the cluster's version you compared with. */
export function putMerged(key: string, text: string, theirs: OpenedFile) {
  const f = getFile(key)
  if (!f) return
  patch(key, { text: keepEnds(theirs.text, text), saved: theirs.text, sha: theirs.sha, mtime: theirs.mtime,
    size: theirs.size, eol: theirs.eol, sent: [], error: '', version: f.version + 1 })
}

const saves = new Map<string, Promise<unknown>>()

/** Saves the editor's text. over: the sha of the newer version on the cluster you chose to replace ("Save mine"; ''
 *  when the file is gone there). One that is newer still is a conflict again. One save of a
 *  file at a time: a second Ctrl+S on a slow connection would else start from the version before the first, and find
 *  its own save as a change on the cluster. */
export function saveFile(key: string, over?: string): Promise<SaveOutcome> {
  const before = saves.get(key)
  const mine = before ? before.then(() => saveNow(key, over)) : saveNow(key, over)
  saves.set(key, mine)
  void mine.finally(() => { if (saves.get(key) === mine) saves.delete(key) })
  return mine
}

async function saveNow(key: string, over?: string): Promise<SaveOutcome> {
  const f = getFile(key)
  if (!f) return { saved: false, conflict: false, error: t('code.store.notOpen') }
  if (!f.writable) return { saved: false, conflict: false, error: f.readonlyReason || t('code.store.readOnly') }
  const text = f.text
  try {
    const r = await call<SaveResult>('code.save',
      { cluster: f.cluster, path: f.path, text, base_sha: over ?? f.sha, eol: f.eol })
    if (!r.saved && await saveArrived(f)) return await saveNow(key)
    if (!r.saved) return { saved: false, conflict: true, sha: r.sha, mtime: r.mtime }
    const now = getFile(key)
    if (now) patch(key, { saved: text, sha: r.sha, mtime: r.mtime, sent: [], error: '' })
    return { saved: true }
  } catch (e) {
    const sent = getFile(key)?.sent ?? []
    if (!sent.includes(text)) patch(key, { sent: [...sent.slice(-4), text] })
    return { saved: false, conflict: false, error: (e as Error).message }
  }
}

/** The version there is a save of yours whose answer was lost: that is no one else's change. */
async function saveArrived(f: OpenFile): Promise<boolean> {
  if (!f.sent?.length) return false
  const there = await call<OpenedFile>('code.open', { cluster: f.cluster, path: f.path })
    .catch(() => null)  // quiet: rpc.ts keeps it; then it asks
  const text = there ? arrived(f.sent, f.eol, there) : undefined
  if (!there || text === undefined || !getFile(f.key)) return false
  patch(f.key, { saved: text, sha: there.sha, mtime: there.mtime, sent: [] })
  return true
}

/** Marks the file as matching the cluster after something else wrote it (an undo through code.save). */
export function markSaved(key: string, text: string, sha: string, mtime: number) {
  const f = getFile(key)
  if (f) patch(key, { text, saved: text, sha, mtime, version: f.version + 1 })
}
