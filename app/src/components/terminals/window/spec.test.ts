// 2026-12-10: a tab can have a window of its own, to sit on another screen. What that window is told, and when a
// dragged tab has left the main window.
import { describe, expect, it } from 'vitest'

import { address, outside, placeAt, specOf } from './spec'

const tab = { cluster: 'wulver', session: 'hpchub-claude-3', kind: 'tmux' as const, node: 'n0042',
  title: 'Fix the & in "names"', color: '#aa5500' }

describe('a tab window is told its tab in its address', () => {
  it('says the same tab back, whatever is in its title', () => {
    const url = address(tab, 3)
    expect(url.startsWith('index.html?')).toBe(true)
    expect(specOf(url.slice(url.indexOf('?')))).toEqual({ window: 3, ...tab })
  })

  it('the main window is not one', () => {
    expect(specOf('')).toBeNull()
    expect(specOf('?page=jobs&cluster=wulver')).toBeNull()
    expect(specOf('?window=0&cluster=wulver&session=s')).toBeNull()
  })

  it('an address with half of it missing is not one either', () => {
    expect(specOf('?window=2&cluster=wulver')).toBeNull()
    expect(specOf('?window=2&session=s')).toBeNull()
  })

  it('a session with no title shows its name, and an unknown kind is tmux', () => {
    expect(specOf('?window=1&cluster=wulver&session=s1&kind=other')).toEqual(
      { window: 1, cluster: 'wulver', session: 's1', kind: 'tmux', node: '', title: 's1', color: '' })
  })
})

describe('a tab let go of', () => {
  it('inside the window stays a tab', () => {
    expect(outside(400, 20, 1200, 800)).toBe(false)
    expect(outside(0, 0, 1200, 800)).toBe(false)
    expect(outside(1200, 800, 1200, 800)).toBe(false)
  })

  it('outside it, on any side, gets a window of its own', () => {
    expect(outside(-5, 20, 1200, 800)).toBe(true)
    expect(outside(400, -1, 1200, 800)).toBe(true)
    expect(outside(1201, 20, 1200, 800)).toBe(true)
    expect(outside(400, 900, 1200, 800)).toBe(true)
  })

  it('opens under the pointer, never off the top or left of the screen', () => {
    expect(placeAt({ x: 2500.4, y: 300 })).toEqual({ x: 2380, y: 284 })
    expect(placeAt({ x: 40, y: 5 })).toEqual({ x: 0, y: 0 })
  })
})
