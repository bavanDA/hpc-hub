// The chat header's Limits button: Usage, on its Limits tab, for the chat's cluster, as a page change (owner,
// 2026-12-03: "maybe just a tab that sends us to that page, not opening a window").
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import type { Page } from '../app/pages'
import { viewOf } from '../usage/view'
import { openLimits } from './limits'

import view from './ChatView.tsx?raw'
import usage from '../../pages/Usage.tsx?raw'
import app from '../../App.tsx?raw'

const words = en.terminals.chat.view

function goes(cluster: string) {
  const moves: [Page, Record<string, string> | undefined][] = []
  openLimits((page, params) => { moves.push([page, params]) }, cluster)
  return moves
}

describe("the chat's Limits button", () => {
  it('goes to Usage, on the Limits tab, for the chat cluster', () => {
    expect(goes('lochness')).toEqual([['usage', { cluster: 'lochness', tab: 'limits' }]])
  })
  it('a chat without a cluster still lands on the Limits tab', () => {
    expect(goes('')).toEqual([['usage', { tab: 'limits' }]])
  })
  it('Usage opens on the tab it was asked for, else Overview', () => {
    expect(viewOf('limits')).toBe('limits')
    expect(viewOf('load')).toBe('load')
    expect(viewOf('')).toBe('overview')
    expect(viewOf(undefined)).toBe('overview')
    expect(viewOf('nonsense')).toBe('overview')
  })
  it('both Usage pages start on the asked tab, and go() makes the cluster the shown one', async () => {
    const phone = (await import('../../../../mobile/src/screens/Usage.tsx?raw')).default
    for (const page of [usage, phone]) expect(page).toContain('useState<View>(() => viewOf(params.tab))')
    expect(app).toContain('if (with_.cluster) setActiveCluster(with_.cluster)')
  })
  it('is in the chat header, on the computer and the phone, and opens no window', () => {
    expect(view).toContain('onClick={() => openLimits(go, tab.cluster)}')
    expect(view).toContain("<Gauge size={14} aria-hidden /><span className=\"group-data-narrow/bar:sr-only\">{t('terminals.chat.view.limits')}</span>")
    // the computer's header row (Turbo, the runs' clusters, just before it)
    expect(view).toMatch(/\{promptNav\}\s*\{runClusters\}\s*\{limits\}\s*\{!tight && <>\{controls\}/)
    expect(view).toContain('{controls}{limits}{usage}{restart}</div>')  // the phone's row, with Claude's switches
    expect(view).toContain('{(limits || restart) && <div className="flex shrink-0 gap-2 pr-3">{limits}{usage}{restart}</div>}')  // without
  })
  it('its words are plain, with no dashes', () => {
    expect(words.limits).toBe('Queue limits')
    expect(words.limitsTip).toBeTruthy()
    for (const s of [words.limits, words.limitsTip]) expect(s).not.toMatch(/[–—]/)
  })
})
