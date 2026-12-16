// The app's commands, in one list: each one's name, its shortcut per system, when it is grey, what it does. The menu
// (the optional menu bar on Windows and Linux, the Mac's own menu bar), the key listener and the Keyboard shortcuts
// window all read this list, so they never disagree (2026-12-02 mockup hpc-hub-review/mockups/app-menu.html, the owner: "please
// implement everything we talk about").
import { t, type TextKey } from '../../../i18n'
import { THEMES, type Appearance } from '../../../theme'
import type { Page } from '../pages'
import { storeBuild } from '../storeBuild'
import type { UpdateState } from '../updates'
import { accelerator, keyParts, keyText, matches, OS, specFor, type KeyLike, type Keys, type Os, type Spec } from './keys'

/** What the menu needs to know to grey, tick and name its items. */
export type MenuContext = {
  os: Os
  page: Page
  sidebar: boolean
  monitorBar: boolean
  appearance: Appearance
  update: UpdateState
  papers: boolean  // Papers is on in Settings (experimental): it joins Go
  menuBar: boolean  // the menu bar is on screen (Settings > Advanced > Menu bar): a lone Alt tap goes to it
}

/** What the commands do, given by the app (AppKeys.tsx). */
export type Actions = {
  go: (page: Page) => void
  newTerminal: () => void
  startAgent: () => void
  newProject: () => void
  computeNode: () => void
  exportFile: () => void
  importFile: () => void
  settings: () => void
  disconnectQuit: () => void
  quit: () => void
  /** The page's own key, sent to it as if pressed (Find, Go to file, Terminal panel, a terminal's copy and paste). */
  pageKey: (spec: Spec, terminal?: boolean) => void
  /** Text editing where you type: undo, redo, cut, copy, paste, select all. */
  edit: (what: 'undo' | 'redo' | 'cut' | 'copy' | 'paste' | 'selectAll') => void
  toggleSidebar: () => void
  monitorBar: (on: boolean) => void
  theme: (a: Appearance) => void
  zoom: (step: 1 | -1 | 0) => void
  fullScreen: () => void
  docs: () => void
  shortcuts: () => void
  report: () => void
  reload: () => void
  reset: (kind: 'reset' | 'uninstall') => void
  update: () => void
  source: () => void
  about: () => void
}

/** Who answers the keys. app: the app's key listener. page: the page itself (the menu sends it the key). system: the
 *  web view (text editing; the menu does it the same way). */
type Owner = 'app' | 'page' | 'system'

export type Group = 'general' | 'pagesView' | 'terminals' | 'agentChats' | 'code' | 'files' | 'readers' | 'papers'
export const GROUP_ORDER: Group[] = ['general', 'pagesView', 'terminals', 'agentChats', 'code', 'files', 'readers',
  'papers']

export type Command = {
  id: string
  label?: TextKey  // its name in the menu on Windows and Linux
  mac?: TextKey  // its name in the Mac's menu bar (Title Case), when the Mac shows it
  text?: (c: MenuContext) => string  // a name that changes (the update line, Hide or Show Sidebar)
  keys?: Keys
  also?: Keys[]  // more keys that do it too, not shown (Ctrl+Shift+= zooms in as Ctrl+= does)
  owner?: Owner  // 'app' when not given
  terminal?: boolean  // its keys work in a terminal too (else the terminal gets them, for its program)
  always?: boolean  // its keys work while a window (dialog) is open
  off?: (c: MenuContext) => boolean  // grey
  hidden?: (c: MenuContext) => boolean  // not in the menu at all
  checked?: (c: MenuContext) => boolean
  radio?: boolean  // one of a set (a page, a theme): a dot, not a tick
  danger?: boolean
  strong?: (c: MenuContext) => boolean
  // the Keyboard shortcuts window: its group, its name there (else the menu's), a line under it, which systems
  group?: Group
  short?: TextKey
  note?: (c: MenuContext) => string
  only?: Os[]
  run?: (a: Actions, c: MenuContext) => void
}

