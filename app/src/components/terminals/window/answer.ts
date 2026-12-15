// The main window's side of ask.ts, and the tab windows a page before a reload left behind.
import type { Go } from '../../../nav'
import { inTauri } from '../../app/platform'
import { clusterSnapshot } from '../../clusters/store'
import { noted } from '../../report/recent'
import { close, continueChat } from '../tabs'
import { getState } from '../tabStore'
import { continueTab } from '../workspace/continue'
import { ASK, type Ask } from './ask'
import { takeBack } from './tabWindow'

export function answer(a: Ask, go: Go) {
  if (a.what === 'go') return go(a.page as Parameters<Go>[0], a.params)
  const tab = getState().tabs.find((x) => x.out === a.label)
  if (!tab) return
  if (a.what === 'close') return close(tab.key)  // its window closes with it (tabWindow.ts)
  takeBack(tab)  // not attached again: its session is over, the new one takes its place
  go('terminals')
  if (a.what === 'chat') return void continueChat(tab)
  const cluster = clusterSnapshot().clusters?.find((c) => c.id === tab.cluster)
  continueTab(tab.cluster, cluster, a.kept, a.job, a.node, a.again, !!a.fresh)
}

/** The main window hears what its tab windows ask. Answers how to stop. */
export function hearAsks(go: Go): () => void {
  if (!inTauri) return () => {}
  let un: (() => void) | undefined
  let gone = false
  import('@tauri-apps/api/event').then(({ listen }) => listen<Ask>(ASK, (e) => answer(e.payload, go)))
    .then((stop) => { if (gone) stop(); else un = stop })
    .catch(noted('Could not listen for what the tab windows ask'))
  return () => { gone = true; un?.() }
}

/** This page just loaded: a tab window that is open is from before a reload (a quick fix, a crash of the page), and
 * no tab here knows it. Its output looked left over to this page, so its terminal was closed under it (pty.ts).
 * It closes, and its session opens here with the other kept tabs. */
export async function closeLeftWindows(): Promise<void> {
  if (!inTauri) return
  try {
    const { getAllWebviewWindows } = await import('@tauri-apps/api/webviewWindow')
    const known = new Set(getState().tabs.map((x) => x.out))
    await Promise.all((await getAllWebviewWindows()).filter((w) => /^tab-\d+$/.test(w.label) && !known.has(w.label))
      .map((w) => w.close()))
  } catch (e) {
    noted('Could not close the tab windows left from before')(e)
  }
}
