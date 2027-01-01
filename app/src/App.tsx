import { lazy, Suspense, useCallback, useEffect, useRef, useState, type ComponentType } from 'react'

import { Server } from 'lucide-react'

import { appName } from './components/app/name'
import { AppKeys } from './components/app/AppKeys'
import { LinkPicker } from './components/app/LinkPicker'
import { setMenuBar } from './components/app/menu/store'
import { useSessionNotifications } from './components/app/notify'
import { Onboarding } from './components/app/Onboarding'
import { UpdateChecker } from './components/app/UpdateDialog'
import { GROUPS, HOME, type Page } from './components/app/pages'
import { addServerAsked, setupFor, withoutAddServer, withoutSetup, type SetupStatus } from './components/app/setup'
import { ThemeStep } from './components/app/ThemeStep'
import { closeLeftWindows, hearAsks } from './components/terminals/window/answer'
import { experimentsOf, fontsOf, NO_EXPERIMENTS, type Experiments, type Preferences } from './components/app/types'
import { useWatch } from './components/app/watch'
import { Welcome } from './components/app/Welcome'
import { useBackupAlertWatch } from './components/backup/alerts'
import { setActiveCluster } from './components/clusters/active'
import { openDraft } from './components/clusters/addServer/draft'
import { ClusterPicker } from './components/clusters/ClusterPicker'
import { HeaderBar } from './components/HeaderBar'
import { Questions } from './components/Questions'
import { setReportPage } from './components/report/open'
import { DemoCrash, PageBoundary } from './components/report/PageBoundary'
import { PartBoundary } from './components/report/PartBoundary'
import { noted } from './components/report/recent'
import { ReportHost } from './components/report/ReportHost'
import { TakenHost } from './components/files/TakenHost'
import { setSeveral } from './components/multirun/switch'
import { Sidebar } from './components/Sidebar'
import { startWorkspace } from './components/terminals/workspace/watch'
import { ToastProvider } from './components/toast'
import { EmptyState } from './components/ui/EmptyState'
import { Spinner } from './components/ui/Spinner'
import { useEvent } from './hooks'
import { t } from './i18n'
import { leave, NavContext } from './nav'
import { Clusters } from './pages/Clusters'
import { call } from './rpc'
import { setFonts } from './fonts'
import { setAppearance } from './theme'

// Pages load the first time you open them, so the app starts fast (Clusters is the first screen)
const Agents = lazy(() => import('./pages/Agents').then((m) => ({ default: m.Agents })))
const Code = lazy(() => import('./pages/Code').then((m) => ({ default: m.Code })))
const FilesPage = lazy(() => import('./pages/FilesPage').then((m) => ({ default: m.FilesPage })))
const Jobs = lazy(() => import('./pages/Jobs').then((m) => ({ default: m.Jobs })))
const Latex = lazy(() => import('./pages/Latex').then((m) => ({ default: m.Latex })))
const Projects = lazy(() => import('./pages/Projects').then((m) => ({ default: m.Projects })))
const Terminals = lazy(() => import('./pages/Terminals').then((m) => ({ default: m.Terminals })))
const Several = lazy(() => import('./pages/Several').then((m) => ({ default: m.Several })))
const Usage = lazy(() => import('./pages/Usage').then((m) => ({ default: m.Usage })))

const ITEMS = [HOME, ...GROUPS.flatMap(([, items]) => items)]
/** The experimental pages and the switch in Settings that shows each. */
const EXPERIMENTAL = new Map(ITEMS.flatMap((i) => i.experiment ? [[i.page, i.experiment] as const] : []))
const off = (p: Page, e: Experiments) => { const k = EXPERIMENTAL.get(p); return !!k && !e[k] }
/** A page's name, read when drawn (the text file has it). */
const titleOf = (p: Page) => ITEMS.find((i) => i.page === p)?.title ?? ''

/** Pages that became a tab of another one: go('permissions') still works. */
const MOVED: Partial<Record<Page, [Page, string]>> = {
  permissions: ['agents', 'permissions'], skills: ['agents', 'skills'], schedules: ['agents', 'scheduled'],
  globus: ['files', 'transfers'], backup: ['agents', 'backup'],
}

const PAGES: Partial<Record<Page, ComponentType>> = {
  clusters: Clusters, projects: Projects, terminals: Terminals, code: Code, jobs: Jobs, usage: Usage,
  files: FilesPage, latex: Latex, several: Several,
}

