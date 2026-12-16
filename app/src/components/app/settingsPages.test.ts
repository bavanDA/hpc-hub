// The cleaner Settings (2026-12-02, hpc-hub-review/mockups/settings-clean.html, approved by the owner): six pages, each
// setting on the page of the mockup's "Where each setting goes" table, a search over every page, and the page used
// last remembered on this computer.
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import { LAYOUT, lastPage, pageOf, PAGES, rememberPage, search, type Item, type PageId, type RowId } from './settingsPages'
import src from './Preferences.tsx?raw'

describe('the pages', () => {
  it('are seven: Clusters, Updates and Help each on their own (owner, 2026-12-02), the last one Advanced', () => {
    expect(PAGES.map((p) => en.app.settings.pages[p.id])).toEqual(
      ['General', 'Clusters', 'Terminals and chats', 'Phone', 'Updates', 'Help', 'Advanced'])
  })

  it("put each setting where the mockup's table says", () => {
    const table: Record<RowId, PageId> = {
      theme: 'general', textSize: 'general', clusters: 'clusters', vpnOnly: 'clusters',  // 2026-12-15: VPN only's kind
      addServer: 'clusters',  // 2026-12-15: Add a server, as on the Clusters page
      chromeProfiles: 'advanced', linksDefault: 'advanced',
      selectToCopy: 'terminals', selectEverywhere: 'terminals', rightClickPaste: 'terminals', monitorBar: 'terminals',
      monoFont: 'terminals', terminalSize: 'terminals', codeSize: 'terminals',  // 2026-12-12: fonts
      lookUp: 'terminals',
      pairPhone: 'phone',
      checkUpdates: 'updates', beta: 'updates', about: 'help', report: 'help', community: 'help',
      menuBar: 'advanced', papers: 'advanced', skills: 'advanced', schedules: 'advanced', paperAgent: 'advanced',
      export: 'advanced', import: 'advanced', reset: 'advanced', uninstall: 'advanced',
    }
    for (const [row, page] of Object.entries(table)) expect([row, pageOf(row as RowId)]).toEqual([row, page])
    const all = LAYOUT.flatMap((s) => s.rows)
    expect(new Set(all).size).toBe(all.length)  // each setting once
    expect([...all].sort()).toEqual(Object.keys(table).sort())  // and nothing left out
  })

  it('Experimental is now Try early, under Advanced', () => {
    const tryEarly = LAYOUT.find((s) => s.section === 'tryEarly')!
    expect(en.app.settings.tryEarly).toBe('Try early')
    expect([tryEarly.page, tryEarly.rows]).toEqual(['advanced', ['papers', 'skills', 'schedules']])
    expect(JSON.stringify(en.app.settings)).not.toContain('"Experimental"')
  })

  it('every setting is drawn, and Disconnect all and quit is not a row on a page', () => {
    for (const row of LAYOUT.flatMap((s) => s.rows)) expect(src).toMatch(new RegExp(`\\n {6}${row}: \\(\\) =>`))
    expect(src).not.toContain("rows: ['disconnectQuit'")
  })

  it("has no switch for Connect's VPN: it always uses HPC Hub's own (owner, 2026-12-02: \"make it enable always\")", () => {
    expect(src).not.toMatch(/own_?vpn/i)
    // the one VPN setting is VPN only's (owner, 2026-12-15), on the Clusters page under the clusters
    expect(LAYOUT.filter((s) => s.rows.some((r) => /vpn/i.test(r)) || /vpn/i.test(s.section)).map((s) => [s.page, s.rows]))
      .toEqual([['clusters', ['vpnOnly']]])
    expect(Object.keys(en.app.settings).filter((k) => /vpn/i.test(k))).toEqual(['vpnOnly'])
    expect(en.app.settings.vpnOnly.note).toBe("This setting applies only to VPN only. It doesn't affect Connect.")
  })
})

