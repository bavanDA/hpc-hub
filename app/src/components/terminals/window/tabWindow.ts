// A tab moves to a window of its own (dragged out of the main window, or from its menu), to sit on another screen.
// Asked for 2026-12-10: "maybe user wants to drag one tab and move it to another monitor. in that case, it should be
// just the tab, not the whole hpc hub".
//
// The session runs in tmux on the cluster, so nothing moves but the view: the main window stops showing the tab
// (it keeps it, so the tabs kept on the cluster don't change), and the new window attaches to the same session.
// Closing that window brings the tab back here. One backend and one login serve every window.
import { t } from '../../../i18n'
import { inTauri } from '../../app/platform'
import { tabWindow } from '../../app/windowNumber'
import { noted } from '../../report/recent'
import { dismiss } from '../banners'
import { otherWindows } from '../pty'
import { nextCurrent } from '../tabKey'
import { attachAgain, letGo, type Tab } from '../tabs'
import { changed, getState, subscribe } from '../tabStore'
import { hearDrags } from './merge'
import { address, placeAt, SIZE } from './spec'

type Win = { close: () => Promise<void> }
const windows = new Map<Tab, { label: string; key: string; win?: Win; since: number }>()
let made = 0
let timer: ReturnType<typeof setInterval> | undefined  // looks for windows that closed (watch)

let loading: Promise<typeof import('@tauri-apps/api/webviewWindow')> | undefined
/** Tauri's windows, asked for once however many tabs move at once. */
const api = () => loading ??= import('@tauri-apps/api/webviewWindow').catch((e) => { loading = undefined; throw e })

const CHECK_MS = 2000
const GRACE_MS = 8000  // a window just asked for is not there yet: not looked for before this

/** Tabs of a session can move out, from the main window of the app itself. */
export const canMoveOut = (tab: Tab) => inTauri && !tabWindow && !!tab.session && !!tab.cluster && !tab.out

/** at: where on the screen the tab was dropped (the window opens there); without it, the middle of the screen. */
export async function moveOut(tab: Tab, at?: { x: number; y: number }) {
  if (!canMoveOut(tab)) return
  const n = ++made  // this window's own: another tab may move out while the import below is on its way
  const label = `tab-${n}`
  tab.out = label
  tab.waiting = false  // its window waits for the cluster now
  windows.set(tab, { label, key: tab.key, since: Date.now() })
  otherWindows(1)
  void hearDrags().catch(noted("Could not listen for a tab window's drag"))  // dragged back onto the strip: merge.ts
  // said where the tab still shows (the Code page's panel); the Terminals page shows the same with its own card
  letGo(tab, t('terminals.window.out'), t('terminals.window.bringBack'), () => bringBack(tab))
  const { tabs, current } = getState()
  changed({ current: nextCurrent(tabs.filter((x) => !x.out || x === tab).map((x) => x.key), tab.key, current) })
  try {
    const { WebviewWindow } = await api()
    const kept = windows.get(tab)
    if (kept?.label !== label) return  // back, or closed, before its window was made
    const win = new WebviewWindow(label, { url: address(tab, n), title: tab.title, ...SIZE, minWidth: 360,
      minHeight: 300, ...(at ? placeAt(at) : { center: true }) })
    kept.win = win
    void win.once('tauri://error', (e) => {
      noted('Could not open a window for the tab')(new Error(String(e.payload)))
      back(tab, label)
    })
    void win.once('tauri://destroyed', () => back(tab, label))
    watch()
  } catch (e) {
    noted('Could not open a window for the tab')(e)
    back(tab, label)
  }
}

/** Its window is gone (or never came): the tab shows here again. attach false: its session is over, or was replaced,
 * so there is nothing to attach to. */
function back(tab: Tab, label: string, attach = true) {
  if (tab.out !== label) return
  tab.out = undefined
  windows.delete(tab)
  if (!windows.size) { clearInterval(timer); timer = undefined }
  otherWindows(-1)
  if (!getState().tabs.includes(tab)) return
  if (!getState().current) select(tab)  // it was the only tab: else nothing showed
  if (attach) return attachAgain(tab)
  if (tab.lost) dismiss(tab, tab.lost)
  tab.lost = ''
  changed()
}

/** The tab comes back to the main window, and its own window closes. */
export const bringBack = (tab: Tab) => comeBack(tab, true)
/** The same for a session that is over: the tab doesn't attach to it again. */
export const takeBack = (tab: Tab) => comeBack(tab, false)

function comeBack(tab: Tab, attach: boolean) {
  const kept = windows.get(tab)
  if (!tab.out || !kept) return
  back(tab, kept.label, attach)
  select(tab)
  void kept.win?.close().catch(noted("Could not close the tab's window"))
}

const select = (tab: Tab) => { if (getState().tabs.includes(tab)) changed({ current: tab.key }) }

// a tab closed here (or its session stopped) while it is out, or one another session took over (a Bring back,
// workspace/open.ts revive): its window closes too
subscribe(() => {
  for (const [tab, kept] of windows) {
    if (getState().tabs.includes(tab) && tab.key === kept.key) continue
    back(tab, kept.label, false)
    void kept.win?.close().catch(noted("Could not close the tab's window"))
  }
})

/** A window that closed without a word (its "destroyed" never came) is noticed here, so no tab stays away. */
function watch() {
  if (timer) return
  timer = setInterval(async () => {
    const { WebviewWindow } = await api()
    for (const [tab, kept] of [...windows]) {
      if (Date.now() - kept.since < GRACE_MS) continue
      const there = await WebviewWindow.getByLabel(kept.label).catch(() => true)  // quiet: asked again in a moment
      if (!there) back(tab, kept.label)
    }
  }, CHECK_MS)
}
