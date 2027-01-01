// Live or not, at a glance (the owner's mockup sessions-continue.html): the same mark on a tab, its row in Sessions,
// and the bar under its terminal.
//   live       a green dot on the icon: the session runs
//   gone       red "Node gone": it died with its compute node (its job ended); Continue brings it back
//   ended      grey "Ended": it finished by itself
//   waiting    "Waiting for node": coming back once the node you asked for is there
//   starting   "Starting": coming back on the node now
//   attaching  "Attaching": its tab is opening
import type { Tab } from '../tabs'
import type { Run } from './store'
import type { KeptTab } from './types'

export type Mark = 'live' | 'gone' | 'ended' | 'waiting' | 'starting' | 'attaching' | ''

export const isDead = (m: Mark) => m === 'gone' || m === 'ended'

/** Where a session is in a bring-back: waiting for its node, starting on it, or not in one (''). */
export function runMark(run: Run | undefined, session: string): 'waiting' | 'starting' | '' {
  const pick = run?.picks.find((p) => p.session === session)
  if (!run || run.phase === 'done' || !pick) return ''
  if (run.done.includes(session) || run.failed.includes(session)) return ''
  return run.phase === 'wait' && !pick.here ? 'waiting' : 'starting'
}

type TabLike = Pick<Tab, 'pty' | 'ended'>

/** An open tab's mark: a bring-back first, then its own connection, then what the cluster kept says. A tab whose
 *  connection ended while its session's fate isn't known yet has none (its banner says what happened). */
export function tabMark(tab: TabLike, kept?: KeptTab, run: 'waiting' | 'starting' | '' = ''): Mark {
  if (run) return run
  if (tab.pty !== null && !tab.ended) return 'live'
  if (tab.ended && kept && kept.state !== 'live') return kept.state
  if (!tab.ended && tab.pty === null) return 'attaching'
  return ''
}

/** A row's mark in Sessions: its open tab's, else running when tmux lists it, else what the cluster kept. */
export function rowMark(listed: boolean, tab?: TabLike, kept?: KeptTab, run: 'waiting' | 'starting' | '' = ''): Mark {
  if (tab) return tabMark(tab, kept, run)
  if (run) return run
  if (listed) return 'live'
  return kept && kept.state !== 'live' ? kept.state : ''
}
