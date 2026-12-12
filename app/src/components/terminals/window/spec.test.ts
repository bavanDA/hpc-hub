// 2026-12-10: a tab can have a window of its own, to sit on another screen. What that window is told, and when a
// dragged tab has left the main window.
import { describe, expect, it } from 'vitest'

import { address, carried, DRAG_PX, ghostAt, outside, overStrip, placeAt, specOf } from './spec'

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
    expect(placeAt({ x: -1500, y: -400 })).toEqual({ x: -1620, y: -416 })  // a screen left of and above the main one
  })
})

// 2026-12-10, tried on Windows: "when we drag in browser, we see that it is moving and feel it with mouse. in here we
// don't see it until we release the drag". A ghost of the tab now follows the pointer.
describe('the ghost of a dragged tab', () => {
  it('sits a little below and right of the pointer', () => {
    expect(ghostAt(400, 20, 1200, 800)).toEqual({ x: 412, y: 32 })
  })

  it('stays inside the window when the pointer is at its edge or beyond: the page cannot draw outside', () => {
    expect(ghostAt(1190, 790, 1200, 800)).toEqual({ x: 936, y: 760 })
    expect(ghostAt(-50, -50, 1200, 800)).toEqual({ x: 4, y: 4 })
    expect(ghostAt(100, 100, 200, 30)).toEqual({ x: 4, y: 4 })  // a window too small for it: the corner
  })

  it('a press that barely moved is a click', () => {
    expect(DRAG_PX).toBeGreaterThan(0)
  })
})

// 2026-12-10: "I can be able to merge the new window to hpc hub like browser. if I drag window inside hpc-hub, it
// needs to show that it is about to merge"
describe('a tab window dragged back', () => {
  const strip = { x: 500, y: 40, w: 1000, h: 44 }

  it('is over the strip when the pointer is inside it, edges included', () => {
    expect(overStrip(600, 60, strip)).toBe(true)
    expect(overStrip(500, 40, strip)).toBe(true)
    expect(overStrip(1500, 84, strip)).toBe(true)
  })

  it('is not over it from outside, on any side', () => {
    expect(overStrip(499, 60, strip)).toBe(false)
    expect(overStrip(600, 39, strip)).toBe(false)
    expect(overStrip(1501, 60, strip)).toBe(false)
    expect(overStrip(600, 85, strip)).toBe(false)
  })

  it('goes where the pointer carries it', () => {
    expect(carried({ x: 100, y: 200 }, { x: 150, y: 210 }, { x: 450.4, y: 110 })).toEqual({ x: 400, y: 100 })
  })
})