const has = (pages: Page[]) => (c: MenuContext) => !pages.includes(c.page)
const findPages: Page[] = ['agents', 'code', 'terminals']
const terminalPages: Page[] = ['terminals', 'code']
const updateReady = (u: UpdateState) =>
  (u.kind === 'available' || u.kind === 'downloading' || u.kind === 'installing') && u.version ? u.version : ''

/** The pages in Go, with Ctrl+1 to Ctrl+8 (the sidebar's order); Papers, when on, has no key. */
export const GO_PAGES: { page: Page; label: TextKey; key?: string; experiment?: true }[] = [
  { page: 'clusters', label: 'app.sidebar.pages.clusters', key: '1' },
  { page: 'projects', label: 'app.sidebar.pages.projects', key: '2' },
  { page: 'terminals', label: 'app.sidebar.pages.terminals', key: '3' },
  { page: 'code', label: 'app.sidebar.pages.code', key: '4' },
  { page: 'agents', label: 'app.sidebar.pages.agents', key: '5' },
  { page: 'latex', label: 'app.sidebar.pages.papers', experiment: true },
  { page: 'jobs', label: 'app.sidebar.pages.jobs', key: '6' },
  { page: 'usage', label: 'app.sidebar.pages.usage', key: '7' },
  { page: 'files', label: 'app.sidebar.pages.files', key: '8' },
]

const THEME_WORDS: Record<Appearance, TextKey> = {
  system: 'app.settings.themes.system', light: 'app.settings.themes.light', dark: 'app.settings.themes.dark',
  charcoal: 'app.settings.themes.charcoal', daylight: 'app.settings.themes.daylight',
  frost: 'app.settings.themes.frost', dusk: 'app.settings.themes.dusk', sand: 'app.settings.themes.sand',
}

