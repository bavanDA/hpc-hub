import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'

import { fromWire, isWire, t } from './i18n'
import { backendEnded } from './components/app/backendGone'
import { inTauri } from './components/app/platform'
import { tabWindow } from './components/app/windowNumber'
import { missingMethod } from './components/app/unfinishedUpdate'
import { noteFailure } from './components/report/recent'
import { setDiskSink } from './components/report/diskLog'
import { Parts, type Part } from './rpcParts'


type Waiting = { resolve: (v: unknown) => void; reject: (e: Error) => void; method: string }
type Message = { id?: number | null; result?: unknown; error?: { code?: number; message: string
  data?: { ref?: number; kind?: string; details?: Record<string, unknown> } };
  method?: string; params?: { name: string; data: unknown } & Partial<Part> }

// every window hears every answer (a tab can have a window of its own, terminals/window/): each one numbers its
// calls in a range of its own, so no window takes another's answer for its own
let next = 1 + tabWindow * 1_000_000_000
const waiting = new Map<number, Waiting>()
const listeners = new Map<string, Set<(data: unknown) => void>>()

const parts = new Parts()

// The demo's made-up answers (a plain browser, no Tauri) load only there: the app itself never parses them at start
const demo = inTauri ? null : Promise.all([import('./demo/index'), import('./demo/events')]).then(([d, events]) => {
  events.onDemoEvent((name, data) => listeners.get(name)?.forEach((fn) => fn(data)))
  return d
})

const ready = inTauri ? Promise.all([
  listen<string>('rpc', (e) => receive(e.payload)),
  listen<unknown>('rpc-closed', (e) => closed(e.payload)),
]) : Promise.resolve()

/** The backend's output ended (it stopped, or was stopped): no answer comes any more. */
let gone = false

/** A call that can't be answered: the backend has stopped. kind "backend-stopped" for screens that act on it. */
const stoppedError = () => failure(t('app.backendStopped.call'), 'backend-stopped')

/** "rpc-closed" (src-tauri/src/backend.rs): every call still waiting fails now instead of waiting forever, and so
 * does each one after it. ended says whether it crashed: then the banner with Restart shows (backendGone.ts). */
function closed(ended: unknown) {
  gone = true
  for (const [id, w] of [...waiting]) {
    waiting.delete(id)
    const e = stoppedError()
    noteFailure(w.method, e.message, undefined, e)
    w.reject(e)
  }
  backendEnded(ended)
}

/** One line from the backend: an event, an answer, or a part of a long one (put back together first). */
function receive(line: string) {
  // what the backend says to people comes as keys (hpc_hub/core/text.py): put into the app's language here, so the
  // screens get plain text. Most lines have none, and are read as they are
  const m: Message = line.includes('"$t"') ? JSON.parse(line, (_k, v) => (isWire(v) ? fromWire(v) : v)) : JSON.parse(line)
  if (m.method === 'part' && m.params) {
    const whole = parts.take(m.params as unknown as Part)
    if (whole !== null) receive(whole)
  } else if (m.method === 'event' && m.params) {
    listeners.get(m.params.name)?.forEach((fn) => fn(m.params!.data))
  } else if (typeof m.id === 'number' && waiting.has(m.id)) {
    const w = waiting.get(m.id)!
    waiting.delete(m.id)
    if (m.error) {
      const e = failure(m.error.message, m.error.data?.kind, m.error.data?.details)
      noteFailure(w.method, m.error.message, m.error.data?.ref, e)  // a bug report about it sends its traceback
      if (m.error.code === -32601) missingMethod(w.method)  // an older backend than this window: unfinishedUpdate.ts
      w.reject(e)
    } else w.resolve(m.result)
  }
}

/** An error from the backend; kind says what kind of failure it is, for the UI to act on ("not-installed"), and
 * details more about it ("github-auth": what gh is like on the cluster). */
export type CallError = Error & { kind?: string; details?: Record<string, unknown> }

export function failure(message: string, kind?: string, details?: Record<string, unknown>): CallError {
  return Object.assign(new Error(message), kind ? { kind } : {}, details ? { details } : {})
}

export async function call<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  if (demo) {
    return demo.then((d) => d.demoCall<T>(method, params))
      .catch((e: Error) => { noteFailure(method, e.message, undefined, e); throw e })
  }
  await ready
  if (gone) {
    const e = stoppedError()
    noteFailure(method, e.message, undefined, e)
    throw e
  }
  const id = next++
  const answer = new Promise<T>((resolve, reject) =>
    waiting.set(id, { resolve: resolve as (v: unknown) => void, reject, method }))
  // the answer can come before the send is done ("Connect to Wulver first" at once): a failure then had no one
  // waiting on it yet, and the page offered a bug report for an error its caller handles. The caller still gets it
  answer.catch(() => {})  // quiet: the caller still gets it, from the return below
  try {
    await invoke('rpc_send', { line: JSON.stringify({ jsonrpc: '2.0', id, method, params }) })
  } catch (e) {
    // the backend could not be reached at all (it stopped, or its pipe broke): kept like a failed call, so a report
    // shows it even when the caller lets it go (2026-12-06), and no answer is waited for any more
    waiting.delete(id)
    const error = e instanceof Error ? e : new Error(String(e))
    noteFailure(method, `Could not send it to the backend: ${error.message}`, undefined, error)
    throw error
  }
  return answer
}

/** A call that wants no answer (a JSON-RPC notification): nothing waits for the backend, it just goes. For what
 * comes often and must be quick, like keys typed into a terminal. Failures show only in the backend's log. */
export async function notify(method: string, params: Record<string, unknown> = {}): Promise<void> {
  if (demo) {
    await demo.then((d) => d.demoCall(method, params)).catch(() => {})  // quiet: a demo answer, nothing was sent
    return
  }
  await ready
  if (gone) throw stoppedError()
  await invoke('rpc_send', { line: JSON.stringify({ jsonrpc: '2.0', method, params }) })
}

// the app's error lines go to the backend's log as well (report/diskLog.ts): a notification, so no failed call is kept
setDiskSink((line) => notify('app.log', { line }))

export function on(name: string, fn: (data: unknown) => void): () => void {
  if (!listeners.has(name)) listeners.set(name, new Set())
  listeners.get(name)!.add(fn)
  return () => listeners.get(name)!.delete(fn)
}
