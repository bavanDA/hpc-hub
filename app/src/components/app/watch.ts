import { useEffect, useRef, useSyncExternalStore } from 'react'

import { useEvent } from '../../hooks'
import { t as tr } from '../../i18n'
import { call } from '../../rpc'
import type { Transfer } from '../../types/files'
import type { Cluster, Session } from '../../types/clusters'
import type { JobList } from '../../types/jobs'
import { jobNote } from '../backup/ended'
import { noSlurm } from '../clusters/server'
import { useClusters } from '../clusters/store'
import { LIVE } from '../jobs/states'
import { noted } from '../report/recent'
import { leftText } from './leftText'
import { notify } from './notify'

const EVERY_MS = 60_000
let hiddenEvery = EVERY_MS  // the phone app looks less often while out of sight (setHiddenPace)
const WARN_SECONDS = 15 * 60

/** Seconds left on a cluster's node, and when that was measured (Date.now()). */
type Left = { job: string; seconds: number; at: number }

let lefts: Record<string, Left> = {}
const subs = new Set<() => void>()
const publish = (next: Record<string, Left>) => { lefts = next; subs.forEach((fn) => fn()) }

/** Time left on this cluster's node, counting down between looks; null when unknown. */
export function useTimeLeft(cluster: string, job: string): number | null {
  const all = useSyncExternalStore((fn) => { subs.add(fn); return () => subs.delete(fn) }, () => lefts)
  const l = all[cluster]
  if (!l || l.job !== job) return null
  return Math.max(0, l.seconds - Math.floor((Date.now() - l.at) / 1000))
}

export { leftText }  // its own file (leftText.ts); kept here for the pages that import it from watch

/** How often to look while the page is hidden: the phone app makes it 5 minutes, for the battery (each look wakes
 *  the radio). The desktop keeps looking every minute. */
export function setHiddenPace(ms: number) {
  hiddenEvery = Math.max(EVERY_MS, ms)
}

/** The clusters whose jobs are looked at, as "id:job" words: each one signed in, but a server without Slurm, which has
 *  no jobs (2026-12-16: asking it each minute only put "doesn't have Slurm" in the log). */
export function watchedJobs(clusters: Cluster[] | null | undefined, sessions: Record<string, Session>): string {
  return Object.values(sessions).filter((s) => s.connected && !noSlurm(clusters?.find((c) => c.id === s.id), s))
    .map((s) => `${s.id}:${s.job ?? ''}`).join(' ')
}

export function useWatch() {
  const { clusters, sessions } = useClusters()
  const live = useRef<Record<string, Map<string, string>>>({})  // cluster: your running/waiting jobs, id: name
  const warned = useRef(new Set<string>())
  const copies = useRef(new Map<string, boolean>())  // transfer id: finished
  const names = Object.fromEntries((clusters ?? []).map((c) => [c.id, c.name]))
  const up = watchedJobs(clusters, sessions)

  useEffect(() => {
    const look = () => {
      for (const item of up.split(' ').filter(Boolean)) {
        const [id, job] = item.split(':')
        call<JobList>('jobs.list', { cluster: id, scope: 'mine' }).then((list) => {
          const name = names[id] ?? id
          const now = new Map(list.jobs.filter((j) => LIVE.has(j.state)).map((j) => [j.job_id, j.name]))
          const before = live.current[id]
          if (before) {
            for (const [jid, jname] of before) {
              if (!now.has(jid)) {
                notify(tr('app.watch.jobEnded', { name, job: jid }), jobNote(jname) || jname,
                  { kind: 'job', page: jobNote(jname) ? 'backup' : 'jobs', params: { cluster: id } })
                  .catch(() => {})  // quiet: notify() keeps its own failure
              }
            }
          }
          live.current[id] = now
          const mine = job ? list.jobs.find((j) => j.job_id === job) : undefined
          const next = { ...lefts }
          if (mine && mine.limit_seconds > 0) {
            const seconds = Math.max(0, mine.limit_seconds - mine.seconds)
            next[id] = { job, seconds, at: Date.now() }
            if (seconds <= WARN_SECONDS && !warned.current.has(`${id}:${job}`)) {
              warned.current.add(`${id}:${job}`)
              notify(tr('app.watch.nodeEnding', { name, left: leftText(seconds), where: mine.where || tr('app.watch.yourNode') }),
                tr('app.watch.saveWork'),
                { kind: 'node', page: 'clusters', params: { cluster: id } })
                  .catch(() => {})  // quiet: notify() keeps its own failure
            }
          } else {
            delete next[id]
          }
          publish(next)
        }).catch(noted('Job watch: could not list the jobs'))
      }
    }
    let last = 0
    const due = () => {
      if (document.hidden && Date.now() - last < hiddenEvery - 1000) return
      last = Date.now()
      look()
    }
    due()
    const timer = setInterval(due, EVERY_MS)
    return () => clearInterval(timer)
  }, [up])  // eslint-disable-line react-hooks/exhaustive-deps -- names only label the notifications

  useEvent<Transfer>('transfer', (t) => {
    const was = copies.current.get(t.id)
    copies.current.set(t.id, t.finished)
    if (t.finished && was === false) {
      notify(t.error ? tr('app.watch.copyFailed') : tr('app.watch.copyDone'), t.error || t.note || t.title,
        { kind: 'copy', page: 'files', params: { tab: 'transfers' } })
          .catch(() => {})  // quiet: notify() keeps its own failure
    }
  })
}