export const COMMANDS: Command[] = [
  // File
  { id: 'file.newTerminal', label: 'app.menu.newTerminal', mac: 'app.menu.mac.newTerminal', keys: 'mod+shift+t',
    terminal: true, group: 'terminals', short: 'app.menu.short.newTerminal', run: (a) => a.newTerminal() },
  { id: 'file.startAgent', label: 'app.menu.startAgent', mac: 'app.menu.mac.startAgent', run: (a) => a.startAgent() },
  { id: 'file.newProject', label: 'app.menu.newProject', mac: 'app.menu.mac.newProject', run: (a) => a.newProject() },
  { id: 'file.computeNode', label: 'app.menu.computeNode', mac: 'app.menu.mac.computeNode',
    run: (a) => a.computeNode() },
  { id: 'file.export', label: 'app.menu.export', mac: 'app.menu.mac.export', run: (a) => a.exportFile() },
  { id: 'file.import', label: 'app.menu.import', mac: 'app.menu.mac.import', run: (a) => a.importFile() },
  { id: 'app.settings', label: 'app.menu.settings', mac: 'app.menu.mac.settings', keys: 'mod+,', group: 'general',
    short: 'app.menu.short.settings', run: (a) => a.settings() },
  { id: 'app.disconnectQuit', label: 'app.menu.disconnectQuit', mac: 'app.menu.mac.disconnectQuit',
    run: (a) => a.disconnectQuit() },
  { id: 'app.quit', label: 'app.menu.quit', mac: 'app.menu.mac.quit', keys: 'mod+q', always: true, group: 'general',
    short: 'app.menu.short.quit', run: (a) => a.quit() },

  // Edit: the web view answers these keys itself; the Mac's menu has its own items for them
  { id: 'edit.undo', label: 'app.menu.undo', keys: 'mod+z', owner: 'system', run: (a) => a.edit('undo') },
  { id: 'edit.redo', label: 'app.menu.redo', keys: { windows: 'mod+y', linux: 'mod+shift+z', macos: 'mod+shift+z' },
    owner: 'system', run: (a) => a.edit('redo') },
  { id: 'edit.cut', label: 'app.menu.cut', keys: 'mod+x', owner: 'system', run: (a) => a.edit('cut') },
  { id: 'edit.copy', label: 'app.menu.copy', keys: 'mod+c', owner: 'system', run: (a) => a.edit('copy') },
  { id: 'edit.paste', label: 'app.menu.paste', keys: 'mod+v', owner: 'system', run: (a) => a.edit('paste') },
  { id: 'edit.selectAll', label: 'app.menu.selectAll', keys: 'mod+a', owner: 'system',
    run: (a) => a.edit('selectAll') },
  { id: 'edit.termCopy', label: 'app.menu.termCopy',
    keys: { windows: 'ctrl+shift+c', linux: 'ctrl+shift+c', macos: 'mod+c' }, owner: 'page', off: has(terminalPages),
    group: 'terminals', short: 'app.menu.short.copy', note: () => t('app.menu.short.copyNote'),
    run: (a) => a.pageKey('ctrl+shift+c', true) },
  { id: 'edit.termPaste', label: 'app.menu.termPaste',
    keys: { windows: 'ctrl+shift+v', linux: 'ctrl+shift+v', macos: 'mod+v' }, owner: 'page', off: has(terminalPages),
    group: 'terminals', short: 'app.menu.short.paste', run: (a) => a.pageKey('ctrl+shift+v', true) },
  { id: 'edit.find', label: 'app.menu.find', mac: 'app.menu.mac.find', keys: 'mod+f', owner: 'page',
    off: has(findPages), run: (a) => a.pageKey('mod+f') },

  // View
  { id: 'view.sidebar', label: 'app.menu.sidebar',
    text: (c) => c.os === 'macos' ? t(c.sidebar ? 'app.menu.mac.hideSidebar' : 'app.menu.mac.showSidebar')
      : t('app.menu.sidebar'),
    mac: 'app.menu.mac.hideSidebar', keys: { windows: 'mod+shift+b', linux: 'mod+shift+b', macos: 'ctrl+mod+s' },
    terminal: true, checked: (c) => c.sidebar, group: 'pagesView', short: 'app.menu.short.sidebar',
    run: (a) => a.toggleSidebar() },
  { id: 'view.terminalPanel', label: 'app.menu.terminalPanel', mac: 'app.menu.mac.terminalPanel', keys: 'ctrl+`',
    owner: 'page', off: has(['code']), group: 'code', short: 'app.menu.short.terminalPanel',
    run: (a) => a.pageKey('ctrl+`') },
  { id: 'view.monitorBar', label: 'app.menu.monitorBar', mac: 'app.menu.mac.monitorBar', checked: (c) => c.monitorBar,
    run: (a, c) => a.monitorBar(!c.monitorBar) },
  ...THEMES.map((th): Command => ({
    id: `view.theme.${th.id}`, label: THEME_WORDS[th.id], mac: THEME_WORDS[th.id], radio: true,
    checked: (c) => c.appearance === th.id, run: (a) => a.theme(th.id),
  })),
  { id: 'view.zoomIn', label: 'app.menu.zoomIn', mac: 'app.menu.mac.zoomIn', keys: 'mod+=', also: ['mod+shift+='],
    terminal: true, always: true, group: 'pagesView', short: 'app.menu.short.zoomIn', run: (a) => a.zoom(1) },
  { id: 'view.zoomOut', label: 'app.menu.zoomOut', mac: 'app.menu.mac.zoomOut', keys: 'mod+-', terminal: true,
    always: true, group: 'pagesView', short: 'app.menu.short.zoomOut', run: (a) => a.zoom(-1) },
  { id: 'view.actualSize', label: 'app.menu.actualSize', mac: 'app.menu.mac.actualSize', keys: 'mod+0',
    terminal: true, always: true, group: 'pagesView', short: 'app.menu.short.actualSize', run: (a) => a.zoom(0) },
  // on a Mac it is the system's own Enter Full Screen (⌃⌘F)
  { id: 'view.fullScreen', label: 'app.menu.fullScreen', keys: { windows: 'f11', linux: 'f11', macos: 'ctrl+mod+f' },
    terminal: true, always: true, group: 'pagesView', short: 'app.menu.short.fullScreen',
    run: (a) => a.fullScreen() },

  // Go
  ...GO_PAGES.map((g): Command => ({
    id: `go.${g.page}`, label: g.label, mac: g.label, keys: g.key ? `mod+${g.key}` : undefined, terminal: true,
    radio: true, checked: (c) => c.page === g.page, hidden: g.experiment ? (c) => !c.papers : undefined,
    run: (a) => a.go(g.page),
  })),
  { id: 'go.file', label: 'app.menu.goToFile', mac: 'app.menu.mac.goToFile', keys: 'mod+p', owner: 'page',
    off: has(['code']), group: 'code', short: 'app.menu.short.goToFile', run: (a) => a.pageKey('mod+p') },

  // Help
  { id: 'help.docs', label: 'app.menu.docs', mac: 'app.menu.mac.docs',
    keys: { windows: 'f1', linux: 'f1', macos: 'mod+shift+/' }, terminal: true, group: 'general',
    short: 'app.menu.short.docs', run: (a) => a.docs() },
  { id: 'help.shortcuts', label: 'app.menu.shortcuts', mac: 'app.menu.mac.shortcuts', keys: 'mod+/', group: 'general',
    short: 'app.menu.short.shortcuts', run: (a) => a.shortcuts() },
  { id: 'help.report', label: 'app.menu.report', mac: 'app.menu.mac.report', run: (a) => a.report() },
  { id: 'help.reload', label: 'app.menu.reload', mac: 'app.menu.mac.reload', run: (a) => a.reload() },
  { id: 'help.reset', label: 'app.menu.reset', mac: 'app.menu.mac.reset', danger: true, run: (a) => a.reset('reset') },
  { id: 'help.uninstall', label: 'app.menu.uninstall', mac: 'app.menu.mac.uninstall', danger: true,
    run: (a) => a.reset('uninstall') },
  { id: 'help.update', label: 'app.menu.checkUpdates', mac: 'app.menu.mac.checkUpdates',
    text: (c) => {
      const v = updateReady(c.update)
      return c.os === 'macos'
        ? (v ? t('app.menu.mac.restartUpdate', { version: v }) : t('app.menu.mac.checkUpdates'))
        : (v ? t('app.menu.restartUpdate', { version: v }) : t('app.menu.checkUpdates'))
    },
    strong: (c) => !!updateReady(c.update), run: (a) => a.update(),
    hidden: () => storeBuild() },  // the Store build: the Store updates it
  { id: 'help.source', label: 'app.menu.source', mac: 'app.menu.mac.source', run: (a) => a.source() },
  { id: 'help.about', label: 'app.menu.about', mac: 'app.menu.mac.about', run: (a) => a.about() },

  // Only in the Keyboard shortcuts window: keys the pages answer themselves
  { id: 'keys.openMenu', keys: 'alt', group: 'general', short: 'app.menu.short.openMenu', only: ['windows', 'linux'],
    hidden: (c) => !c.menuBar,
    note: () => t('app.menu.short.openMenuNote') },
  { id: 'keys.goTo', keys: 'mod+digits', group: 'pagesView', short: 'app.menu.short.goTo',
    note: () => t('app.menu.short.goToNote', { pages: GO_PAGES.filter((g) => g.key).map((g) => t(g.label)).join(', ') }) },
  { id: 'keys.pasteImage', keys: 'ctrl+v', owner: 'page', group: 'terminals', short: 'app.menu.short.pasteImage',
    note: () => t('app.menu.short.pasteImageNote') },
  { id: 'keys.findChat', keys: 'mod+f', owner: 'page', group: 'agentChats', short: 'app.menu.short.findChat' },
  { id: 'keys.background', keys: 'ctrl+b', owner: 'page', group: 'agentChats', short: 'app.menu.short.background',
    note: () => t('app.menu.short.backgroundNote') },
  { id: 'keys.codeSave', keys: 'mod+s', owner: 'page', group: 'code', short: 'app.menu.short.save' },
  { id: 'keys.codeFind', keys: 'mod+f', owner: 'page', group: 'code', short: 'app.menu.short.find' },
  { id: 'keys.pasteFiles', keys: 'mod+v', owner: 'page', group: 'files', short: 'app.menu.short.pasteFiles' },
  { id: 'keys.pickSeveral', keys: 'mod+click', owner: 'page', group: 'files', short: 'app.menu.short.pickSeveral' },
  { id: 'keys.pickRange', keys: 'shift+click', owner: 'page', group: 'files', short: 'app.menu.short.pickRange' },
  { id: 'keys.readerFind', keys: 'mod+f', owner: 'page', group: 'readers', short: 'app.menu.short.find' },
  { id: 'keys.bigger', keys: 'mod+=', owner: 'page', group: 'readers', short: 'app.menu.short.bigger' },
  { id: 'keys.smaller', keys: 'mod+-', owner: 'page', group: 'readers', short: 'app.menu.short.smaller' },
  { id: 'keys.focusView', keys: 'f', owner: 'page', group: 'readers', short: 'app.menu.short.focusView' },
  { id: 'keys.paperSave', keys: 'mod+s', owner: 'page', group: 'papers', short: 'app.menu.short.save' },
  { id: 'keys.paperBuild', keys: 'mod+enter', owner: 'page', group: 'papers', short: 'app.menu.short.build' },
  { id: 'keys.paperLine', keys: 'mod+j', owner: 'page', group: 'papers', short: 'app.menu.short.showLine' },
]

