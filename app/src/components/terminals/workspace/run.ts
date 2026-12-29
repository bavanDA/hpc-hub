// Bringing sessions back. After Get node in the window with sessions ticked (and once the cluster shows the request
// went out), they wait for the node, then come back on it one by one: each through workspace.bring_back (an agent
// resumes its chat in its folder and gets its message; a shell opens again in its folder), into its old tab when it is
// open here. Continue on a dead tab while a node is there brings that one back at once.
import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { Session } from '../../../types/clusters'
import type { Command } from '../../../types/terminals'
import { clusterSnapshot, watchClusters } from '../../clusters/store'
import { moveDraft } from '../../chat/draft'
import { noted } from '../../report/recent'
import { banner } from '../banners'
import { tabKey } from '../tabKey'
import { openTmux } from '../tabs'
import { getTab } from '../tabStore'
import { revive } from './open'
import { getStore, putRun, readSpace, type Run } from './store'
import { noteReplaced } from './sync'

export const REQUESTING = 'Requesting compute node'
const ARM_MS = 20000  // how long after the window closed a request may still show up

type Pick = { session: string; message: string }
let pending: { cluster: string; picks: Pick[]; from: string; until: number } | null = null
const quiet = new Set<string>()  // runs of one Continue: no "are back" note after them
const asked = new Set<string>()  // runs whose request was seen in the queue

/** The Get a node window closed with sessions ticked (from: the job they died with). They come back once it is clear
 *  a node was asked for: the window may as well have closed without one. */
export function afterWindow(cluster: string, picks: Pick[], from: string) {
  if (!picks.length) return
  pending = { cluster, picks, from, until: Date.now() + ARM_MS }
  check(clusterSnapshot().sessions)
}

const fresh = (cluster: string, picks: Pick[], from: string, phase: Run['phase'], node = ''): Run =>
  ({ cluster, picks, from, phase, node, job: '', since: Date.now(), doing: '', done: [], failed: [] })

/** Look at the clusters again: a request that went out arms its bring-back, a node that came starts it. */
export function check(sessions: Record<string, Session>) {
  if (pending && Date.now() > pending.until) pending = null
  if (pending) {
    const s = sessions[pending.cluster]
    if (s && (s.state === REQUESTING || (s.connected && s.node && s.job !== pending.from))) {
      const { cluster, picks, from } = pending
      pending = null
      putRun(cluster, fresh(cluster, picks, from, 'wait'))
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
    if (s.connected && (run.here || (s.node && s.job !== run.from))) {
      void bringAll(run.cluster, s.node ?? '')
    } else if (asked.has(run.cluster) && s.state === 'Connected' && (!s.node || s.job === run.from)) {
      asked.delete(run.cluster)  // the request ended without a node (cancelled, or refused): nothing comes back
      putRun(run.cluster, null)
    }
  }
}

/** One session back (c: its new command line): into its old tab, else a new one. */
async function bringOne(cluster: string, p: Pick, node: string) {
  const c = await call<Command>('workspace.bring_back', { cluster, session: p.session, message: p.message })
  noteReplaced(cluster, c.name, p.session)
  moveDraft(cluster, p.session, c.name)  // what was in its message box, not sent
  const tab = getTab(tabKey(cluster, p.session))
  if (tab) revive(tab, c, node)
  else openTmux(cluster, c)
}

async function bringAll(cluster: string, node: string) {
  const first = getStore().runs[cluster]
  if (!first || first.phase === 'node') return
  asked.delete(cluster)
  putRun(cluster, { ...first, phase: 'node', node })
  for (;;) {
    const run = getStore().runs[cluster]
    const next = run?.picks.find((p) => !run.done.includes(p.session) && !run.failed.includes(p.session))
    if (!run || !next) break
    putRun(cluster, { ...run, doing: next.session })
    try {
      await bringOne(cluster, next, node)
      const now = getStore().runs[cluster]
      if (now) putRun(cluster, { ...now, done: [...now.done, next.session], doing: '' })
    } catch (e) {
      const now = getStore().runs[cluster]
      if (now) putRun(cluster, { ...now, failed: [...now.failed, next.session], doing: '' })
      const tab = getTab(tabKey(cluster, next.session))
      if (tab) {
        banner(tab, t('terminals.bringBack.failed', { error: e instanceof Error ? e.message : String(e) }),
          t('common.retry'), () => continueNow(cluster, next.session, next.message, run.here))
      }
    }
  }
  const run = getStore().runs[cluster]
  if (run) putRun(cluster, quiet.has(cluster) ? null : { ...run, phase: 'done' })
  quiet.delete(cluster)
  readSpace(cluster).catch(noted('Could not read the workspace'))
}

/** Continue on a dead tab while the cluster has a node, or (here) on one that ran without a node: that session comes
 *  back now, no window. */
export function continueNow(cluster: string, session: string, message: string, here = false) {
  const s = clusterSnapshot().sessions[cluster]
  const run = getStore().runs[cluster]
  const p = { session, message }
  if (run && run.phase !== 'done') {  // joins the bring-back on its way
    if (!run.picks.some((x) => x.session === session)) putRun(cluster, { ...run, picks: [...run.picks, p] })
    else putRun(cluster, { ...run, failed: run.failed.filter((x) => x !== session) })
    return
  }
  quiet.add(cluster)
  putRun(cluster, { ...fresh(cluster, [p], '', 'wait'), ...(here ? { here } : {}) })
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
