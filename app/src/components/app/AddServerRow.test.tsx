// Settings, Clusters: Add a server (2026-12-15, owner: "bottom of clusters page + settings"). Settings gets a Servers
// section whose button opens the same Add a server window; the button at the bottom of the Clusters page stays.
import { isValidElement, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import clustersPage from '../../pages/Clusters.tsx?raw'
import { clearDraft, getDraft } from '../clusters/addServer/draft'
import { addServerWords, openAddServer } from './addServer'
import { AddServerRow } from './AddServerRow'
import prefs from './Preferences.tsx?raw'
import { LAYOUT, search, type Item, type PageId } from './settingsPages'

type El = ReactElement<{ children?: unknown; onClick?: () => void }>

/** The elements with an onClick, drawn all the way down (function components called). */
function clickable(node: unknown): El[] {
  if (Array.isArray(node)) return node.flatMap(clickable)
  if (!isValidElement(node)) return []
  const el = node as El
  if (typeof el.type === 'function') return clickable((el.type as (p: unknown) => unknown)(el.props))
  return [...(el.props.onClick ? [el] : []), ...clickable(el.props.children)]
}

afterEach(clearDraft)

describe('Add a server in Settings', () => {
  it('is a Servers section on the Clusters page, right under the clusters', () => {
    const page = LAYOUT.filter((s) => s.page === 'clusters')
    expect(page.map((s) => [s.section, s.rows])).toEqual([['clusters', ['clusters']], ['servers', ['addServer']],
      ['vpnOnly', ['vpnOnly']]])
    expect(en.app.settings.servers).toBe('Servers')
    expect(prefs).toMatch(/\n {6}addServer: \(\) => \[\{ key: 'addServer', words: addServerWords\(\),/)
  })

  it('says what it does in one line, with the Add a server button', () => {
    const html = renderToStaticMarkup(<AddServerRow onOpen={() => {}} />)
    expect(html).toContain(en.app.settings.serversNote)
    expect(html).toMatch(/<button[^>]*>.*Add a server<\/button>/)
    expect(en.app.settings.serversNote).toBe('Adds a server to the Clusters page after signing in with an SSH key.')
    expect(en.app.settings.serversNote + en.app.settings.servers).not.toMatch(/[–—]|so you can/i)
  })

  it('the button opens it', () => {
    let opened = 0
    const buttons = clickable(<AddServerRow onOpen={() => { opened++ }} />)
    expect(buttons).toHaveLength(1)
    buttons[0].props.onClick!()
    expect(opened).toBe(1)
    expect(prefs).toContain('onOpen={() => openAddServer(onClose, goPage)}')
  })

  it('opening closes Settings and opens the same Add a server window on the Clusters page', () => {
    const did: string[] = []
    expect(getDraft().open).toBe(false)
    openAddServer(() => did.push('close'), (page) => did.push(`go ${page}`))
    expect(did).toEqual(['close', 'go clusters'])
    expect(getDraft().open).toBe(true)
  })

  it('search finds it', () => {
    const item = (key: string, words: string): Item<string> => ({ key, words, node: key })
    const rows: { page: PageId; items: Item<string>[] }[] = [{ page: 'clusters', items: [item('addServer', addServerWords())] },
      { page: 'terminals', items: [item('monitorBar', 'Monitoring bar')] }]
    const keys = (q: string) => search(q, rows).map((p) => [p.page, p.items.map((i) => i.key)])
    for (const q of ['add server', 'Servers', 'ssh key']) expect(keys(q)).toEqual([['clusters', ['addServer']]])
  })

  it('the Add a server button at the bottom of the Clusters page is still there', () => {
    expect(clustersPage).toContain("<EButton icon={Plus} onClick={openDraft}>{t('clusters.addServer.open')}</EButton>")
    expect(clustersPage).toContain('{adding && <AddServerDialog />}')
    expect(en.clusters.addServer.open).toBe('Add a server')
  })
})
