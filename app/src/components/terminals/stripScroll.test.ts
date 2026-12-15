// 2026-12-12: "the scroll at the top for tabs are weird. Can you do better"
import { describe, expect, it } from 'vitest'

import strip from './TabStrip.tsx?raw'
import { arrowStep, intoView, overflow, TAB_MAX_PX, TAB_MIN_PX, wheelShift } from './stripScroll'

describe('the tab strip', () => {
  it('keeps each tab\'s width and scrolls, as VS Code; its scrollbar shows on hover, as every scrollbar does', () => {
    expect(TAB_MIN_PX).toBeLessThan(TAB_MAX_PX)
    // 2026-12-14: "You removed the scroll from tabs at all. I don't like that": no [scrollbar-width:none] here
    expect(strip).toContain("className=\"relative flex h-full min-w-0 flex-1 overflow-x-auto\">")
    // 2026-12-14, tried: tabs that shrink to fit left five of them reading "Claude ...": "the scroll got worse"
    expect(strip).toContain("flex h-full max-w-[220px] min-w-[120px] shrink-0 items-center gap-2 border-b-2 pr-1 pl-3")
    expect(strip).not.toContain('basis-[220px]')
  })

  it('knows how far it overflows on each side', () => {
    expect(overflow(0, 500, 800)).toEqual({ left: 0, right: 0 })
    expect(overflow(0, 1200, 800)).toEqual({ left: 0, right: 400 })
    expect(overflow(150, 1200, 800)).toEqual({ left: 150, right: 250 })
    expect(overflow(400.4, 1200, 800)).toEqual({ left: 400, right: 0 })
  })

  it('scrolls sideways by the wheel, and by an arrow at each end', () => {
    expect(wheelShift(0, 100)).toBe(100)  // a mouse wheel
    expect(wheelShift(0, -100, false)).toBe(-100)
    expect(arrowStep(800)).toBe(640)
    expect(arrowStep(50)).toBe(120)
    expect(strip).toContain("onWheel={(e) => { const d = wheelShift(e.deltaX, e.deltaY, e.shiftKey); if (d) e.currentTarget.scrollBy({ left: d }) }}")
    expect(strip).toContain("{over.left > 0 && <Arrow dir={-1} onClick={slide} />}")
    expect(strip).toContain("{over.right > 0 && <Arrow dir={1} onClick={slide} />}")
  })

  // review of PR 12: React's wheel handler can't stop the browser's own scroll, so a sideways swipe or Shift+wheel,
  // which the browser scrolls sideways itself, went twice as far
  it('leaves sideways wheel motion to the browser, which scrolls the row by it already', () => {
    expect(wheelShift(-40, 3)).toBe(0)  // a trackpad swiped sideways
    expect(wheelShift(-40, 0)).toBe(0)  // Shift+wheel where the browser turns it into sideways motion
    expect(wheelShift(0, 100, true)).toBe(0)  // Shift+wheel where it stays up and down, and the browser goes sideways
    expect(wheelShift(5, 100)).toBe(0)  // a swipe mostly down: the browser moves it by its sideways part
    expect(wheelShift(0, 0)).toBe(0)
  })

  it('brings the tab you pick into view', () => {
    expect(intoView(0, 800, 100, 200)).toBe(0)  // in sight: stays
    expect(intoView(300, 800, 100, 200)).toBe(100)  // off to the left
    expect(intoView(0, 800, 900, 200)).toBe(300)  // off to the right
    expect(strip).toContain("    el.scrollTo({ left: intoView(el.scrollLeft, el.clientWidth, me.offsetLeft, me.offsetWidth), behavior: 'smooth' })")
  })

  // review of PR 12: a tab's offsetLeft was measured from the whole strip, not the row that scrolls, so with the
  // left arrow showing (24 px and the 4 px gap) a tab picked at the left edge stayed cut off
  it('measures the tab you pick from the row that scrolls, not from the strip with its arrow', () => {
    const row = strip.slice(strip.indexOf('<div ref={row}'), strip.indexOf('{tabs.map('))
    expect(row).toMatch(/className="relative /)  // the row is its tabs' offsetParent
    expect(strip.indexOf('<div ref={row}')).toBeGreaterThan(strip.indexOf('{over.left > 0 && <Arrow'))
    // the tab at 300 in the row, scrolled to 310: measured from the strip (328) it seemed in sight
    expect(intoView(310, 500, 300, 200)).toBe(300)
    expect(intoView(310, 500, 300 + 28, 200)).toBe(310)
  })
})
