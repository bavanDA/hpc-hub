// The file open in the paper's editor, outside React: what you typed, the version it started from, and saving it.
import { call } from '../../rpc'
import type { OpenedFile, SaveResult } from '../../types/code'
import { arrived, combine } from '../code/combine'
import { keepEnds } from '../code/lineEnds'
import { under } from './bits'
import { kept, type Held } from './kept'

/** What the editor shows. A new version starts a new editor; typing doesn't change it. */
export type Doc = { path: string; text: string; version: number; line?: number; readOnly: string }  // why, or ''
/** The file changed on the cluster since it was opened. sha: of the cluster's version now, '' when it is gone. */
export type Conflict = { path: string; sha: string
  discard?: boolean }  // only asks whether to throw your text away

type State = { doc: Doc | null; error: string; dirty: boolean; saving: boolean; conflict: Conflict | null }

const unsaved = (o: Held) => o.text !== o.saved
const held = (r: OpenedFile, path: string, paper: string): Held =>
  ({ path, paper, text: r.text, saved: r.text, sha: r.sha, eol: r.eol, readOnly: r.writable ? '' : r.readonly_reason, sent: [] })

/** The last save of each paper. One at a time: the next one starts from its version. */
const queues = new Map<string, Promise<unknown>>()

export type Docs = ReturnType<typeof openDocs>

