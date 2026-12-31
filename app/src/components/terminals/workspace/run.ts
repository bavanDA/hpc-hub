// Bringing sessions back. After Get node in the window with sessions ticked (and once the cluster shows the request
// went out), they wait for the node, then come back on it one by one: each through workspace.bring_back (an agent
// resumes its chat in its folder and gets its message; a shell opens again in its folder), into its old tab when it is
// open here. Continue on a dead tab while a node is there brings that one back at once.
import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { Session } from '../../../types/clusters'
import type { Command } from '../../../types/terminals'
import { clusterSnapshot, watchClusters } from '../../clusters/store'
import { loadDraft, moveDraft, saveDraft } from '../../chat/draft'
import { noted } from '../../report/recent'
import { addBanner, banner } from '../banners'
import { tabKey } from '../tabKey'
import { openTmux } from '../tabs'
import { getTab } from '../tabStore'
import { revive } from './open'
import { getStore, putRun, readSpace, type Run } from './store'
import { noteReplaced } from './sync'

export const REQUESTING = 'Requesting compute node'
const ARM_MS = 20000  // how long after the window closed a request may still show up

type Pick = Run['picks'][number]
let pending: { cluster: string; picks: Pick[]; from: string; until: number } | null = null
const quiet = new Set<string>()  // runs of one Continue: no "are back" note after them
const asked = new Set<string>()  // runs whose request was seen in the queue
const working = new Set<string>()  // clusters whose sessions are coming back now: one loop each

/** The Get a node window closed with sessions ticked (from: the job they died with). They come back once it is clear
 *  a node was asked for: the window may as well have closed without one. */
export function afterWindow(cluster: string, picks: Pick[], from: string) {
  if (!picks.length) return
  pending = { cluster, picks, from, until: Date.now() + ARM_MS }
  check(clusterSnapshot().sessions)
}

const fresh = (cluster: string, picks: Pick[], from: string, phase: Run['phase'], node = ''): Run =>
  ({ cluster, picks, from, phase, node, job: '', since: Date.now(), doing: '', done: [], failed: [] })

const left = (run: Run) => run.picks.filter((p) => !run.done.includes(p.session) && !run.failed.includes(p.session))

/** Ticked sessions wait for the node asked for; what is on its way back already goes on beside them. */
function waitFor(cluster: string, picks: Pick[], from: string) {
  const run = getStore().runs[cluster]
  const going = run && run.phase !== 'done' ? left(run) : []
  quiet.delete(cluster)
  putRun(cluster, { ...fresh(cluster, [...going, ...picks.filter((p) => !going.some((g) => g.session === p.session))], from,
    'wait'), doing: run?.doing ?? '' })
}

/** Look at the clusters again: a request that went out arms its bring-back, a node that came starts it. */
export function check(sessions: Record<string, Session>) {
  if (pending && Date.now() > pending.until) pending = null
  if (pending) {
    const s = sessions[pending.cluster]
    if (s && (s.state === REQUESTING || (s.connected && s.node && s.job !== pending.from))) {
      const { cluster, picks, from } = pending
      pending = null
      waitFor(cluster, picks, from)
      call<{ job: string } | null>('clusters.waiting_node', { cluster }).then((w) => {
        const r = getStore().runs[cluster]
        if (w && r?.phase === 'wait') putRun(cluster, { ...r, job: w.job })
      }).catch(noted('Could not read the node being waited for'))
    }
  }
  for (const run of Object.values(getStore().runs)) {
    if (run.phase !== 'wait') continue
    const s = sessions[run.cluster]
    if (!s) continue
    if (s.state === REQUESTING) asked.add(run.cluster)
    if (s.connected && s.node && s.job !== run.from) {
      void bringAll(run.cluster, s.node)
    } else if (asked.has(run.cluster) && s.state === 'Connected' && (!s.node || s.job === run.from)) {
      asked.delete(run.cluster)  // the request ended without a node (cancelled, or refused): nothing comes back
      const here = left(run).filter((p) => p.here)
      putRun(run.cluster, here.length ? { ...run, picks: here, done: [], failed: [] } : null)
    }
    if (s.connected) void work(run.cluster)  // those that need no node
  }
}

