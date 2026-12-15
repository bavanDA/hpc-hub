// 2026-12-12: "in the tab of jobs, we should be able to control what columns are shown, like checkbox"
import { describe, expect, it } from 'vitest'

import { COLUMNS } from './columns'
import { ALWAYS, hiddenColumns, KEY, rememberHidden, toggled } from './shownColumns'

const known = COLUMNS.map((c) => c.key)
const memory = () => { const m: Record<string, string> = {}; return { getItem: (k: string) => m[k] ?? null, setItem: (k: string, v: string) => { m[k] = v }, m } }

describe('the columns of the Jobs table', () => {
  it('all show until some are hidden, and the hidden ones are remembered', () => {
    const store = memory()
    expect(hiddenColumns(known, store)).toEqual(new Set())
    rememberHidden(new Set(['su', 'where']), store)
    expect(JSON.parse(store.m[KEY])).toEqual(['su', 'where'])
    expect(hiddenColumns(known, store)).toEqual(new Set(['su', 'where']))
  })

  it('a column ticked shows, unticked hides; the name always shows', () => {
    expect(toggled(new Set(), 'su')).toEqual(new Set(['su']))
    expect(toggled(new Set(['su']), 'su')).toEqual(new Set())
    expect(toggled(new Set(), ALWAYS)).toEqual(new Set())
    expect(ALWAYS).toBe('name')
  })

  it('minds no storage, no entry, and writing that is not its own', () => {
    expect(hiddenColumns(known, null)).toEqual(new Set())
    const store = memory()
    store.setItem(KEY, 'not json')
    expect(hiddenColumns(known, store)).toEqual(new Set())
    store.setItem(KEY, JSON.stringify(['name', 'nope', 'time']))  // the name never hides; a column it does not know
    expect(hiddenColumns(known, store)).toEqual(new Set(['time']))
    store.setItem(KEY, JSON.stringify({ su: true }))
    expect(hiddenColumns(known, store)).toEqual(new Set())
    expect(() => rememberHidden(new Set(['su']), null)).not.toThrow()
  })
})
