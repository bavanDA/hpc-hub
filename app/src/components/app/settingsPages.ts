// Settings' pages (2026-12-02, the owner's cleaner Settings, hpc-hub-review/mockups/settings-clean.html): one long list
// of 12 sections became 6 short pages with a list on the left. Which row sits on which page and under which heading
// is here, so the placement is in one place and tested (settingsPages.test.ts); Preferences.tsx draws each row.
import type { TextKey } from '../../i18n'

export type PageId = 'general' | 'clusters' | 'terminals' | 'phone' | 'updates' | 'help' | 'advanced'

export const PAGES: { id: PageId; title: TextKey }[] = [
  { id: 'general', title: 'app.settings.pages.general' },
  { id: 'clusters', title: 'app.settings.pages.clusters' },  // its own page (owner, 2026-12-02)
  { id: 'terminals', title: 'app.settings.pages.terminals' },
  { id: 'phone', title: 'app.settings.pages.phone' },
  { id: 'updates', title: 'app.settings.pages.updates' },
  { id: 'help', title: 'app.settings.pages.help' },  // apart from Updates (owner, 2026-12-02)
  { id: 'advanced', title: 'app.settings.pages.advanced' },
]

/** Every setting, by name. A row may draw as none (the menu bar on a Mac, Reset without a way to reset), or as
 *  several (one switch per cluster). */
export type RowId = 'theme' | 'textSize' | 'clusters' | 'addServer' | 'vpnOnly' | 'chromeProfiles' | 'linksDefault'
  | 'selectToCopy' | 'selectEverywhere' | 'rightClickPaste' | 'monoFont' | 'terminalSize' | 'codeSize' | 'monitorBar' | 'lookUp'
  | 'pairPhone'
  | 'checkUpdates' | 'beta' | 'report' | 'about' | 'community'
  | 'menuBar' | 'papers' | 'skills' | 'schedules' | 'paperAgent' | 'export' | 'import' | 'reset'
  | 'uninstall'

export type SectionId = 'theme' | 'text' | 'clusters' | 'servers' | 'vpnOnly' | 'links' | 'copyPaste' | 'fonts' | 'terminals' | 'chats' | 'phone'
  | 'updates' | 'help' | 'community' | 'window' | 'tryEarly' | 'paperAgent' | 'backUp' | 'startOver'

/** The pages' headings, in order, and the rows under each. */
export const LAYOUT: { page: PageId; section: SectionId; title: TextKey; rows: RowId[] }[] = [
  { page: 'general', section: 'theme', title: 'app.settings.theme', rows: ['theme'] },
  // 2026-12-12: the text size of menus, lists, tabs and dialogs; terminals and code have their own (Fonts)
  { page: 'general', section: 'text', title: 'app.settings.text', rows: ['textSize'] },
  { page: 'clusters', section: 'clusters', title: 'app.settings.clusters', rows: ['clusters'] },
  // 2026-12-15, owner: Add a server here too, as at the bottom of the Clusters page
  { page: 'clusters', section: 'servers', title: 'app.settings.servers', rows: ['addServer'] },
  // 2026-12-15, owner: VPN only on HPC Hub's own VPN (no administrator) or on the computer's
  { page: 'clusters', section: 'vpnOnly', title: 'app.settings.vpnOnly.title', rows: ['vpnOnly'] },
  { page: 'terminals', section: 'copyPaste', title: 'app.settings.copyPaste',
    rows: ['selectToCopy', 'selectEverywhere', 'rightClickPaste'] },
  { page: 'terminals', section: 'fonts', title: 'app.settings.fonts', rows: ['monoFont', 'terminalSize', 'codeSize'] },
  { page: 'terminals', section: 'terminals', title: 'app.settings.terminals', rows: ['monitorBar'] },
  { page: 'terminals', section: 'chats', title: 'app.settings.chats', rows: ['lookUp'] },
  { page: 'phone', section: 'phone', title: 'app.settings.phone', rows: ['pairPhone'] },
  { page: 'updates', section: 'updates', title: 'app.settings.updates', rows: ['checkUpdates', 'beta'] },
  { page: 'help', section: 'help', title: 'app.settings.help', rows: ['report', 'about'] },
  { page: 'help', section: 'community', title: 'app.community.section', rows: ['community'] },
  { page: 'advanced', section: 'window', title: 'app.settings.window', rows: ['menuBar'] },
  { page: 'advanced', section: 'tryEarly', title: 'app.settings.tryEarly', rows: ['papers', 'skills', 'schedules'] },
  { page: 'advanced', section: 'paperAgent', title: 'app.settings.papers.title', rows: ['paperAgent'] },
  // the Chrome profile picker: few want it, and it looks at Chrome (owner, 2026-12-02: "it should be in advanced")
  { page: 'advanced', section: 'links', title: 'app.settings.links', rows: ['chromeProfiles', 'linksDefault'] },
  { page: 'advanced', section: 'backUp', title: 'app.settings.backUp', rows: ['export', 'import'] },
  { page: 'advanced', section: 'startOver', title: 'app.settings.startOver', rows: ['reset', 'uninstall'] },
]

/** The page a row is on. */
export const pageOf = (row: RowId): PageId | undefined => LAYOUT.find((s) => s.rows.includes(row))?.page

/** A drawn row: what search looks in (its label and note, as shown) and what to draw. */
export type Item<N> = { key: string; words: string; node: N }

/** The rows whose words have every word of the query in them (case does not matter), by page, in the pages' order;
 *  pages with none are left out. */
export function search<N>(query: string, rows: { page: PageId; items: Item<N>[] }[]): { page: PageId; items: Item<N>[] }[] {
  const want = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!want.length) return []
  const hit = (i: Item<N>) => { const w = i.words.toLowerCase(); return want.every((q) => w.includes(q)) }
  return PAGES.map(({ id }) => ({ page: id, items: rows.filter((r) => r.page === id).flatMap((r) => r.items.filter(hit)) }))
    .filter((p) => p.items.length)
}

/** Settings opens on the page used last on this computer. The browser's storage can be blocked (private window,
 *  cleared site data): then it opens on General and nothing is remembered. */
const KEY = 'hpc-hub.settings.page'
type Store = Pick<Storage, 'getItem' | 'setItem'>
const local = (): Store | null => { try { return globalThis.localStorage ?? null } catch { return null } }  // quiet: no storage

export function lastPage(store: Store | null = local()): PageId {
  try {
    const p = store?.getItem(KEY)
    return PAGES.some((x) => x.id === p) ? p as PageId : 'general'
  } catch { return 'general' }  // quiet: no storage
}

export function rememberPage(page: PageId, store: Store | null = local()): void {
  try { store?.setItem(KEY, page) } catch { /* quiet: blocked: it opens on General next time */ }
}

/** Back to the top of the dialog's scrolling area, before a page or a search replaces what is in it. Leaving it to
 *  the browser (the area grows shorter and the scroll is clipped) is not enough: Linux's window kept drawing the old
 *  scroll, so a short page (Help, after scrolling down Advanced) showed as blank with half the list missing (owner,
 *  2026-12-03). */
export function toTop(inside: { parentElement: { scrollTop: number } | null } | null): void {
  if (inside?.parentElement) inside.parentElement.scrollTop = 0
}