export function openDocs(cluster: string, folder: string,
  failed: { save: (e: Error) => void; read: (e: Error, path: string) => void
    back?: (path: string) => (() => void) | void }) {  // says so; answers how to take that away
  let state: State = { doc: null, error: '', dirty: false, saving: false, conflict: null }
  let open: Held | null = null
  let version = 0
  let asked = 0
  let reading: { path: string; line?: number; given?: string } | null = null  // what the last load asked for
  let moved: { n: number; then: Promise<string> } | null = null  // load n goes on under the file's new name
  let said: { path: string; over: () => void } | null = null  // the message that text from before is back
  const listeners = new Set<() => void>()
  const keyOf = (path: string) => `${cluster}:${path}`

  const quiet = () => { said?.over(); said = null }
  const set = (next: Partial<State>) => {
    state = { ...state, ...next }
    if (said && (state.doc?.path !== said.path || !state.dirty)) quiet()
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
    if (!o) return true
    if (!unsaved(o)) {
      note(o)
      return true
    }
    const { path, text } = o
    set({ saving: true })
    try {
      const r = await call<SaveResult>('latex.write', { cluster, path, text, base_sha: o.sha, eol: o.eol })
      if (r.saved) {
        o.saved = text  // what you typed meanwhile is in o.text, and stays unsaved
        o.sha = r.sha
        o.sent = []
        note(o)
        return true
      }
      if (await saveArrived(o) || o.path !== path) return await write()  // or renamed meanwhile
      if (o === open) set({ conflict: { path, sha: r.sha } })
      return false
    } catch (e) {
      if (!o.sent.includes(text)) o.sent = [...o.sent.slice(-4), text]
      failed.save(e as Error)
      return false
    } finally { set({ saving: false }) }
  }
  /** The version there is a save of yours whose answer was lost: that is no one else's change. */
  async function saveArrived(o: Held): Promise<boolean> {
    if (!o.sent.length) return false
    const there = await call<OpenedFile>('latex.read', { cluster, path: o.path })
      .catch(() => null)  // quiet: rpc.ts keeps it; then it asks
    const text = there ? arrived(o.sent, o.eol, there) : undefined
    if (!there || text === undefined) return false
    o.saved = text
    o.sha = there.sha
    o.sent = []
    return true
  }
  /** Saves what is there now. False when it couldn't, or the cluster has another version (then conflict asks). */
  const save = (): Promise<boolean> => {
    const id = keyOf(folder), mine = (queues.get(id) ?? Promise.resolve()).then(write)
    queues.set(id, mine)
    void mine.finally(() => { if (queues.get(id) === mine) queues.delete(id) })
    return mine
  }
  /** Before leaving the file, or something that reads it (a build, git): also what was typed during a save. */
  const saveAll = async (): Promise<boolean> => {
    await queues.get(keyOf(folder))
    while (open && unsaved(open)) if (!(await save())) return false
    return true
  }

  /** Opens a file, or the open one again. Unsaved text stays, except given: the text you gave up for the cluster's
   *  version. What you typed after that stays too, on top of it. Answers why it couldn't be read, or ''. */
  async function load(path: string, line?: number, given?: string): Promise<string> {
    const n = ++asked
    reading = { path, line, given }
    try {
      const why = await read(n, path, line, given)
      return moved?.n === n ? await moved.then : why
    } finally {
      if (n === asked) reading = null
    }
  }

  async function read(n: number, path: string, line?: number, given?: string): Promise<string> {
    const fresh = given !== undefined
    await kept.ready()
    await queues.get(keyOf(folder))
    if (n !== asked) return ''
    const before = fresh ? undefined : kept.takeBack(keyOf(path))
    const mine = kept.get(keyOf(path))
    if (mine && !fresh) {
      show(mine, line)
      const over = before && failed.back?.(path)
      if (over) said = { path, over }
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
    const o = held(got, path, folder)
    if (fresh && open && open.text !== given) {
      if (o.readOnly) {
        failed.read(new Error(o.readOnly), path)
        return o.readOnly
      }
      o.text = keepEnds(o.saved, combine(given, open.text, o.saved))
    }
    if (fresh) kept.delete(keyOf(path))
    show(o, line)
    note(o)
    return ''
  }

  return {
    subscribe: (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn) } },
    state: () => state,
    save, saveAll, load,
    /** The first file of the paper, or the one that still has unsaved text from before you went to another page. */
    start: async (first: string) => {
      const n = ++asked
      kept.opened(cluster, folder)
      await kept.ready()
      if (n !== asked) return ''  // you left, or opened a file meanwhile
      const left = kept.paths().find(([key, o]) => key === keyOf(o.path) && under(o.path, folder))
      return load(left ? left[1].path : first)
    },
    /** The editor's text now. of: the version it shows, so an editor that is being replaced can't change the next file. */
    edit: (text: string, of: number) => {
      if (!open || of !== version || open.readOnly) return
      open.text = keepEnds(open.saved, text)
      note(open)
    },
    text: () => open?.text ?? '',
    /** The version of the cluster your text started from. */
    from: () => open?.saved ?? '',
    /** The page is left: a read that is still on its way changes nothing any more. */
    stop: () => {
      asked += 1
      reading = null
      quiet()
    },
    /** The open file has a new path. */
    renamed: (path: string) => {
      if (!open) return
      const again = reading?.path === open.path ? reading : null
      kept.rename(keyOf(open.path), keyOf(path), path)
      open.path = path
      show(open)
      note(open)
      if (again) moved = { n: asked, then: load(path, again.line, again.given) }
    },
    /** The open file was deleted, with what you typed in it. */
    deleted: () => {
      if (open) kept.forget(keyOf(open.path))
      open = null
      asked += 1
      set({ doc: null, dirty: false, conflict: null })
    },

    /** Asks before the open file's text is thrown away for the cluster's version. */
    discard: () => { if (open && unsaved(open)) set({ conflict: { path: open.path, sha: open.sha, discard: true } }) },

    // -- after a conflict
    keepEditing: () => set({ conflict: null }),
    mine: (): Promise<boolean> => {
      if (open && state.conflict) open.sha = state.conflict.sha
      set({ conflict: null })
      return save()
    },
    theirs: (): Promise<string> => open ? load(open.path, undefined, open.text) : Promise.resolve(''),
    /** The cluster's version r with the changes of yours you picked. */
    merged: (text: string, r: OpenedFile): Promise<boolean> => {
      if (!open) return Promise.resolve(false)
      asked += 1  // an older read would show its version in place of this one
      const o = held(r, open.path, folder)
      o.text = keepEnds(o.saved, text)
      kept.delete(keyOf(o.path))
      show(o)
      note(o)
      return save()
    },
  }
}
