import { describe, expect, it, vi } from 'vitest'

import { holdFocus } from './menuFocus'

// These tests run without a page: just enough of one for the focus and the two events.
function page(count = 3) {
  const body = { id: 'body' }
  const doc = { activeElement: body as unknown, body }
  const el = (id: string) => {
    const it = { id, focus: vi.fn(() => { doc.activeElement = it }) }
    return it
  }
  const items = Array.from({ length: count }, (_, i) => el(`item${i}`))
  const on: Record<string, (e: unknown) => void> = {}
  const listens = { addEventListener: (n: string, f: (e: unknown) => void) => { on[n] = f },
    removeEventListener: (n: string) => { delete on[n] } }
  const menu = { ...listens, ownerDocument: doc, querySelector: () => items[0] ?? null, querySelectorAll: () => items,
    contains: (x: unknown) => items.includes(x as typeof items[0]) }
  const close = vi.fn()
  const hold = (opener: unknown) => holdFocus(menu as never, opener as never, close, listens as never)
  const tab = (shiftKey = false, key = 'Tab') => {
    const e = { key, shiftKey, preventDefault: vi.fn() }
    on.keydown(e)
    return e.preventDefault.mock.calls.length > 0
  }
  return { doc, el, items, on, close, hold, tab }
}

describe('the focus of a menu at the top of the page', () => {
  it('goes to the first item and back to the button', () => {
    const p = page(), button = p.el('button')
    const done = p.hold(button)
    expect(p.doc.activeElement).toBe(p.items[0])
    expect(p.items[0].focus).toHaveBeenCalledWith({ preventScroll: true })
    done()
    expect(p.doc.activeElement).toBe(button)
    expect(p.on).toEqual({})
  })

  it('goes back to what had it when there is no button, and when the item is gone already', () => {
    const p = page(), terminal = p.el('terminal')
    p.doc.activeElement = terminal
    const done = p.hold(null)
    p.doc.activeElement = p.doc.body
    done()
    expect(p.doc.activeElement).toBe(terminal)
  })

  it('stays where the picked item put it', () => {
    const p = page(), question = p.el('question')
    const done = p.hold(p.el('button'))
    question.focus()
    done()
    expect(p.doc.activeElement).toBe(question)
  })

  it('closes on Tab past either end, and only there', () => {
    const p = page()
    p.hold(p.el('button'))
    expect(p.tab()).toBe(false)
    expect(p.tab(false, 'Enter')).toBe(false)
    expect(p.close).not.toHaveBeenCalled()
    expect(p.tab(true)).toBe(true)
    p.items[2].focus()
    expect(p.tab(true)).toBe(false)
    expect(p.tab()).toBe(true)
    expect(p.close).toHaveBeenCalledTimes(2)
  })

  it('closes when the list with its button scrolls, not when something else does', () => {
    const p = page(), button = p.el('button')
    p.hold(button)
    p.on.scroll({ target: { contains: () => false } })
    expect(p.close).not.toHaveBeenCalled()
    p.on.scroll({ target: { contains: (x: unknown) => x === button } })
    expect(p.close).toHaveBeenCalledOnce()
    const q = page()
    q.hold(null)
    q.on.scroll({ target: { contains: () => true } })  // a terminal that prints scrolls: its menu stays
    expect(q.close).not.toHaveBeenCalled()
  })

  it('leaves the focus alone in a menu without items', () => {
    const p = page(0)
    expect(() => p.hold(p.el('button'))()).not.toThrow()
  })
})
