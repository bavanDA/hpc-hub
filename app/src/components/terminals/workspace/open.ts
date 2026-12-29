// Tabs from what the cluster keeps: a live one attaches as any session from the list does; a dead one (its node gone,
// or it ended by itself) opens as a tab with no connection, its end card under it. And a session that came back
// takes its old tab's place: the same tab, its old screen above a line saying where it continued.
import { t } from '../../../i18n'
import type { Command, TmuxSession } from '../../../types/terminals'
import { dropHistory } from '../history/view'
import { makeTab } from '../makeTab'
import { tabKey } from '../tabKey'
import { openSession, start, type Tab } from '../tabs'
import { changed, getState, getTab } from '../tabStore'
import { clock } from './words'
import type { DeadJob, KeptTab } from './types'

/** The line written into a dead tab's terminal, in red for a node that is gone. */
export function deadLine(k: KeptTab, job: DeadJob): string {
  const node = k.node || job.node || ''
  const time = clock(job.end || k.ended)
  if (k.state === 'ended') return `\x1b[2m[${t('terminals.bringBack.screen.ended', { time })}]\x1b[0m`
  return `\x1b[31m[${time ? t('terminals.bringBack.screen.goneAt', { node, job: k.job, time })
    : t('terminals.bringBack.screen.gone', { node })}]\x1b[0m`
}

/** Open a kept tab here. select: show it. Answers its key. */
export function openKept(cluster: string, k: KeptTab, job: DeadJob, select = true): string {
  const key = tabKey(cluster, k.session)
  if (getTab(key)) {
    if (select) changed({ current: key })
    return key
  }
  const before = getState().current
  if (k.state === 'live') {
    openSession(cluster, { name: k.session, kind: k.kind, node: k.node, title: k.title, color: k.color } as TmuxSession)
  } else {
    const tab = makeTab(key, { cluster, session: k.session, kind: k.kind, node: k.node, title: k.title,
      color: k.color })
    tab.ended = true
    tab.term.writeln(deadLine(k, job))
    changed({ tabs: [...getState().tabs, tab], current: key })
  }
  if (!select) changed({ current: before ?? key })
  return key
}

/** Open each kept tab that isn't open here (another computer's, or this one's before a restart), in their order.
 *  Answers how many opened. The tab you look at stays. */
export function openAll(cluster: string, tabs: KeptTab[], jobs: Record<string, DeadJob>): number {
  let opened = 0
  for (const k of tabs) {
    if (getTab(tabKey(cluster, k.session))) continue
    openKept(cluster, k, jobs[k.job] ?? {}, false)
    opened++
  }
  return opened
}

/** A session that came back (c, from workspace.bring_back) in its old tab: the old screen stays, a line says where it
 *  continued, and the tab attaches to the new session. */
export function revive(tab: Tab, c: Command, node: string) {
  const old = tab.key
  const key = tabKey(tab.cluster, c.name)
  const { current } = getState()
  tab.term.writeln('')
  const at = c.node || node, time = clock(Date.now() / 1000)
  tab.term.writeln(`\x1b[2m${at ? t('terminals.bringBack.screen.continued', { node: at, time })
    : t('terminals.bringBack.screen.continuedHere', { time })}\x1b[0m`)
  Object.assign(tab, { key, session: c.name, node: c.node, title: c.title ?? tab.title, color: c.color ?? tab.color,
    ended: false, error: '', waiting: false, banners: [], lost: '', argv: c.argv, seen: new Set<string>() })
  dropHistory(old)
  changed({ current: current === old ? key : current })
  start(tab)
}
