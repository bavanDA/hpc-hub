// What a tab's own window can't do itself is done by the main one (answer.ts): go to another page (a file in Code, a
// cluster to sign in to), continue a session that ended (its new session belongs to the main window's tab, and may
// need a compute node first), or close the tab.
import { noted } from '../../report/recent'
import type { DeadJob, KeptTab } from '../workspace/types'

export const ASK = 'tab-window:ask'
export type Asked = { what: 'go'; page: string; params: Record<string, string> } | { what: 'close' } | { what: 'chat' }
  | { what: 'continue'; kept: KeptTab; job: DeadJob; node: string; again: boolean; fresh?: boolean }
export type Ask = Asked & { label: string }

/** Ask the main window, and show it. */
export async function askMain(a: Asked): Promise<void> {
  try {
    const [{ getCurrentWindow }, { emitTo }, { WebviewWindow }] = await Promise.all([import('@tauri-apps/api/window'),
      import('@tauri-apps/api/event'), import('@tauri-apps/api/webviewWindow')])
    await emitTo('main', ASK, { ...a, label: getCurrentWindow().label } satisfies Ask)
    if (a.what === 'close') return
    const main = await WebviewWindow.getByLabel('main')
    await main?.unminimize()
    await main?.show()
    await main?.setFocus()
  } catch (e) {
    noted('Could not ask the main window')(e)
  }
}
