// Install, update, sign in and sign out of a tool, without a terminal: the cluster does it and this asks how far it is.
// Outside React, so it goes on when the Tools window closes; a short message then says how it ended.
import { useSyncExternalStore } from 'react'

import { call } from '../../rpc'
import { openLink } from '../app/openLink'

export type WorkKind = 'install' | 'update' | 'signin' | 'signout'
/** step: ask = a question first; run = the cluster works; signin = your turn, in the browser; fail = said in error.
 * choices: ways to sign in, to pick one from. percent: -1 when its installer doesn't tell. url: the sign-in page. code: to type in the browser. paste: the browser gives a code to paste here. */
export type Work = { kind: WorkKind; step: 'ask' | 'run' | 'signin' | 'fail' | 'done'; percent: number; lines: string[]
  url: string; code: string; paste: boolean; waiting: boolean; error: string
  choices?: string[] }  // none from a backend of before
type Ended = (kind: WorkKind) => void
const AGAIN_MS = 3000
const GIVE_UP_MS = 10 * 60_000  // a connection that stays away this long: the row says so

const START: Work = { kind: 'install', step: 'run', percent: -1, lines: [], url: '', code: '', paste: false, waiting: false, error: '' }
const all = new Map<string, Work>()
const ends = new Map<string, Ended>()
const turns = new Map<string, () => void>()
const fails = new Map<string, (why: string) => void>()
const rounds = new Map<string, number>()  // the newest start of each: an answer to an older one is dropped
const timers = new Map<string, ReturnType<typeof setTimeout>>()
const signIns = new Map<string, number>()  // when the last sign-in went through, since the window opened
const listeners = new Set<() => void>()
const keyOf = (cluster: string, tool: string) => `${cluster}/${tool}`

function set(key: string, w: Work | null) {
  if (w) all.set(key, w)
  else all.delete(key)
  for (const fn of listeners) fn()
}

export const useWork = (cluster: string, tool: string) => useSyncExternalStore(
  (fn) => { listeners.add(fn); return () => { listeners.delete(fn) } }, () => all.get(keyOf(cluster, tool)) ?? null)

/** When the last sign-in went through, whichever window began it; 0: none since HPC Hub opened. */
export const useSignedInAt = (cluster: string, tool: string) => useSyncExternalStore(
  (fn) => { listeners.add(fn); return () => { listeners.delete(fn) } }, () => signIns.get(keyOf(cluster, tool)) ?? 0,
  () => signIns.get(keyOf(cluster, tool)) ?? 0)

/** A question in the row before anything is done (Sign out). */
export function askWork(cluster: string, tool: string, kind: WorkKind) {
  set(keyOf(cluster, tool), { ...START, kind, step: 'ask' })
}

/** yourTurn: it now waits for you to sign in; failed: it went wrong: for when no row may be on screen to say so. */
export function startWork(cluster: string, tool: string, kind: WorkKind, ended: Ended, yourTurn = () => {}, failed: (why: string) => void = () => {}) {
  const key = keyOf(cluster, tool)
  ends.set(key, ended)
  turns.set(key, yourTurn)
  fails.set(key, failed)
  const round = next(key)
  set(key, { ...START, kind })
  call('tools.work_start', { cluster, tool, kind }).then(() => poll(cluster, tool, round))
    .catch((e: Error) => { if (rounds.get(key) === round) fail(key, e) })
}

const next = (key: string) => {
  clearTimeout(timers.get(key))
  const round = (rounds.get(key) ?? 0) + 1
  rounds.set(key, round)
  return round
}

const fail = (key: string, e: Error) => {
  const w = all.get(key)
  if (!w) return
  set(key, { ...w, step: 'fail', error: e.message })
  fails.get(key)?.(e.message)
}

/** lost: since when no look got through: the cluster goes on meanwhile, so it is asked again. */
function poll(cluster: string, tool: string, round: number, lost = 0) {
  const key = keyOf(cluster, tool)
  const mine = () => rounds.get(key) === round && all.has(key)
  if (!mine()) return
  call<Work>('tools.work', { cluster, tool }).then((w) => {
    if (!mine()) return  // cancelled or begun again meanwhile
    if (w.step === 'done') {
      if (w.kind === 'signin') signIns.set(key, Date.now())
      set(key, null); ends.get(key)?.(w.kind)
      return
    }
    const waits = (x?: Work) => x?.step === 'signin' || !!x?.choices?.length
    if (waits(w) && !waits(all.get(key))) turns.get(key)?.()
    set(key, w)
    if (w.step === 'fail') fails.get(key)?.(w.error)
    else timers.set(key, setTimeout(() => poll(cluster, tool, round), 1000))
  }).catch((e: Error) => {
    if (!mine()) return
    const since = lost || Date.now()
    if (Date.now() - since > GIVE_UP_MS) fail(key, e)
    else timers.set(key, setTimeout(() => poll(cluster, tool, round, since), AGAIN_MS))
  })
}

export function cancelWork(cluster: string, tool: string) {
  const key = keyOf(cluster, tool)
  next(key)
  const running = all.get(key)?.step !== 'ask'
  set(key, null)
  if (running) void call('tools.work_cancel', { cluster, tool }).catch(() => {})  // quiet: nothing is shown for it now
}

/** Opens the sign-in page in the browser. */
export function openSignIn(cluster: string, tool: string, url: string) {
  void openLink(url)
  call('tools.work_opened', { cluster, tool }).catch(() => {})  // quiet: only the row's words wait for it
}
/** One of the ways to sign in that the program offers. */
export function pickWay(cluster: string, tool: string, choice: string) {
  const key = keyOf(cluster, tool), w = all.get(key)
  if (w) set(key, { ...w, choices: [] })
  call('tools.work_pick', { cluster, tool, choice }).catch((e: Error) => { next(key); fail(key, e) })
}
/** The code the browser gave. */
export function giveCode(cluster: string, tool: string, code: string) {
  const key = keyOf(cluster, tool), w = all.get(key)
  if (w) set(key, { ...w, paste: false, waiting: true })
  call('tools.work_code', { cluster, tool, code }).catch((e: Error) => { next(key); fail(key, e) })
}