const BY_ID = new Map(COMMANDS.map((c) => [c.id, c]))
export const command = (id: string): Command | undefined => BY_ID.get(id)

/** The app's own command for this key, if any (not a page's, nor the web view's text editing). In a terminal only
 *  those that work there (terminal: true). */
export function commandFor(e: KeyLike, terminal: boolean, os: Os = OS): Command | undefined {
  return COMMANDS.find((c) => (c.owner ?? 'app') === 'app' && c.run && (!terminal || c.terminal)
    && [c.keys, ...(c.also ?? [])].some((k) => matches(specFor(k, os), e, os)))
}

/** The menus, by command id. '-' is a line between items; { sub } opens one more level; { native } is one of the
 *  Mac's own items (its name comes from macOS). */
export type Node = string | '-' | { sub: TextKey; mac?: TextKey; items: Node[]; role?: 'window' | 'help' }
  | { native: Native }
export type Native = 'services' | 'hide' | 'hide_others' | 'show_all' | 'undo' | 'redo' | 'cut' | 'copy' | 'paste'
  | 'select_all' | 'close_window' | 'minimize' | 'zoom' | 'fullscreen' | 'bring_all_to_front'

const THEME_IDS = THEMES.map((th) => `view.theme.${th.id}`)
const GO_IDS = GO_PAGES.map((g) => `go.${g.page}`)

