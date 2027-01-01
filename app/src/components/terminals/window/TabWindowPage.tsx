import { useEffect, useMemo } from 'react'

import { t } from '../../../i18n'
import { NavContext } from '../../../nav'
import { call } from '../../../rpc'
import { followFonts, setFonts } from '../../../fonts'
import { followAppearance, setAppearance } from '../../../theme'
import type { TmuxSession } from '../../../types/terminals'
import { followProfiles } from '../../app/openLink'
import { fontsOf, type Preferences } from '../../app/types'
import { onTheWay } from '../../chat/held'
import { load } from '../../clusters/store'
import { noted } from '../../report/recent'
import { ToastProvider } from '../../toast'
import { EmptyState } from '../../ui/EmptyState'
import { ptyClose } from '../pty'
import { openSession } from '../tabs'
import { getState, subscribe } from '../tabStore'
import { setSeveral } from '../../multirun/switch'
import { TerminalView } from '../TerminalView'
import { useTabs } from '../useTabs'
import { readSpace } from '../workspace/store'
import { askMain } from './ask'
import { Grip } from './Grip'
import { specOf } from './spec'
import { SquareTerminal } from 'lucide-react'

const MAIN_MS = 1500
const LOOK_MS = 3 * 60 * 1000

/** A window of this kind lives only beside the main one: it closes when that is gone, and lets go of its session
 * when it closes (the session runs on; its tab shows in the main window again). */
function useWindowLife() {
  useEffect(() => {
    let stop: (() => void) | undefined
    let gone = false
    const life = setInterval(async () => {
      const { WebviewWindow } = await import('@tauri-apps/api/webviewWindow')
      const main = await WebviewWindow.getByLabel('main').catch(() => true)  // quiet: asked again in a moment
      if (!main) await (await import('@tauri-apps/api/window')).getCurrentWindow().destroy()
    }, MAIN_MS)
    import('@tauri-apps/api/window').then(({ getCurrentWindow }) => getCurrentWindow().onCloseRequested(async () => {
      await onTheWay()  // a picture going up, or a message that may be refused: only this window knows of it
      const open = getState().tabs.flatMap((x) => (x.pty === null ? [] : [x.pty]))
      await Promise.allSettled(open.map((id) => ptyClose(id)))
    })).then((un) => { if (gone) un(); else stop = un }).catch(noted("Could not watch the tab window's closing"))
    return () => { gone = true; stop?.(); clearInterval(life) }
  }, [])
}

/** How its session stands (its node gone, ended) comes from the tabs kept on the cluster: read here too, when the
 * window opens, when its connection ends, and now and then. Never written from here: the main window does that. */
function useSessionState(cluster: string) {
  useEffect(() => {
    const look = () => void readSpace(cluster).catch(noted('Could not read the workspace'))
    look()
    let ended = false
    const un = subscribe(() => {
      const now = !!getState().tabs[0]?.ended
      if (now !== ended) { ended = now; setTimeout(look, 2500) }
    })
    const again = setInterval(look, LOOK_MS)
    return () => { un(); clearInterval(again) }
  }, [cluster])
}

/** One tab and nothing else: the page of a window opened by window/tabWindow.ts. (Not TabWindow.tsx: beside
 * tabWindow.ts, on Windows and macOS an import of either file finds the other, and the window stays white.) */
export function TabWindow() {
  const spec = useMemo(() => specOf(location.search), [])
  const { tabs } = useTabs()
  useWindowLife()
  useSessionState(spec?.cluster ?? '')
  useEffect(() => {
    load()
    call<Preferences>('preferences.get').then((p) => { setAppearance(p.appearance); setFonts(fontsOf(p)) })
      .catch(noted('Could not read the preferences in a tab window'))
    if (spec) {
      openSession(spec.cluster, { name: spec.session, kind: spec.kind, node: spec.node, title: spec.title,
        color: spec.color } as TmuxSession)
    }
    // a theme, fonts or link profile picked in the main window while this one is open show here too
    const stops = [followAppearance(), followFonts(), followProfiles()]
    return () => stops.forEach((stop) => stop())
  }, [spec])
  useEffect(() => {
    call<Preferences>('preferences.get').then((p) => setSeveral(p.experimental_several))
      .catch(noted('Could not read whether runs on several clusters are on in a tab window'))
  }, [])
  // another page (a file in Code, a cluster to sign in to) is the main window's
  const nav = useMemo(() => ({ go: (page: string, params: Record<string, string> = {}) =>
    void askMain({ what: 'go', page, params }), params: {} }), [])
  const tab = tabs[0]
  return (
    <ToastProvider news={false}>
      <NavContext.Provider value={nav}>
        <div className="flex h-full flex-col">
          <Grip title={spec?.title ?? tab?.title ?? ''} />
          <div className="relative min-h-0 flex-1">
            {tab ? <TerminalView tab={tab} shown rail />
              : <EmptyState icon={SquareTerminal} title={t('terminals.page.nothingOpen')} text="" />}
          </div>
        </div>
      </NavContext.Provider>
    </ToastProvider>
  )
}
