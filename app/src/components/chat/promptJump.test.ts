import { describe, expect, it } from 'vitest'

import { earlierPrompt, nextPrompt, PROMPT_PAD, promptSpots, stillThere, type PromptSpot } from './promptJump'

const spots = (...ys: number[]): PromptSpot[] => ys.map((top, i) => ({ id: `p${i + 1}`, top }))

describe('nextPrompt', () => {
  it('returns undefined when there are no prompts', () => {
    expect(nextPrompt([], -1, { jumpedId: null, scrollTop: 500, atEnd: true })).toBeUndefined()
    expect(nextPrompt([], 1, { jumpedId: null, scrollTop: 500, atEnd: false })).toBeUndefined()
  })

  it('from the bottom, up picks the last prompt above the viewport and down returns undefined', () => {
    const ps = spots(20, 900, 1500)
    expect(nextPrompt(ps, -1, { jumpedId: null, scrollTop: 1800, atEnd: true })).toEqual({ id: 'p3', top: 1500 })
    expect(nextPrompt(ps, 1, { jumpedId: null, scrollTop: 1800, atEnd: true })).toBeUndefined()
  })

  it('from the bottom when the last prompt is already on screen, up skips to the prompt above it', () => {
    const ps = spots(20, 1100)
    expect(nextPrompt(ps, -1, { jumpedId: null, scrollTop: 800, atEnd: true })).toEqual({ id: 'p1', top: 20 })
  })

  it('from the middle of a reply, up goes to the prompt above and down goes to the prompt below', () => {
    const ps = spots(20, 500, 1200)
    expect(nextPrompt(ps, -1, { jumpedId: null, scrollTop: 700, atEnd: false })).toEqual({ id: 'p2', top: 500 })
    expect(nextPrompt(ps, 1, { jumpedId: null, scrollTop: 700, atEnd: false })).toEqual({ id: 'p3', top: 1200 })
  })

  it('treats a prompt aligned at PROMPT_PAD as current, stepping past it in either direction', () => {
    const ps = spots(20, 500, 1200)
    const aligned = 500 - PROMPT_PAD
    expect(nextPrompt(ps, -1, { jumpedId: null, scrollTop: aligned, atEnd: false })).toEqual({ id: 'p1', top: 20 })
    expect(nextPrompt(ps, 1, { jumpedId: null, scrollTop: aligned, atEnd: false })).toEqual({ id: 'p3', top: 1200 })
  })

  it('steps by index from the last jumped prompt, even when prompts near the bottom cannot scroll further', () => {
    const ps = spots(20, 1500, 1650)
    expect(nextPrompt(ps, 1, { jumpedId: 'p1', scrollTop: 4, atEnd: false })).toEqual({ id: 'p2', top: 1500 })
    expect(nextPrompt(ps, 1, { jumpedId: 'p2', scrollTop: 1200, atEnd: true })).toEqual({ id: 'p3', top: 1650 })
    expect(nextPrompt(ps, 1, { jumpedId: 'p3', scrollTop: 1200, atEnd: true })).toBeUndefined()
    expect(nextPrompt(ps, -1, { jumpedId: 'p3', scrollTop: 1200, atEnd: true })).toEqual({ id: 'p2', top: 1500 })
    expect(nextPrompt(ps, -1, { jumpedId: 'p2', scrollTop: 1200, atEnd: true })).toEqual({ id: 'p1', top: 20 })
    expect(nextPrompt(ps, -1, { jumpedId: 'p1', scrollTop: 4, atEnd: false })).toBeUndefined()
  })

  it('falls back to scroll position if the jumped prompt id is no longer present', () => {
    const ps = spots(20, 500, 1200)
    expect(nextPrompt(ps, -1, { jumpedId: 'pending-1', scrollTop: 700, atEnd: false })).toEqual({ id: 'p2', top: 500 })
  })
})

describe('stillThere', () => {
  const ps = spots(20, 500, 1200)
  it('a jump counts while its prompt shows', () => {
    expect(stillThere(ps, 'p2', 500 - PROMPT_PAD, 600)).toBe(true)
    expect(stillThere(ps, 'p1', 4, 600)).toBe(true)
    expect(stillThere(ps, 'p3', 700, 600)).toBe(true)  // near the end it can't go to the top
  })

  it('not once you scrolled away from it, whatever you scrolled with', () => {
    expect(stillThere(ps, 'p1', 1400, 600)).toBe(false)
    expect(stillThere(ps, 'p3', 0, 600)).toBe(false)
    expect(stillThere(ps, 'gone', 0, 600)).toBe(false)
  })
})

describe('earlierPrompt', () => {
  it('returns the prompt immediately before beforeId once earlier messages load', () => {
    const ps = spots(20, 300, 900, 1500)
    expect(earlierPrompt(ps, 'p3')).toEqual({ id: 'p2', top: 300 })
    expect(earlierPrompt(ps, 'p1')).toBeUndefined()
  })

  it('returns the newest loaded prompt when no prompts were loaded before', () => {
    const ps = spots(20, 300)
    expect(earlierPrompt(ps, null)).toEqual({ id: 'p2', top: 300 })
    expect(earlierPrompt([], null)).toBeUndefined()
  })
})

describe('promptSpots', () => {
  it('measures [data-prompt] elements in list scroll coordinates', () => {
    const scrollTop = 250
    const listTop = 100
    const els = [
      { dataset: { prompt: 'u1' }, getBoundingClientRect: () => ({ top: listTop + 40 - scrollTop }) },
      { dataset: { prompt: 'u2' }, getBoundingClientRect: () => ({ top: listTop + 620 - scrollTop }) },
    ]
    const list = { scrollTop, getBoundingClientRect: () => ({ top: listTop }) } as unknown as HTMLElement
    const content = { querySelectorAll: () => els } as unknown as HTMLElement
    expect(promptSpots(list, content)).toEqual([
      { id: 'u1', top: 40 },
      { id: 'u2', top: 620 },
    ])
  })
})
