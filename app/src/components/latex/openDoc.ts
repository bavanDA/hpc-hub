// The file open in the paper's editor, outside React: what you typed, the version it started from, and saving it.
import { call } from '../../rpc'
import type { OpenedFile, SaveResult } from '../../types/code'
import { keepEnds } from '../code/lineEnds'
import { under } from './bits'

/** What the editor shows. A new version starts a new editor; typing doesn't change it. */
export type Doc = { path: string; text: string; version: number; line?: number; readOnly: string }  // why, or ''
/** The file changed on the cluster since it was opened. sha: of the cluster's version now, '' when it is gone. */
export type Conflict = { path: string; sha: string }

type Held = { path: string; text: string; saved: string; sha: string; eol: OpenedFile['eol']; readOnly: string }
type State = { doc: Doc | null; error: string; dirty: boolean; saving: boolean; conflict: Conflict | null }

const unsaved = (o: Held) => o.text !== o.saved
const held = (r: OpenedFile, path: string): Held =>
  ({ path, text: r.text, saved: r.text, sha: r.sha, eol: r.eol, readOnly: r.writable ? '' : r.readonly_reason })

/** Files with text that isn't on the cluster yet, so it is still there after you visit another page. */
const kept = new Map<string, Held>()
let queue: Promise<unknown> = Promise.resolve()  // one save at a time: the next one starts from its version

export type Docs = ReturnType<typeof openDocs>

export function openDocs(cluster: string, folder: string,
  failed: { save: (e: Error) => void; read: (e: Error, path: string) => void }) {
  let state: State = { doc: null, error: '', dirty: false, saving: false, conflict: null }
  let open: Held | null = null
  let version = 0
  let asked = 0
  const listeners = new Set<() => void>()
  const keyOf = (path: string) => `${cluster}:${path}`

  const set = (next: Partial<State>) => {
    state = { ...state, ...next }
    listeners.forEach((fn) => fn())
  }
  const note = (o: Held) => {
    if (unsaved(o)) kept.set(keyOf(o.path), o)
    else if (kept.get(keyOf(o.path)) === o) kept.delete(keyOf(o.path))
    const dirty = !!open && unsaved(open)
    if (dirty !== state.dirty) set({ dirty })
  }
  const show = (o: Held, line?: number) => {
    open = o
    version += 1
    set({ doc: { path: o.path, text: o.text, version, line, readOnly: o.readOnly }, error: '', dirty: unsaved(o),
      conflict: null })
  }

  async function write(): Promise<boolean> {
    const o = open
    if (!o || !unsaved(o)) return true
    const { path, text } = o
    set({ saving: true })
    try {
      const r = await call<SaveResult>('latex.write', { cluster, path, text, base_sha: o.sha, eol: o.eol })
      if (r.saved) {
        o.saved = text  // what you typed meanwhile is in o.text, and stays unsaved
        o.sha = r.sha
        note(o)
        return true
      }
      if (o.path !== path) return await write()  // renamed meanwhile
      if (o === open) set({ conflict: { path, sha: r.sha } })
      return false
    } catch (e) {
      failed.save(e as Error)
      return false
    } finally { set({ saving: false }) }
  }
  /** Saves what is there now. False when it couldn't, or the cluster has another version (then conflict asks). */
  const save = (): Promise<boolean> => {
    const mine = queue.then(write)
    queue = mine
    return mine
  }
  /** Before leaving the file, or something that reads it (a build, git): also what was typed during a save. */
  const saveAll = async (): Promise<boolean> => {
    await queue
    while (open && unsaved(open)) if (!(await save())) return false
    return true
  }

  /** Opens a file, or the open one again. Unsaved text stays, unless fresh (you chose the cluster's version).
   *  Answers why it couldn't be read, or ''. */
  async function load(path: string, line?: number, fresh = false): Promise<string> {
    const n = ++asked
    await queue
    if (n !== asked) return ''
    const mine = kept.get(keyOf(path))
    if (mine && !fresh) {
      show(mine, line)
      return ''
    }
    if (state.error) set({ error: '' })
    const from = open, sha = open?.sha
    let got: OpenedFile
    try {
      got = await call<OpenedFile>('latex.read', { cluster, path })
    } catch (e) {
      const why = (e as Error).message
      if (n !== asked) return ''
      if (open && unsaved(open)) failed.read(e as Error, path)  // what you typed stays
      else {
        open = null
        set({ doc: null, error: why, dirty: false, conflict: null })
      }
      return why
    }
    if (n !== asked) return ''
    if (from && from === open && !fresh) {  // you may have typed, or saved, while it was read
      if (from.path === path && (unsaved(from) || from.sha !== sha)) return ''
      if (!(await saveAll()) || n !== asked) return ''
    }
    if (fresh) kept.delete(keyOf(path))
    show(held(got, path), line)
    return ''
  }

  return {
    subscribe: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn) } },
    state: () => state,
    save, saveAll, load,
    /** The first file of the paper, or the one that still has unsaved text from before you went to another page. */
    start: (first: string) => {
      const left = [...kept.entries()].find(([key, o]) => key === keyOf(o.path) && under(o.path, folder))
      return load(left ? left[1].path : first)
    },
    /** The editor's text now. of: the version it shows, so an editor that is being replaced can't change the next file. */
    edit: (text: string, of: number) => {
      if (!open || of !== version || open.readOnly) return
      open.text = keepEnds(open.saved, text)
      note(open)
    },
    text: () => open?.text ?? '',
    /** The open file has a new path. */
    renamed: (path: string) => {
      if (!open) return
      kept.delete(keyOf(open.path))
      open.path = path
      show(open)
      note(open)
    },
    /** The open file was deleted, with what you typed in it. */
    deleted: () => {
      if (open) kept.delete(keyOf(open.path))
      open = null
      set({ doc: null, dirty: false, conflict: null })
    },

    // -- after a conflict
    keepEditing: () => set({ conflict: null }),
    mine: (): Promise<boolean> => {
      if (open && state.conflict) open.sha = state.conflict.sha
      set({ conflict: null })
      return save()
    },
    theirs: (): Promise<string> => open ? load(open.path, undefined, true) : Promise.resolve(''),
    /** The cluster's version r with the changes of yours you picked. */
    merged: (text: string, r: OpenedFile): Promise<boolean> => {
      if (!open) return Promise.resolve(false)
      const o = held(r, open.path)
      o.text = keepEnds(o.saved, text)
      kept.delete(keyOf(o.path))
      show(o)
      note(o)
      return save()
    },
  }
}
