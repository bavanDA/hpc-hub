// An update whose installer couldn't replace the backend program (hpc-hub-backend.exe still running, or Ignore
// pressed at "Error opening file for writing") leaves an older backend next to the new window. Nothing else shows
// it: the app opens, but quick fixes don't install ("a file it shouldn't: fix.json", 2026-11-23) and fixes in the
// backend don't arrive. The backend says which version it was built as (app.version build, core/quickfix.py
// built_as); another one than the window's means installing again.
// 2026-12-03, a Windows tester: four updates in a row left the same old backend ("No method workspace.read") and
// Check for updates said she had the newest. Two more signs now: a backend that doesn't say what it was built as at
// all (older than 0.2.7-beta.62, the first that did), and the backend answering that it has no such method (it is
// older than the window that asks). Either one offers Install again (updates.ts reinstall), which installs this
// version over itself from inside the app. The Microsoft Store build has no Install again: the note says to get
// the update again from the Store (storeBuild.ts).
import { t } from '../../i18n'
import { call } from '../../rpc'
import { inTauri } from './platform'
import { storeBuild, storeReady } from './storeBuild'

export type AppVersion = { version: string; fix?: number | null; build?: string }

/** What to tell you, or null: the same version, or a backend that isn't a frozen one (build ""). */
export function unfinishedNote(v: AppVersion): string | null {
  if (v.build === undefined) return older()
  if (!v.build || v.build === v.version) return null
  return t(storeBuild() ? 'app.update.unfinishedStore' : 'app.update.unfinished', { version: v.build })
}

const older = () => t(storeBuild() ? 'app.update.unfinishedOlderStore' : 'app.update.unfinishedOlder')

let note: string | null = null
const listeners = new Set<(note: string) => void>()

/** Tell once: the first sign wins, the others add nothing. */
function found(text: string) {
  if (note) return
  note = text
  listeners.forEach((fn) => fn(text))
}

/** The update didn't finish, as far as this window has seen (null: not seen). */
export const unfinished = () => note

/** fn gets the note when one is found, or right away when one already was. */
export function onUnfinished(fn: (note: string) => void): () => void {
  listeners.add(fn)
  if (note) fn(note)
  return () => { listeners.delete(fn) }
}

/** rpc.ts: the backend answered -32601 (no such method). Only the app's own window asks for methods, so a backend
 *  without one is older than the window. */
export function missingMethod(_method: string) {
  if (inTauri) found(older())  // the method is in the report's log (noteFailure)
}

export async function unfinishedUpdate(): Promise<string | null> {
  if (!inTauri) return null
  await storeReady  // which note to give
  const v = await call<AppVersion>('app.version').catch(() => null)  // quiet: rpc.ts keeps the failed call
  const text = v ? unfinishedNote(v) : null
  if (text) found(text)
  return note
}

/** Tests only. */
export function forgetUnfinished() { note = null; listeners.clear() }
