// The start window's part for an API key that stays on this computer: what shows before and after a key is saved.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../../i18n'
import type { KeyState } from '../../../types/tools'
import { KeyView } from './KeyPart'

vi.mock('../../../rpc', () => ({ call: () => Promise.reject(new Error('not in tests')) }))

const S = en.terminals.start.key
const show = (here: boolean, state: KeyState | null, error = '') => renderToStaticMarkup(
  <KeyView choice={{ here, dollars: 5, hours: 8 }} onChange={() => {}} state={state} typed="" setTyped={() => {}}
    busy={false} error={error} act={() => {}} />).replaceAll('&#x27;', "'")
const tab = { cluster: 'wulver', tab: 'hpchub-claude-1-ab12cd34', title: 'Claude · heatwave', spent: 0.4249, dollars: 5,
  ends: 1_800_000_000, over: '' }

describe('the API key on this computer', () => {
  it('is only a switch until you turn it on', () => {
    const out = show(false, { saved: true, store: 'keychain', tabs: [tab] })
    expect(out).toContain(S.title)
    for (const gone of ['type="password"', S.remove, S.dollars, tab.title]) expect(out).not.toContain(gone)
  })
  it('asks for a key when none is saved, hidden as a password is', () => {
    const out = show(true, { saved: false, store: 'keychain', tabs: [] })
    expect(out).toContain('type="password"')
    expect(out).toContain(S.where.replace('{store}', en.clusters.passwordStore.keychain))
    expect(out).not.toContain(S.dollars)
  })
  it('shows the limits and what each tab used', () => {
    const out = show(true, { saved: true, store: 'windows', tabs: [tab, { ...tab, tab: 'b', title: 'Other', over: 'money' }] })
    for (const there of [S.remove, S.dollars, S.hours, 'Claude · heatwave', 'About $0.42 of $5 used', 'Used the $5 you allowed.', S.stop]) {
      expect(out).toContain(there)
    }
    expect(out).not.toContain('type="password"')
  })
  it('says what went wrong', () => expect(show(true, null, 'No keyring here')).toContain('No keyring here'))
})