describe('Search settings', () => {
  const item = (key: string, words: string): Item<string> => ({ key, words, node: key })
  const rows = [
    { page: 'terminals' as const, items: [item('selectToCopy', 'Select to copy in terminals Highlighting text copies it.')] },
    { page: 'terminals' as const, items: [item('monitorBar', 'Monitoring bar Shows the CPU, memory and network use')] },
    { page: 'clusters' as const, items: [item('cluster-wulver', 'Wulver NJIT Clusters'), item('cluster-delta', 'Delta NCSA Clusters')] },
    { page: 'advanced' as const, items: [item('menuBar', 'Menu bar Shows File, Edit and View across the top of the window')] },
    { page: 'terminals' as const, items: [item('rightClickPaste', 'Right-click to paste Ctrl+right-click still opens the menu.')] },
  ]
  const keys = (q: string) => search(q, rows).map((p) => [p.page, p.items.map((i) => i.key)])

  it('shows only the matching rows, from every page, by page in the list order', () => {
    expect(keys('copy')).toEqual([['terminals', ['selectToCopy']]])
    expect(keys('WINDOW')).toEqual([['advanced', ['menuBar']]])
    expect(keys('clusters')).toEqual([['clusters', ['cluster-wulver', 'cluster-delta']]])
    expect(keys('s')).toEqual([['clusters', ['cluster-wulver', 'cluster-delta']],
      ['terminals', ['selectToCopy', 'monitorBar', 'rightClickPaste']], ['advanced', ['menuBar']]])
  })

  it('every word of the query counts, case does not', () => {
    expect(keys('  right   MENU ')).toEqual([['terminals', ['rightClickPaste']]])
    expect(keys('right window')).toEqual([])
  })

  it('nothing typed: no results (the page shows instead); nothing found: none', () => {
    expect(keys('   ')).toEqual([])
    expect(keys('zzz')).toEqual([])
    expect(src).toContain("t('app.settings.noMatch')")
  })

  it('the box is over the list, and picking a page clears it', () => {
    expect(src).toContain("<SearchField value={query} onChange={find} placeholder={t('app.settings.search')} />")
    expect(src).toContain("const go = (p: PageId) => { toTop(grid.current); setQuery(''); setPage(p); rememberPage(p) }")
  })
})

describe('Settings opens on the page used last', () => {
  const memory = () => {
    const kept = new Map<string, string>()
    return { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) } }
  }

  it('General the first time, then the page picked last', () => {
    const store = memory()
    expect(lastPage(store)).toBe('general')
    rememberPage('updates', store)
    expect(lastPage(store)).toBe('updates')
  })

  it('a page that is no longer there: General', () => {
    const store = memory()
    store.setItem('hpc-hub.settings.page', 'hub')
    expect(lastPage(store)).toBe('general')
  })

  it('blocked storage (a private window, cleared site data) never breaks Settings', () => {
    const blocked = { getItem: () => { throw new Error('SecurityError') }, setItem: () => { throw new Error('QuotaExceededError') } }
    expect(() => rememberPage('phone', blocked)).not.toThrow()
    expect(lastPage(blocked)).toBe('general')
    expect(lastPage(null)).toBe('general')
    expect(() => rememberPage('phone', null)).not.toThrow()
  })

  it('the dialog starts there', () => {
    expect(src).toContain('useState<PageId>(() => lastPage())')
  })
})

describe('Disconnect all and quit', () => {
  it('is a bar along the bottom: a short note and a red outlined button, which asks first as before', () => {
    const footer = src.slice(src.indexOf('footer={'), src.indexOf('</div>}>', src.indexOf('footer={')))
    expect(footer).toContain("t('app.settings.quitNote')")
    expect(footer).toContain('onClick={onDisconnectAndQuit}')
    expect(footer).toContain('border border-bad text-bad')
    expect(footer).toContain("{t('app.settings.disconnectQuit')}")
    expect(en.app.settings.quitNote).toBe('Ends every connection, VPN and node HPC Hub started, then closes HPC Hub.')
  })
})