/** Windows and Linux: the menu bar. */
export const WIN_MENU: Node[] = [
  { sub: 'app.menu.file', items: ['file.newTerminal', 'file.startAgent', 'file.newProject', 'file.computeNode', '-',
    'file.export', 'file.import', '-', 'app.settings', '-', 'app.disconnectQuit', 'app.quit'] },
  { sub: 'app.menu.edit', items: ['edit.undo', 'edit.redo', '-', 'edit.cut', 'edit.copy', 'edit.paste',
    'edit.selectAll', '-', 'edit.termCopy', 'edit.termPaste', '-', 'edit.find'] },
  { sub: 'app.menu.view', items: ['view.sidebar', 'view.terminalPanel', 'view.monitorBar', '-',
    { sub: 'app.menu.theme', items: THEME_IDS }, '-', 'view.zoomIn', 'view.zoomOut', 'view.actualSize', '-',
    'view.fullScreen'] },
  { sub: 'app.menu.go', items: [...GO_IDS, '-', 'go.file'] },
  { sub: 'app.menu.help', items: ['help.docs', 'help.shortcuts', '-', 'help.report',
    { sub: 'app.menu.troubleshooting', items: ['help.reload', '-', 'help.reset', 'help.uninstall'] }, '-',
    'help.update', '-', 'help.source', 'help.about'] },
]