/** One session back (c: its new command line): into its old tab, else a new one. False when its message was kept back. */
async function bringOne(cluster: string, p: Pick, node: string) {
  const c = await call<Command>('workspace.bring_back', { cluster, session: p.session, message: p.message })
  noteReplaced(cluster, c.name, p.session)
  const message = c.new_chat ? p.message.trim() : ''  // written for the old chat: yours to send to the new one or not
  const old = { cluster, session: p.session }
  if (message) saveDraft(old, [message, loadDraft(old)].filter(Boolean).join('\n\n'))
  moveDraft(cluster, p.session, c.name)  // what was in its message box, not sent
  const tab = getTab(tabKey(cluster, p.session))
  if (tab) revive(tab, c, node)
  else openTmux(cluster, c)
  if (c.new_chat) {
    const folder = c.new_chat, waits = loadDraft({ cluster, session: c.name }).includes(message)  // not when storage is full
    addBanner(tabKey(cluster, c.name), !message ? t('terminals.bringBack.newChat', { folder })
      : waits ? t('terminals.bringBack.newChatMessage', { folder })
      : t('terminals.bringBack.newChatUnkept', { folder, message }))
  }
  return !message
}

async function bringAll(cluster: string, node: string) {
  const run = getStore().runs[cluster]
  if (!run || run.phase === 'node') return
  asked.delete(cluster)
  putRun(cluster, { ...run, phase: 'node', node })
  await work(cluster)
}

/** Bring back, one by one, what can come now: all of them once the node is there, before that those that need none. */
async function work(cluster: string) {
  if (working.has(cluster)) return
  working.add(cluster)
  try {
    for (;;) {
      const run = getStore().runs[cluster]
      const next = run && left(run).find((p) => p.here || run.phase === 'node')
      if (!run || !next) break
      putRun(cluster, { ...run, doing: next.session })
      let came = true, sent = true
      try {
        sent = await bringOne(cluster, next, run.node)
      } catch (e) {
        came = false
        const tab = getTab(tabKey(cluster, next.session))
        if (tab) {
          banner(tab, t('terminals.bringBack.failed', { error: e instanceof Error ? e.message : String(e) }),
            t('common.retry'), () => continueNow(cluster, next.session, next.message, next.here))
        }
      }
      const now = getStore().runs[cluster]
      if (now) putRun(cluster, { ...now, doing: '', ...(sent ? {} : { unsent: true }),
        [came ? 'done' : 'failed']: [...now[came ? 'done' : 'failed'], next.session] })
    }
  } finally {
    working.delete(cluster)
  }
  const run = getStore().runs[cluster]
  if (!run || run.phase === 'done') return
  if (run.phase === 'wait') {  // the others still wait for their node
    if (!run.done.length && !run.failed.length) return
    const picks = left(run)
    putRun(cluster, picks.length ? { ...run, picks, done: [], failed: [] } : null)
  } else {
    putRun(cluster, quiet.has(cluster) ? null : { ...run, phase: 'done' })
  }
  if (!getStore().runs[cluster] || run.phase === 'node') quiet.delete(cluster)
  readSpace(cluster).catch(noted('Could not read the workspace'))
}

/** Continue on a dead tab while the cluster has a node, or (here) on one that ran without a node: that session comes
 *  back now, no window. */
export function continueNow(cluster: string, session: string, message: string, here = false) {
  const s = clusterSnapshot().sessions[cluster]
  const run = getStore().runs[cluster]
  const p: Pick = { session, message, ...(here ? { here } : {}) }
  if (run && run.phase !== 'done') {  // joins the bring-back on its way
    if (!run.picks.some((x) => x.session === session)) putRun(cluster, { ...run, picks: [...run.picks, p] })
    else putRun(cluster, { ...run, failed: run.failed.filter((x) => x !== session) })
    if (s?.connected) void work(cluster)  // one that needs no node doesn't wait for the others'
    return
  }
  quiet.add(cluster)
  putRun(cluster, fresh(cluster, [p], '', 'wait'))
  if (s?.connected && (s.node || here)) void bringAll(cluster, s.node ?? '')
}

/** The note about a finished bring-back goes (its OK). */
export const dismissRun = (cluster: string) => putRun(cluster, null)

let started = false

export function startRuns() {
  if (started) return
  started = true
  watchClusters((snap) => check(snap.sessions))
}
