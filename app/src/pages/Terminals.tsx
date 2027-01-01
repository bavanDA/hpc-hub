import { PanelLeftOpen, SquareTerminal } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { StartMenu } from '../components/agents/StartMenu'
import { noSlurm } from '../components/clusters/server'
import { shortName } from '../components/clusters/loginCopy'
import { useClusters } from '../components/clusters/store'
import { useListings, useLive, type Live } from '../components/terminals/data'
import { openTerminal } from '../components/terminals/newTerminal'
import { NewTerminalMenu } from '../components/terminals/NewTerminalMenu'
import { SessionList } from '../components/terminals/SessionList'
import { setNotify } from '../components/terminals/tabNotify'
import { TabStrip } from '../components/terminals/TabStrip'
import { TerminalView } from '../components/terminals/TerminalView'
import { useTabs } from '../components/terminals/useTabs'
import { bringBack } from '../components/terminals/window/tabWindow'
import { NodeWindowHost } from '../components/terminals/workspace/NodeWindow'
import { BringBackBanners } from '../components/terminals/workspace/Notes'
import { useTools } from '../components/tools/useTools'
import { Button } from '../components/ui/Button'
import { EmptyState } from '../components/ui/EmptyState'
import { IconButton } from '../components/ui/IconButton'
import { useWidth } from '../components/ui/ResizeEdge'
import { SESSIONS } from '../components/ui/width'
import { useToast } from '../components/useToast'
import { t } from '../i18n'
import { usePageParams } from '../nav'

let listShown = true  // kept while you visit other pages
let asked: unknown = null  // the new=1 already answered

export function Terminals() {
  const toast = useToast()
  const tools = useTools()
  useEffect(() => setNotify(toast), [toast])
  const { tabs: all, current } = useTabs()
  const tabs = all.filter((x) => !x.out)  // the others show in windows of their own (window/tabWindow.ts)
  const away = all.find((x) => x.out && x.key === current)  // picked in Sessions while it is out
  const live = useLive()
  const { listings, refresh } = useListings(live)
  const [list, setListState] = useState(listShown)
  const setList = (on: boolean) => { listShown = on; setListState(on) }
  const params = usePageParams()  // { cluster, new: '1', folder? }: a cluster card's or a project's Terminal
  const { clusters, sessions } = useClusters()
  const newTerminal = useCallback((c?: Live, folder = '') => {
    if (!c) { toast(t('terminals.page.connectFirst')); return }
    openTerminal(c, folder).then((onLogin) => {
      const bare = noSlurm(clusters?.find((x) => x.id === c.id), sessions[c.id])
      if (onLogin && !bare) toast(t('terminals.newTerminal.openedOnLogin', { cluster: shortName(c) }))
      setTimeout(refresh, 2000)
    }).catch((e: Error) => toast(t('terminals.newTerminal.couldNotOpen', { error: e.message })))
  }, [clusters, sessions, refresh, toast])
  // a cluster's Terminal button, or File > New terminal (Ctrl+Shift+T): on that cluster, or the one of the tab you see
  const here = all.find((x) => x.key === current)?.cluster
  useEffect(() => {
    if (params.new !== '1' || asked === params || !live.length) return
    const c = params.cluster ? live.find((x) => x.id === params.cluster) : live.find((x) => x.id === here) ?? live[0]
    if (!c) return
    asked = params
    newTerminal(c, params.folder)
  }, [params, live, here, newTerminal])
  // the list's edge drags, as the sidebar's (2026-12-12: "I should be able to modify their width")
  const { width, dragging, edge } = useWidth(SESSIONS)

  return (
    <div className="flex h-full">
      {list ? (
        <aside style={{ width }} className={`relative flex shrink-0 flex-col border-r border-line ${
          dragging ? 'select-none' : ''}`}>
          {edge}
          <SessionList live={live} listings={listings} tabs={all} current={current} onRefresh={refresh}
            onNew={newTerminal} onAgent={(c, name, key) => void tools.open(c, name, key)} onHide={() => setList(false)} />
        </aside>
      ) : (
        <div className="flex shrink-0 flex-col items-center border-r border-line px-1 py-2">
          <IconButton icon={PanelLeftOpen} label={t('terminals.page.showSessions')} onClick={() => setList(true)} />
        </div>
      )}
      <section className="flex min-w-0 flex-1 flex-col">
        {/* also with every tab out: a tab window is dropped on it to come back */}
        {all.length > 0 && <TabStrip tabs={tabs} current={current} onChanged={refresh} />}
        <BringBackBanners cluster={here ?? ''} />
        <div className="relative min-h-0 flex-1">
          {tabs.map((t) => <TerminalView key={t.key} tab={t} shown={t.key === current} rail />)}
          {away && (
            <EmptyState icon={SquareTerminal} title={t('terminals.window.outTitle', { title: away.title })}
              text={t('terminals.window.outText')}
              action={<Button kind="primary" onClick={() => bringBack(away)}>
                {t('terminals.window.bringBack')}</Button>} />
          )}
          {!tabs.length && !away && (
            <EmptyState icon={SquareTerminal} title={t('terminals.page.nothingOpen')}
              text={list ? t('terminals.page.emptyWithList') : t('terminals.page.empty')}
              action={<div className="flex flex-wrap items-center justify-center gap-2">
                <StartMenu onStart={(c, name, key) => void tools.open(c, name, key)} />
                <NewTerminalMenu live={live} onNew={newTerminal} className="h-9 rounded-md border border-line-strong px-3.5
                  font-semibold hover:bg-hover active:bg-pressed">{t('terminals.newTerminal.title')}</NewTerminalMenu>
              </div>} />
          )}
        </div>
      </section>
      {tools.dialog}
      <NodeWindowHost />
    </div>
  )
}