/** macOS: the menu bar (Apple's names, in Title Case; the first menu is named after the app). */
export const MAC_MENU: Node[] = [
  { sub: 'app.name', items: ['help.about', 'help.update', '-', 'app.settings', '-', { native: 'services' }, '-',
    { native: 'hide' }, { native: 'hide_others' }, { native: 'show_all' }, '-', 'app.disconnectQuit', 'app.quit'] },
  { sub: 'app.menu.file', items: ['file.newTerminal', 'file.startAgent', 'file.newProject', 'file.computeNode', '-',
    'file.export', 'file.import', '-', { native: 'close_window' }] },
  { sub: 'app.menu.edit', items: [{ native: 'undo' }, { native: 'redo' }, '-', { native: 'cut' }, { native: 'copy' },
    { native: 'paste' }, { native: 'select_all' }, '-', 'edit.find'] },
  { sub: 'app.menu.view', items: ['view.sidebar', 'view.terminalPanel', 'view.monitorBar', '-',
    { sub: 'app.menu.theme', mac: 'app.menu.mac.theme', items: THEME_IDS }, '-', 'view.actualSize', 'view.zoomIn',
    'view.zoomOut', '-', { native: 'fullscreen' }] },
  { sub: 'app.menu.go', items: [...GO_IDS, '-', 'go.file'] },
  { sub: 'app.menu.window', role: 'window', items: [{ native: 'minimize' }, { native: 'zoom' }, '-',
    { native: 'bring_all_to_front' }] },
  { sub: 'app.menu.help', role: 'help', items: ['help.docs', 'help.shortcuts', '-', 'help.report',
    { sub: 'app.menu.troubleshooting', mac: 'app.menu.mac.troubleshooting',
      items: ['help.reload', '-', 'help.reset', 'help.uninstall'] }, '-', 'help.source'] },
]

/** A row of the menu bar (its menus, their items), ready to draw. */
export type Row = { kind: 'sep' } | {
  kind: 'item'; id: string; label: string; keys: string; off: boolean; checked?: boolean; radio?: boolean
  danger?: boolean; strong?: boolean; sub?: Row[]
}

export const labelOf = (cmd: Command, c: MenuContext) =>
  cmd.text ? cmd.text(c) : t((c.os === 'macos' ? cmd.mac ?? cmd.label : cmd.label) ?? cmd.short!)

/** Drops lines at the ends and doubled lines (left by hidden items). */
function tidy<T extends { kind: string }>(rows: T[], line: string): T[] {
  const out: T[] = []
  for (const r of rows) {
    if (r.kind === line && (!out.length || out[out.length - 1].kind === line)) continue
    out.push(r)
  }
  while (out.length && out[out.length - 1].kind === line) out.pop()
  return out
}

/** The menu bar for this moment: names, keys, grey items and ticks. */
export function menuRows(c: MenuContext, nodes: Node[] = WIN_MENU): Row[] {
  // the bar's own names and ticks even on a Mac (the browser demo there); only the keys are the Mac's
  const w: MenuContext = c.os === 'macos' ? { ...c, os: 'linux' } : c
  const rows = nodes.flatMap((n): Row[] => {
    if (n === '-') return [{ kind: 'sep' }]
    if (typeof n === 'object' && 'native' in n) return []
    if (typeof n === 'object') {
      return [{ kind: 'item', id: n.sub, label: t(n.sub), keys: '', off: false, sub: menuRows(c, n.items) }]
    }
    const cmd = BY_ID.get(n)
    if (!cmd || cmd.hidden?.(w)) return []
    const checkable = cmd.checked ? { checked: cmd.checked(w), radio: !!cmd.radio } : {}
    return [{ kind: 'item', id: cmd.id, label: labelOf(cmd, w), keys: keyText(cmd.keys, c.os), off: !!cmd.off?.(w),
      ...checkable, ...(cmd.danger ? { danger: true } : {}), ...(cmd.strong?.(w) ? { strong: true } : {}) }]
  })
  return tidy(rows, 'sep')
}

