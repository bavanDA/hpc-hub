// Settings: six short pages with a list on the left (2026-12-02, the owner's cleaner Settings,
// hpc-hub-review/mockups/settings-clean.html). Which row is on which page: settingsPages.ts. A search box over the list
// finds rows on every page; Settings opens on the page used last; Disconnect all and quit has a bar of its own along
// the bottom.
import { CircleHelp, Contrast, Power, RefreshCw, Server, Settings2, Smartphone, SquareTerminal, type LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { FONT_SIZES, installedFonts, setFonts, TEXT_SIZES, type TextSize } from '../../fonts'
import { t } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import { THEMES } from '../../theme'
import { ConfirmDialog } from '../e/ConfirmDialog'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { Row } from '../e/Row'
import { SearchField } from '../e/SearchField'
import { Section } from '../e/Section'
import { ToggleRow } from '../e/ToggleRow'
import { Select } from '../jobs/Select'
import { clearDrafts, DRAFTS_CLEARED } from '../chat/draft'
import { setDictionary } from '../chat/dictionarySetting'
import { noted } from '../report/recent'
import { setNewTerminalWhere, type Where } from '../terminals/newTerminal'
import { setMonitorBar } from '../terminals/monitorBarSetting'
import { setRightClickPaste, setSelectToCopy } from '../terminals/xterm'
import { setSelectEverywhere } from './selectCopy'
import { canShowMenuBar, setMenuBar } from './menu/store'
import { SettingsCommunityRow } from '../community/CommunityRows'
import { openReport } from '../report/open'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { AboutDialog } from './About'
import { addServerWords, openAddServer } from './addServer'
import { AddServerRow } from './AddServerRow'
import { ExportDialog, ImportDialog } from './BackupFileDialog'
import { UpdateRow } from './UpdateRow'
import { TEST_APP } from './name'
import { checkUpdates } from './updates'
import { forgetProfiles, getProfiles } from './openLink'
import { PairPhoneDialog } from './PairPhoneDialog'
import { PaperAgentRow } from './PaperAgent'
import { PhonePage } from './PhonePage'
import { needsSignIn, setupUrl, university, type SetupStatus } from './setup'
import { lastPage, LAYOUT, PAGES, rememberPage, search, toTop, type Item, type PageId, type RowId } from './settingsPages'
import { ThemePicker } from './ThemePicker'
import { experimentsOf, fontsOf, type Experiments, type Preferences, type Profiles } from './types'

const ICONS: Record<PageId, LucideIcon> = {
  general: Contrast, clusters: Server, terminals: SquareTerminal, phone: Smartphone, updates: RefreshCw, help: CircleHelp,
  advanced: Settings2,
}

type Drawn = Item<ReactNode>
const words = (...parts: (string | undefined)[]) => parts.filter(Boolean).join(' ')

export function PreferencesDialog({ onClose, onExperimental, onDisconnectAndQuit, onReset }:
  { onClose: () => void; onExperimental: (e: Experiments) => void; onDisconnectAndQuit: () => void
    onReset?: (kind: 'reset' | 'uninstall') => void }) {
  const [inner, setInner] = useState<'' | 'phone' | 'about' | 'export' | 'import' | 'clearChats'>('')
  const toast = useToast()
  const goPage = useGo()  // the main window's pages (Settings has its own: go)
  const [prefs, setPrefs] = useState<Preferences | null>(null)
  const [found, setFound] = useState<Profiles | null>(null)
  const [setup, setSetup] = useState<SetupStatus | null>(null)
  const [page, setPage] = useState<PageId>(() => lastPage())
  const [query, setQuery] = useState('')
  const grid = useRef<HTMLDivElement>(null)
  const [fonts] = useState(() => installedFonts())  // the fixed-width fonts this computer has, looked for once
  useEffect(() => {
    call<SetupStatus>('setup.status').then(setSetup).catch(noted('Could not read the setup status'))
    call<Preferences>('preferences.get').then(setPrefs).catch((e: Error) => toast(t('app.settings.couldNotLoad', { error: e.message })))
    getProfiles().then(setFound)
  }, [toast])

  const save = (changes: Partial<Preferences>) => {
    if (prefs) setPrefs({ ...prefs, ...changes })
    call<Preferences>('preferences.set', changes).then((p) => {
      setPrefs(p)
      forgetProfiles()
      if ('chrome_profiles' in changes) getProfiles().then(setFound)  // on: Chrome's profiles; off: none
      if (Object.keys(changes).some((k) => k.startsWith('experimental_'))) onExperimental(experimentsOf(p))
      setSelectToCopy(p.select_to_copy)
      setRightClickPaste(p.right_click_paste)
      setSelectEverywhere(p.select_everywhere)
      setMonitorBar(p.monitor_bar)
      setNewTerminalWhere(p.new_terminal)
      setDictionary(p.dictionary)
      setMenuBar(!!p.menu_bar)
      setFonts(fontsOf(p))
    }).catch((e: Error) => toast(t('app.settings.couldNotSave', { error: e.message })))
  }
  // the kept chat lists (backend) and the chat boxes' unsent text (this window's storage); nothing else
  const clearChats = () => {
    try { clearDrafts() } catch { /* quiet: storage blocked, so no drafts were kept */ }
    window.dispatchEvent(new Event(DRAFTS_CLEARED))
    call('app.clear_chats').then(() => toast(t('app.settings.clearChatsDone')),
      (e: Error) => toast(t('app.settings.couldNotClearChats', { error: e.message })))
  }
  // to the top first, while the old page is still there to scroll (see toTop)
  const go = (p: PageId) => { toTop(grid.current); setQuery(''); setPage(p); rememberPage(p) }
  const find = (q: string) => { if (!!q.trim() !== !!query.trim()) toTop(grid.current); setQuery(q) }

  const body = () => {
    if (!prefs || !found) return <div className="grid h-40 place-items-center"><Spinner size={24} /></div>
    const profiles = found.profiles
    const current = profiles.find((p) => p.name.toLowerCase() === prefs.browser_profile.toLowerCase())?.name ?? ''
    const options: [string, string][] = [['', t('app.links.system')],
      ...profiles.map((p): [string, string] => [p.name, t('app.links.chrome', { profile: p.name })])]

    const toggle = (key: RowId, label: string, sub: string, checked: boolean, change: (on: boolean) => void): Drawn[] =>
      [{ key, words: words(label, sub), node: <ToggleRow key={key} label={label} sub={sub} checked={checked} onChange={change} /> }]
    const opens = (key: RowId, label: string, press: () => void, more: { sub?: string; danger?: boolean } = {}): Drawn[] =>
      [{ key, words: words(label, more.sub), node: <Row key={key} label={label} sub={more.sub} danger={more.danger} opens onPress={press} /> }]

    // a size to pick for terminals or code: the usual ones, and the one app.toml holds when it is not among them
    const size = (key: RowId, label: string, value: number, change: (n: number) => void): Drawn[] => {
      const sizes = FONT_SIZES.includes(value) ? FONT_SIZES : [...FONT_SIZES, value].sort((a, b) => a - b)
      return [{ key, words: words(label, t('app.settings.fonts')), node: <Row key={key} label={label}>
        <Select label={label} value={String(value)} options={sizes.map((n): [string, string] => [String(n), String(n)])}
          onChange={(v) => change(Number(v))} /></Row> }]
    }
    const families = [...new Set([...fonts, prefs.mono_font].filter(Boolean))]
    const rows: Record<RowId, () => Drawn[]> = {
      // 2026-12-12: the window's text in four sizes, and the font and sizes of terminals and code (fonts.ts)
      textSize: () => [{ key: 'textSize', words: words(t('app.settings.textSize'), t('app.settings.textSizeNote')),
        node: <Row key="textSize" label={t('app.settings.textSize')} sub={t('app.settings.textSizeNote')}>
          <Select label={t('app.settings.textSize')} value={prefs.text_size}
            options={TEXT_SIZES.map((s): [TextSize, string] => [s, t(`app.settings.textSizes.${s}`)])}
            onChange={(text_size) => save({ text_size })} /></Row> }],
      monoFont: () => [{ key: 'monoFont', words: words(t('app.settings.monoFont'), t('app.settings.monoFontNote')),
        node: <Row key="monoFont" label={t('app.settings.monoFont')} sub={t('app.settings.monoFontNote')}>
          <Select label={t('app.settings.monoFont')} value={prefs.mono_font}
            options={[['', t('app.settings.monoDefault')], ...families.map((f): [string, string] => [f, f])]}
            onChange={(mono_font) => save({ mono_font })} /></Row> }],
      terminalSize: () => size('terminalSize', t('app.settings.terminalSize'), prefs.terminal_font_size,
        (terminal_font_size) => save({ terminal_font_size })),
      codeSize: () => size('codeSize', t('app.settings.codeSize'), prefs.code_font_size, (code_font_size) => save({ code_font_size })),
      theme: () => [{ key: 'theme', words: words(t('app.settings.theme'), ...THEMES.map((th) => t(`app.settings.themes.${th.id}`))),
        node: <div key="theme" className="border-b border-line px-5 py-4">
          <ThemePicker value={prefs.appearance} onChange={(appearance) => save({ appearance })} /></div> }],
      clusters: () => (setup?.choices ?? []).map((c) => {
        const sub = university(c) && !c.name.includes(university(c)) ? university(c) : undefined
        return { key: `cluster-${c.id}`, words: words(c.name, sub, t('app.settings.clusters')),
          node: <ToggleRow key={c.id} label={c.name} sub={sub} checked={setup!.chosen.includes(c.id)}
            onChange={(on) => {
              const ids = setup!.choices.map((x) => x.id)
                .filter((id) => id === c.id ? on : setup!.chosen.includes(id))
              call<SetupStatus>('setup.choose', { ids }).then(async (s) => {
                setSetup(s)
                // just turned on and never signed in: its sign-in step, as in first-time setup
                const login = on ? await call<{ ssh?: { username?: string } }>('clusters.login', { cluster: c.id })
                  .catch(() => null) : null  // quiet: rpc.ts keeps the failed call
                if (on && needsSignIn(login)) location.replace(setupUrl(location.href, c.id))
                else location.reload()
              }).catch((e: Error) => toast(e.message))
            }} /> }
      }),
      // the same Add a server window as on the Clusters page, which opens there
      addServer: () => [{ key: 'addServer', words: addServerWords(),
        node: <AddServerRow key="addServer" onOpen={() => openAddServer(onClose, goPage)} /> }],
      // off (the default): links open in the system browser and HPC Hub doesn't look at Chrome at all
      chromeProfiles: () => toggle('chromeProfiles', t('app.settings.chromeProfiles'), t('app.settings.chromeProfilesNote'),
        prefs.chrome_profiles, (on) => save({ chrome_profiles: on })),
      linksDefault: () => !prefs.chrome_profiles ? [] : [
        { key: 'linksDefault', words: words(t('app.settings.linksDefault'), t('app.settings.linksNote')),
          node: <Row key="linksDefault" label={<span className="whitespace-nowrap">{t('app.settings.linksDefault')}</span>}>
            <Select label={t('app.settings.linksDefault')} value={current} options={options}
              onChange={(v) => save({ browser_profile: v })} disabled={!profiles.length} />
          </Row> },
        ...profiles.length ? [] : [{ key: 'noProfiles', words: words(t('app.settings.noProfiles'), t('app.settings.noProfilesNote')),
          node: <Row key="noProfiles" label={t('app.settings.noProfiles')} sub={t('app.settings.noProfilesNote')} /> }]],
      selectToCopy: () => toggle('selectToCopy', t('app.settings.selectToCopy'), t('app.settings.selectToCopyNote'),
        prefs.select_to_copy, (on) => save({ select_to_copy: on })),
      selectEverywhere: () => toggle('selectEverywhere', t('app.settings.selectEverywhere'),
        t('app.settings.selectEverywhereNote'), prefs.select_everywhere, (on) => save({ select_everywhere: on })),
      rightClickPaste: () => toggle('rightClickPaste', t('app.settings.rightClickPaste'), t('app.settings.rightClickPasteNote'),
        prefs.right_click_paste, (on) => save({ right_click_paste: on })),
      newTerminal: () => [{ key: 'newTerminal', words: words(t('app.settings.newTerminal'), t('app.settings.newTerminalNote')),
        node: <Row key="newTerminal" label={t('app.settings.newTerminal')} sub={t('app.settings.newTerminalNote')}>
          <Select label={t('app.settings.newTerminal')} value={prefs.new_terminal}
            options={[['node', t('app.settings.newTerminalNode')], ['login', t('app.settings.newTerminalLogin')]] as [Where, string][]}
            onChange={(w) => save({ new_terminal: w })} /></Row> }],
      monitorBar: () => toggle('monitorBar', t('app.settings.monitorBar'), t('app.settings.monitorBarNote'),
        prefs.monitor_bar, (on) => save({ monitor_bar: on })),
      lookUp: () => toggle('lookUp', t('app.settings.lookUp'), t('app.settings.lookUpNote'),
        prefs.dictionary, (on) => save({ dictionary: on })),
      pairPhone: () => opens('pairPhone', t('app.pairPhone.setUpTitle'), () => setInner('phone'), { sub: t('app.settings.phoneNote') }),
      checkUpdates: () => [{ key: 'checkUpdates', words: words(t('app.update.check'), t('app.settings.checkNow')),
        node: <UpdateRow key="checkUpdates" onOpen={onClose} /> }],
      beta: () => TEST_APP ? [] : toggle('beta', t('app.settings.beta'), t('app.settings.betaNote'), !!prefs.beta_updates, (on) => {
        save({ beta_updates: on })
        setTimeout(() => void checkUpdates(), 500)  // look now, on the new channel
      }),
      report: () => opens('report', t('app.about.report'), () => { onClose(); openReport({ kind: 'user' }) }),
      about: () => opens('about', t('app.settings.about'), () => setInner('about')),
      community: () => [{ key: 'community', words: words(t('app.community.section'), t('app.community.signIn'),
        t('app.community.signOut')), node: <SettingsCommunityRow key="community" /> }],
      // Windows and Linux only: a Mac always has its own menu bar at the top of the screen
      menuBar: () => !canShowMenuBar ? [] : toggle('menuBar', t('app.settings.menuBar'), t('app.settings.menuBarNote'),
        !!prefs.menu_bar, (on) => save({ menu_bar: on })),
      papers: () => toggle('papers', t('app.settings.papers.title'), t('app.settings.papersNote'),
        prefs.experimental_papers, (on) => save({ experimental_papers: on })),
      skills: () => toggle('skills', t('app.settings.skills'), t('app.settings.skillsNote'),
        prefs.experimental_skills, (on) => save({ experimental_skills: on })),
      schedules: () => toggle('schedules', t('app.settings.schedules'), t('app.settings.schedulesNote'),
        prefs.experimental_schedules, (on) => save({ experimental_schedules: on })),
      several: () => toggle('several', t('app.settings.several'), t('app.settings.severalNote'),
        !!prefs.experimental_several, (on) => save({ experimental_several: on })),
      paperAgent: () => !prefs.experimental_papers ? [] : [{ key: 'paperAgent',
        words: words(t('app.settings.papers.agent'), t('app.settings.papers.note')), node: <PaperAgentRow key="paperAgent" /> }],
      export: () => opens('export', t('app.backupFile.exportTitle'), () => setInner('export')),
      import: () => opens('import', t('app.backupFile.importTitle'), () => setInner('import')),
      clearChats: () => opens('clearChats', t('app.settings.clearChats'), () => setInner('clearChats'),
        { sub: t('app.settings.clearChatsNote'), danger: true }),
      reset: () => !onReset ? [] : opens('reset', t('app.settings.reset'), () => onReset('reset'),
        { sub: t('app.settings.resetNote'), danger: true }),
      uninstall: () => !onReset ? [] : opens('uninstall', t('app.settings.uninstall'), () => onReset('uninstall'),
        { sub: t('app.settings.uninstallNote'), danger: true }),
    }
    const notes: Partial<Record<(typeof LAYOUT)[number]['section'], string | undefined>> = {
      clusters: t('app.settings.clustersNote'),
      links: prefs.chrome_profiles ? t('app.settings.linksNote') : t('app.settings.linksOffNote'),
      tryEarly: t('app.settings.experimentalNote'),
      paperAgent: t('app.settings.papers.note'),
      backUp: t('app.settings.backUpNote'),
    }

    if (query.trim()) {
      const hits = search(query, LAYOUT.flatMap((s) => s.rows.map((r) => ({ page: s.page, items: rows[r]() }))))
      if (!hits.length) return <p className="px-5 pt-5 text-sm text-dim">{t('app.settings.noMatch')}</p>
      return hits.map((h) => (
        <Section key={h.page} title={t(PAGES.find((p) => p.id === h.page)!.title)}>{h.items.map((i) => i.node)}</Section>
      ))
    }
    // the Phone page is a card, the steps and what the phone gets (PhonePage); its one row is for search
    if (page === 'phone') return <PhonePage onSetUp={() => setInner('phone')} />
    return <>
      {page === 'advanced' && <p className="px-5 pt-5 text-sm text-dim">{t('app.settings.advancedNote')}</p>}
      {LAYOUT.filter((s) => s.page === page).map((s) => {
        const drawn = s.rows.flatMap((r) => rows[r]())
        return drawn.length ? <Section key={s.section} title={t(s.title)} note={notes[s.section]}>
          {drawn.map((i) => i.node)}</Section> : null
      })}
    </>
  }

  const searching = !!query.trim()
  return (
    <EDialog title={t('app.settings.title')} onClose={onClose} width={780}
      footer={<div className="flex items-center justify-end gap-3 px-5 py-2.5">
        <p className="min-w-0 flex-1 text-sm text-dim max-[700px]:hidden">{t('app.settings.quitNote')}</p>
        <EButton small kind="quiet" icon={Power} onClick={onDisconnectAndQuit}
          className="border border-bad text-bad">{t('app.settings.disconnectQuit')}</EButton>
      </div>}>
      <div ref={grid} className="grid min-h-[470px] min-[700px]:grid-cols-[200px_minmax(0,1fr)]">
        <nav aria-label={t('app.settings.title')} className="flex flex-col gap-0.5 self-start p-2
          max-[700px]:flex-row max-[700px]:flex-wrap max-[700px]:border-b max-[700px]:border-line
          min-[700px]:sticky min-[700px]:top-0">
          <div className="mb-1.5 max-[700px]:w-full">
            <SearchField value={query} onChange={find} placeholder={t('app.settings.search')} />
          </div>
          {PAGES.map((p) => {
            const Icon = ICONS[p.id]
            const on = !searching && page === p.id
            return (
              <button key={p.id} type="button" aria-current={on ? 'page' : undefined} onClick={() => go(p.id)}
                className={`flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-left hover:bg-hover active:bg-pressed
                  ${on ? 'bg-soft font-semibold' : ''}`}>
                <Icon size={16} className="shrink-0 text-dim" />{t(p.title)}
              </button>
            )
          })}
        </nav>
        <div className="min-w-0 border-line pb-3 min-[700px]:border-l">{body()}</div>
      </div>
      {inner === 'phone' && <PairPhoneDialog onClose={() => setInner('')} />}
      {inner === 'about' && <AboutDialog onClose={() => setInner('')} />}
      {inner === 'export' && <ExportDialog onClose={() => setInner('')} />}
      {inner === 'import' && <ImportDialog onClose={() => setInner('')} />}
      {inner === 'clearChats' && <ConfirmDialog title={t('app.settings.clearChatsAsk')}
        text={<p>{t('app.settings.clearChatsText')}</p>} keep={t('common.cancel')} confirm={t('app.settings.clearChatsAct')}
        danger onConfirm={clearChats} onClose={() => setInner('')} />}
    </EDialog>
  )
}
