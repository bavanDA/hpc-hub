// The Sessions list's rows, and closing several of them at once.
import { call } from '../../rpc'
import { withKept, withOpened } from './sessionText'
import { tabKey } from './tabKey'
import { close, type Tab } from './tabs'
import type { Listing, TmuxSession } from '../../types/terminals'
import { isDead, rowMark, runMark, type Mark } from './workspace/marks'
import { putSpace, type Run } from './workspace/store'
import type { KeptTab, Workspace } from './workspace/types'

/** id: key and node, as two nodes may each have a session of one name. */
export type RowData = { key: string; id: string; cluster: string; s: TmuxSession; mark: Mark; tab?: Tab; kept?: KeptTab }

/** What a cluster's list shows: its running sessions, and the tabs it keeps whose session ended or died with its node. */
export function rowsOf(cluster: string, listing: Listing | undefined, tabs: Tab[], space?: Workspace, run?: Run): RowData[] {
  return withKept(withOpened(listing?.sessions ?? [], tabs, cluster), space?.tabs ?? []).map((s) => {
    const key = tabKey(cluster, s.name)
    const tab = tabs.find((x) => x.key === key)
    const kept = space?.tabs.find((k) => k.session === s.name)
    const listed = !!listing?.sessions.some((x) => x.name === s.name)
    return { key, id: `${key}@${s.node}`, cluster, s, tab, kept, mark: rowMark(listed, tab, kept, runMark(run, s.name)) }
  })
}

export const isOver = (r: RowData) => isDead(r.mark)

/** Closes them: an ended one only leaves the list, a running one is stopped first. Answers how many closed, and what
 *  went wrong with the others. */
export async function closeRows(rows: RowData[]): Promise<{ closed: number; errors: string[] }> {
  const errors: string[] = []
  let closed = 0
  for (const cluster of new Set(rows.map((r) => r.cluster))) {
    const mine = rows.filter((r) => r.cluster === cluster)
    const gone: RowData[] = mine.filter(isOver)
    for (const r of mine.filter((x) => !isOver(x))) {
      try {
        await call('terminals.stop', { cluster, session: r.s.name, node: r.s.node, kind: r.s.kind })
        gone.push(r)
      } catch (e) {
        errors.push(`${r.s.title}: ${e instanceof Error ? e.message : String(e)}`)
      }
    }
    try {
      const remove = gone.filter((r) => r.kept).map((r) => r.s.name)
      if (remove.length) putSpace(cluster, await call<Workspace>('workspace.change', { cluster, add: [], remove, by: '' }))
      for (const r of gone) if (!r.tab?.node || r.tab.node === r.s.node) close(r.key)  // not the tab of another node's
      closed += gone.length
    } catch (e) {
      errors.push(e instanceof Error ? e.message : String(e))
    }
  }
  return { closed, errors }
}