/** One item of the Mac's menu bar, as the Rust side builds it (src-tauri/src/app_menu.rs). */
export type NativeItem =
  | { kind: 'command'; id: string; text: string; accel?: string; enabled: boolean; checked?: boolean }
  | { kind: 'native'; native: Native }
  | { kind: 'separator' }
  | { kind: 'submenu'; text: string; role?: 'window' | 'help'; items: NativeItem[] }

/** The Mac's menu bar for this moment. */
export function macMenu(c: MenuContext, nodes: Node[] = MAC_MENU): NativeItem[] {
  const items = nodes.flatMap((n): NativeItem[] => {
    if (n === '-') return [{ kind: 'separator' }]
    if (typeof n === 'object' && 'native' in n) return [{ kind: 'native', native: n.native }]
    if (typeof n === 'object') {
      return [{ kind: 'submenu', text: t(n.mac ?? n.sub), ...(n.role ? { role: n.role } : {}),
        items: macMenu(c, n.items) }]
    }
    const cmd = BY_ID.get(n)
    if (!cmd || cmd.hidden?.(c)) return []
    const accel = accelerator(specFor(cmd.keys, 'macos'))
    // Sidebar is Hide or Show Sidebar on a Mac, no tick
    const checked = cmd.checked && cmd.id !== 'view.sidebar' ? { checked: cmd.checked(c) } : {}
    return [{ kind: 'command', id: cmd.id, text: labelOf(cmd, c), ...(accel ? { accel } : {}), enabled: !cmd.off?.(c),
      ...checked }]
  })
  return tidy(items, 'separator')
}

/** The order of the rows in the Keyboard shortcuts window (each command's group says where it goes). */
export const SHORTCUT_ORDER = [
  'keys.openMenu', 'app.settings', 'help.shortcuts', 'help.docs', 'app.quit',
  'keys.goTo', 'view.sidebar', 'view.zoomIn', 'view.zoomOut', 'view.actualSize', 'view.fullScreen',
  'file.newTerminal', 'edit.termCopy', 'edit.termPaste', 'keys.pasteImage',
  'keys.findChat', 'keys.background',
  'go.file', 'keys.codeSave', 'keys.codeFind', 'view.terminalPanel',
  'keys.pasteFiles', 'keys.pickSeveral', 'keys.pickRange',
  'keys.readerFind', 'keys.bigger', 'keys.smaller', 'keys.focusView',
  'keys.paperSave', 'keys.paperBuild', 'keys.paperLine',
]

/** A row of the Keyboard shortcuts window. */
export type ShortcutRow = { id: string; label: string; keys: string[]; note: string }

/** The Keyboard shortcuts window: each group, its rows, on this system. */
export function shortcutGroups(c: MenuContext): { group: Group; title: string; rows: ShortcutRow[] }[] {
  const at = (id: string) => { const i = SHORTCUT_ORDER.indexOf(id); return i < 0 ? SHORTCUT_ORDER.length : i }
  return GROUP_ORDER.map((group) => ({
    group,
    title: t(`app.menu.groups.${group}`),
    rows: COMMANDS.filter((cmd) => cmd.group === group && (!cmd.only || cmd.only.includes(c.os)) && !cmd.hidden?.(c)
      && specFor(cmd.keys, c.os))
      .sort((a, b) => at(a.id) - at(b.id))
      .map((cmd) => ({ id: cmd.id, label: t((cmd.short ?? cmd.label)!),
        keys: keyParts(specFor(cmd.keys, c.os), c.os), note: cmd.note?.(c) ?? '' })),
  })).filter((g) => g.rows.length)
}

/** The rows whose name, note or group has the words searched for. */
export function searchShortcuts(groups: ReturnType<typeof shortcutGroups>, query: string) {
  const q = query.trim().toLowerCase()
  if (!q) return groups
  return groups.map((g) => ({ ...g, rows: g.title.toLowerCase().includes(q) ? g.rows
    : g.rows.filter((r) => r.label.toLowerCase().includes(q) || r.note.toLowerCase().includes(q)) }))
    .filter((g) => g.rows.length)
}