/** Pages that show one cluster at a time get the cluster picker in the header (per tab where they have tabs). */
function picksCluster(page: Page, tab = ''): boolean {
  if (page === 'jobs' || page === 'usage') return true
  if (page === 'files') return tab !== 'transfers'
  if (page === 'agents') return !!tab && tab !== 'running'
  return false
}

const NARROW = 900  // under this width the sidebar floats over the page instead of taking room

function useNarrow() {
  const [narrow, setNarrow] = useState(() => window.innerWidth < NARROW)
  useEffect(() => {
    const q = window.matchMedia(`(max-width: ${NARROW - 1}px)`)
    const on = () => setNarrow(q.matches)
    q.addEventListener('change', on)
    return () => q.removeEventListener('change', on)
  }, [])
  return narrow
}

export default function App() {
  // ?page=jobs&tab=… opens a page directly, with cluster, path and step too (screenshots of the browser preview)
  const search = new URLSearchParams(location.search)
  const startAsked = search.get('page') as Page | null
  const [start, startTab] = startAsked && MOVED[startAsked] ? MOVED[startAsked]!
    : [startAsked && ITEMS.some((i) => i.page === startAsked) ? startAsked : 'clusters', search.get('tab') ?? '']
  const [page, setPage] = useState<Page>(start as Page)
  const [params, setParams] = useState<Record<string, string>>(() => ({
    ...Object.fromEntries([...search].filter(([k]) => ['cluster', 'path', 'step'].includes(k))),
    ...(startTab ? { tab: startTab } : {}),
  }))
  const narrow = useNarrow()
  const [sidebarWanted, setSidebar] = useState(true)
  const [floating, setFloating] = useState(false)  // narrow window: the sidebar shown over the page
  const sidebar = narrow ? floating : sidebarWanted
  const [experiments, setExperiments] = useState<Experiments>(NO_EXPERIMENTS)
  const [prefsRead, setPrefsRead] = useState(false)  // until then an experimental page waits: it may be off
  const [settings, setSettings] = useState(false)
  const go = useCallback((p: Page, with_: Record<string, string> = {}) => leave(() => {
    const moved = MOVED[p]
    if (with_.cluster) setActiveCluster(with_.cluster)
    if (moved) { setPage(moved[0]); setParams({ ...with_, tab: moved[1] }) } else { setPage(p); setParams(with_) }
    setFloating(false)
  }), [])
  const [blocked, setBlocked] = useState<{ message: string; here?: boolean } | null>(null)
  const [setup, setSetup] = useState<SetupStatus | null>(null)
  const [onboard, setOnboard] = useState<string[] | null>(null)  // the clusters just chosen, to set up
  const [looked, setLooked] = useState(false)  // the first start's first screen, the theme, is behind you
  useEffect(() => {
    call<Preferences>('preferences.get').then((p) => {
      setExperiments(experimentsOf(p))
      setAppearance(p.appearance)
      setFonts(fontsOf(p))
      setMenuBar(!!p.menu_bar)
      if (off(start as Page, experimentsOf(p))) setPage('clusters')  // ?page=latex while it's off
    }).catch(noted('Could not read the preferences at start')).finally(() => setPrefsRead(true))
    call<{ blocked: boolean; message: string; here?: boolean }>('app.status').then((s) => setBlocked(s.blocked ? s : null))
      .catch(noted('Could not ask whether another HPC Hub is open'))
    call<SetupStatus>('setup.status').then(setSetup).catch(noted('Could not read the setup status'))
  }, [])
  // the welcome's "My cluster isn't here": Add a server on Clusters, once the window is back (Welcome.tsx)
  useEffect(() => {
    if (addServerAsked(location.search)) {
      openDraft()
      history.replaceState(history.state, '', withoutAddServer(location.href))
    }
  }, [])
  useEvent('unblocked', () => location.reload())  // the other HPC Hub closed: this one carries on (hub.py)
  useEffect(() => { void closeLeftWindows() }, [])  // tab windows of the page before a reload: their tabs open here
  useEffect(() => hearAsks(go), [go])  // a tab's own window asks for what only this one has
  useEffect(() => startWorkspace({ openTabs: true }), [])  // the tabs kept on each cluster open here too
  const showExperimental = (e: Experiments) => {
    setExperiments(e)
    if (off(page, e)) go('clusters')
  }
  useEffect(() => setSeveral(experiments.several), [experiments.several])
  useEffect(() => setReportPage(params.tab ? `${page}/${params.tab}` : page), [page, params.tab])
  useSessionNotifications()
  useWatch()
  useBackupAlertWatch()
  // each page starts at its top: the area around the pages stays while they change, and kept the last one's scroll
  // (owner, 2026-12-02: the Jobs filters were under the header)
  const pageArea = useRef<HTMLDivElement>(null)
  useEffect(() => { pageArea.current?.scrollTo({ top: 0 }) }, [page])
  // every hook above this line: the screens below return early, and React needs the same hooks on each render
  if (setup?.first_run && !blocked) {
    return (
      <div className="flex h-full flex-col">
        <HeaderBar title={appName()} />
        {onboard
          ? <Onboarding ids={onboard} onDone={() => location.reload()} />
          : looked ? <Welcome status={setup} onDone={setOnboard} />
          : prefsRead ? <ThemeStep onDone={() => setLooked(true)} /> : null}
      </div>
    )
  }
  const joining = setup && !blocked ? setupFor(location.search, setup.chosen) : ''
  if (joining) {  // a cluster just turned on in Settings: sign in to it first (setup.ts)
    return (
      <div className="flex h-full flex-col">
        <HeaderBar title={appName()} />
        <Onboarding ids={[joining]} onDone={() => location.replace(withoutSetup(location.href))} />
      </div>
    )
  }
  if (blocked) {
    return (
      <div className="flex h-full flex-col">
        <HeaderBar title={appName()} />
        <EmptyState icon={Server} title={t(blocked.here ? 'app.cantStart' : 'app.alreadyOpen')} text={blocked.message} />
      </div>
    )
  }
  const Current = PAGES[page]
  const experimental = t('app.experimentalPage', { page: titleOf(page) })
  const toggle = () => (narrow ? setFloating(!floating) : setSidebar(!sidebarWanted))

  return (
    <NavContext.Provider value={{ go, params }}>
    <ToastProvider>
      {/* the menu bar (when on) goes above all of this, and the menu's windows after it: AppKeys */}
      <AppKeys settings={settings} onSettings={() => { setFloating(false); setSettings(true) }}
        onClose={() => setSettings(false)} onExperimental={showExperimental} page={page} go={go} sidebar={sidebar}
        onSidebar={toggle} experiments={experiments}>
      <div className="flex min-h-0 flex-1">
        {sidebar && <PartBoundary name="sidebar"
          className="w-[220px] shrink-0 flex-col border-r border-line bg-window p-3">
          <Sidebar page={page} onPick={(p) => go(p)} experiments={experiments} floating={narrow}
            onSettings={() => { setFloating(false); setSettings(true) }} /></PartBoundary>}
        {narrow && floating && <div className="fixed inset-0 z-30 bg-scrim" onClick={() => setFloating(false)} />}
        <main className="flex min-w-0 flex-1 flex-col">
          <PartBoundary name="header" className="h-12 shrink-0 border-b border-line bg-header px-3">
            <HeaderBar title={titleOf(page)} onSidebar={toggle} sidebar={sidebar && !narrow}
              chip={picksCluster(page, params.tab) ? <ClusterPicker /> : undefined} /></PartBoundary>
          <div ref={pageArea} className="min-h-0 flex-1 overflow-auto">
            <PageBoundary key={page}>
            <Suspense fallback={<div className="grid h-full place-items-center"><Spinner size={24} /></div>}>
              <DemoCrash />
              {page === 'agents' ? <Agents experiments={experiments} />
                : off(page, experiments)
                  ? (prefsRead ? <p className="p-8 text-dim">{experimental}</p> : null)
                  : Current ? <Current /> : <p className="p-8 text-dim">{experimental}</p>}
            </Suspense>
            </PageBoundary>
          </div>
        </main>
      </div>
      </AppKeys>
      {/* each on its own: one that throws leaves the window, and the others, as they are */}
      <PartBoundary name="sign-in questions" quiet><Questions /></PartBoundary>
      <PartBoundary name="update checker" quiet><UpdateChecker /></PartBoundary>
      <PartBoundary name="link picker" quiet><LinkPicker /></PartBoundary>
      <PartBoundary name="report window" quiet><ReportHost /></PartBoundary>
      <PartBoundary name="taken names"><TakenHost /></PartBoundary>
    </ToastProvider>
    </NavContext.Provider>
  )
}
